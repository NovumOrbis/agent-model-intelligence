"""Trust-verified previous dynamic-state lookup from GitHub Actions artifacts.

Only the newest successful run of the Git-pinned V3 workflow on ``main`` (schedule
or workflow_dispatch, same repository) whose commit trees match the producer
trust profile can supply continuity input. Older states are never used when a
newer trusted run exists, because they may miss identities admitted later: a
missing or invalid newest state falls through to its witness or to
STATE_RECOVERY_BLOCKED. Artifact downloads never forward credentials across
the storage redirect.
"""

from __future__ import annotations

import hashlib
import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Protocol

from src.auto_onboard.continuity import LoadedArtifact, ScanResult
from src.auto_onboard.state import StateError, verify_loaded_evidence, verify_loaded_state
from src.contract_validation import strict_json_loads

API_ROOT = "https://api.github.com"
STATE_ARTIFACT = "ami-dynamic-state"
EVIDENCE_ARTIFACT = "ami-onboarding-evidence"
STATE_FILENAME = "dynamic-state.json"
EVIDENCE_FILENAME = "onboarding-evidence.json"
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
ALLOWED_EVENTS = frozenset({"schedule", "workflow_dispatch"})


class ActionsError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ActionsClient(Protocol):
    def list_success_runs(self, workflow_file: str, *, created_since: str, page: int) -> tuple[list[dict[str, Any]], int]: ...

    def count_success_runs_before(self, workflow_file: str, *, created_before: str) -> int: ...

    def list_artifacts(self, run_id: int) -> list[dict[str, Any]]: ...

    def commit_tree(self, sha: str) -> str: ...

    def tree_entries(self, tree_sha: str) -> list[dict[str, Any]]: ...

    def download_artifact(self, artifact_id: int) -> bytes: ...


@dataclass(frozen=True)
class TrustProfile:
    trust_id: str
    workflow_path: str
    workflow_blob_shas: frozenset[str]
    allowed_events: frozenset[str]
    trusted_objects: tuple[tuple[str, str, str], ...]
    predecessor: bool = False


def profiles_from_manifest(manifest: Mapping[str, Any], predecessors: Mapping[str, Any]) -> list[TrustProfile]:
    current = TrustProfile(
        trust_id=manifest["trust_id"],
        workflow_path=manifest["workflow_path"],
        workflow_blob_shas=frozenset(profile["workflow_blob_sha"] for profile in manifest["workflow_profiles"]),
        allowed_events=frozenset(event for profile in manifest["workflow_profiles"] for event in profile["allowed_events"]) & ALLOWED_EVENTS,
        trusted_objects=tuple((item["path"], item["type"], item["sha"]) for item in manifest["trusted_objects"]),
    )
    profiles = [current]
    for entry in predecessors.get("predecessors", [])[:1]:
        profiles.append(TrustProfile(
            trust_id=entry["trust_id"],
            workflow_path=entry["workflow_path"],
            workflow_blob_shas=frozenset({entry["workflow_blob_sha"]}),
            allowed_events=ALLOWED_EVENTS,
            trusted_objects=tuple((item["path"], item["type"], item["sha"]) for item in entry["trusted_objects"]),
            predecessor=True,
        ))
    return profiles


class _TreeResolver:
    def __init__(self, client: ActionsClient):
        self._client = client
        self._cache: dict[str, list[dict[str, Any]]] = {}

    def resolve(self, root_tree: str, path: str) -> tuple[str, str] | None:
        tree = root_tree
        parts = path.split("/")
        for index, part in enumerate(parts):
            entries = self._cache.get(tree)
            if entries is None:
                entries = self._client.tree_entries(tree)
                self._cache[tree] = entries
            entry = next((item for item in entries if item.get("path") == part), None)
            if entry is None:
                return None
            if index == len(parts) - 1:
                return str(entry.get("type")), str(entry.get("sha"))
            if entry.get("type") != "tree":
                return None
            tree = str(entry.get("sha"))
        return None


def verify_run(client: ActionsClient, run: Mapping[str, Any], profiles: Iterable[TrustProfile], repository: str,
               resolver: _TreeResolver | None = None) -> TrustProfile | None:
    if run.get("head_branch") != "main" or run.get("conclusion") != "success" or run.get("status") != "completed":
        return None
    head_repository = run.get("head_repository") or {}
    if head_repository.get("full_name") != repository or run.get("event") not in ALLOWED_EVENTS:
        return None
    head_sha = run.get("head_sha")
    if not isinstance(head_sha, str) or len(head_sha) != 40:
        return None
    resolver = resolver or _TreeResolver(client)
    try:
        root = client.commit_tree(head_sha)
    except ActionsError:
        return None
    for profile in profiles:
        run_path = str(run.get("path", ""))
        if run_path.split("@", 1)[0] != profile.workflow_path or run.get("event") not in profile.allowed_events:
            continue
        workflow = resolver.resolve(root, profile.workflow_path)
        if workflow is None or workflow[0] != "blob" or workflow[1] not in profile.workflow_blob_shas:
            continue
        if all(resolver.resolve(root, path) == (kind, sha) for path, kind, sha in profile.trusted_objects):
            return profile
    return None


def _read_single_json(zip_bytes: bytes, filename: str) -> Any:
    if len(zip_bytes) > MAX_ARTIFACT_BYTES:
        raise ActionsError("ARTIFACT_TOO_LARGE")
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
            names = archive.namelist()
            if names != [filename]:
                raise ActionsError("ARTIFACT_LAYOUT_INVALID")
            info = archive.getinfo(filename)
            if info.file_size > MAX_ARTIFACT_BYTES:
                raise ActionsError("ARTIFACT_TOO_LARGE")
            data = archive.read(filename)
    except (zipfile.BadZipFile, KeyError):
        raise ActionsError("ARTIFACT_NOT_ZIP") from None
    try:
        return strict_json_loads(data.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise ActionsError("ARTIFACT_JSON_INVALID") from None


def _load_artifact(client: ActionsClient, artifacts: list[dict[str, Any]], name: str, filename: str) -> Any:
    matches = [item for item in artifacts if item.get("name") == name]
    if len(matches) != 1 or matches[0].get("expired") is not False:
        raise ActionsError("ARTIFACT_MISSING_OR_EXPIRED")
    artifact = matches[0]
    data = client.download_artifact(int(artifact["id"]))
    declared = artifact.get("digest")
    if isinstance(declared, str) and declared:
        if declared != "sha256:" + hashlib.sha256(data).hexdigest():
            raise ActionsError("ARTIFACT_DIGEST_MISMATCH")
    return _read_single_json(data, filename)


def scan_previous_state(
    client: ActionsClient,
    *,
    manifest: Mapping[str, Any],
    predecessors: Mapping[str, Any],
    activation: Mapping[str, Any],
    repository: str,
    workflow_file: str,
    now: datetime,
    current_run_id: int | None = None,
) -> ScanResult:
    window_start = (now - timedelta(days=int(activation["state_search_window_days"]))).astimezone(timezone.utc)
    created_since = window_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    cap = int(activation["state_run_scan_hard_cap"])
    runs: list[dict[str, Any]] = []
    complete = True
    for page in range(1, cap // 100 + 1):
        batch, total = client.list_success_runs(workflow_file, created_since=created_since, page=page)
        runs.extend(batch)
        if len(batch) < 100 or len(runs) >= total:
            break
    else:
        complete = False
    runs = [run for run in runs[:cap] if current_run_id is None or int(run.get("id", -1)) != current_run_id]
    older = client.count_success_runs_before(workflow_file, created_before=created_since) > 0
    profiles = profiles_from_manifest(manifest, predecessors)
    resolver = _TreeResolver(client)
    generation = activation["bootstrap_generation"]
    notes: list[str] = []
    for run in sorted(runs, key=lambda item: (str(item.get("created_at", "")), int(item.get("id", 0))), reverse=True):
        profile = verify_run(client, run, profiles, repository, resolver)
        if profile is None:
            continue
        run_id, head_sha = int(run["id"]), str(run["head_sha"])
        created_at = str(run.get("created_at", ""))
        artifacts = client.list_artifacts(run_id)
        try:
            state = verify_loaded_state(
                _load_artifact(client, artifacts, STATE_ARTIFACT, STATE_FILENAME),
                run_id=run_id, head_sha=head_sha, bootstrap_generation=generation,
            )
            loaded = LoadedArtifact(run_id, head_sha, profile.trust_id, created_at, state, profile.predecessor)
            return ScanResult(states=(loaded,), scan_complete=complete, prior_trusted_success=True,
                              older_success_exists=older, notes=tuple(notes))
        except (ActionsError, StateError) as exc:
            notes.append(f"STATE_UNUSABLE:{run_id}:{exc.code}")
        try:
            evidence = verify_loaded_evidence(
                _load_artifact(client, artifacts, EVIDENCE_ARTIFACT, EVIDENCE_FILENAME),
                run_id=run_id, head_sha=head_sha, bootstrap_generation=generation,
            )
            witness = LoadedArtifact(run_id, head_sha, profile.trust_id, created_at, evidence, profile.predecessor)
            return ScanResult(witnesses=(witness,), scan_complete=complete, prior_trusted_success=True,
                              older_success_exists=older, notes=tuple(notes))
        except (ActionsError, StateError) as exc:
            notes.append(f"WITNESS_UNUSABLE:{run_id}:{exc.code}")
        # The newest trusted run is unusable; older runs may miss newer identities.
        return ScanResult(scan_complete=complete, prior_trusted_success=True, older_success_exists=older, notes=tuple(notes))
    # Any successful V3 production run on main counts as prior production, whether or
    # not it matches the current trust profile: genesis must never re-trigger silently.
    return ScanResult(scan_complete=complete, prior_trusted_success=bool(runs), older_success_exists=older, notes=tuple(notes))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class GitHubActionsClient:
    def __init__(self, owner: str, repo: str, token: str, *, timeout: float = 30):
        self._owner = owner
        self._repo = repo
        self._token = token
        self._timeout = timeout
        self._no_redirect = urllib.request.build_opener(_NoRedirect())

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "ami-auto-onboard",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _json(self, path: str) -> Any:
        request = urllib.request.Request(f"{API_ROOT}/repos/{self._owner}/{self._repo}{path}", headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                return json.loads(response.read(MAX_ARTIFACT_BYTES).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ActionsError(f"ACTIONS_HTTP_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            raise ActionsError("ACTIONS_UNREACHABLE") from None

    def list_success_runs(self, workflow_file: str, *, created_since: str, page: int) -> tuple[list[dict[str, Any]], int]:
        query = urllib.parse.urlencode({"branch": "main", "status": "success", "created": f">={created_since}",
                                        "per_page": 100, "page": page})
        value = self._json(f"/actions/workflows/{workflow_file}/runs?{query}")
        return list(value.get("workflow_runs", [])), int(value.get("total_count", 0))

    def count_success_runs_before(self, workflow_file: str, *, created_before: str) -> int:
        query = urllib.parse.urlencode({"branch": "main", "status": "success", "created": f"<{created_before}", "per_page": 1})
        return int(self._json(f"/actions/workflows/{workflow_file}/runs?{query}").get("total_count", 0))

    def list_artifacts(self, run_id: int) -> list[dict[str, Any]]:
        return list(self._json(f"/actions/runs/{int(run_id)}/artifacts?per_page=100").get("artifacts", []))

    def commit_tree(self, sha: str) -> str:
        return str(self._json(f"/git/commits/{sha}")["tree"]["sha"])

    def tree_entries(self, tree_sha: str) -> list[dict[str, Any]]:
        return list(self._json(f"/git/trees/{tree_sha}").get("tree", []))

    def download_artifact(self, artifact_id: int) -> bytes:
        request = urllib.request.Request(
            f"{API_ROOT}/repos/{self._owner}/{self._repo}/actions/artifacts/{int(artifact_id)}/zip", headers=self._headers()
        )
        try:
            self._no_redirect.open(request, timeout=self._timeout)
            raise ActionsError("ARTIFACT_REDIRECT_EXPECTED")
        except urllib.error.HTTPError as exc:
            location = exc.headers.get("Location") if exc.code in {301, 302, 303, 307, 308} else None
            if not location or not location.startswith("https://"):
                raise ActionsError(f"ACTIONS_HTTP_{exc.code}") from None
        storage = urllib.request.Request(location, headers={"User-Agent": "ami-auto-onboard"})
        try:
            with urllib.request.urlopen(storage, timeout=self._timeout) as response:
                data = response.read(MAX_ARTIFACT_BYTES + 1)
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ActionsError("ARTIFACT_DOWNLOAD_FAILED") from None
        if len(data) > MAX_ARTIFACT_BYTES:
            raise ActionsError("ARTIFACT_TOO_LARGE")
        return data


class FakeActionsClient:
    """In-memory Actions API used by tests and the AO-10 continuity drills."""

    def __init__(self, *, runs: list[dict[str, Any]], artifacts: Mapping[int, list[dict[str, Any]]],
                 blobs: Mapping[int, bytes], trees: Mapping[str, list[dict[str, Any]]], commits: Mapping[str, str],
                 older_success: int = 0):
        self.runs = runs
        self.artifacts = artifacts
        self.blobs = blobs
        self.trees = trees
        self.commits = commits
        self.older_success = older_success
        self.calls: list[str] = []

    def list_success_runs(self, workflow_file, *, created_since, page):
        self.calls.append(f"runs:{page}")
        eligible = [run for run in self.runs if run.get("created_at", "") >= created_since]
        eligible.sort(key=lambda run: run.get("created_at", ""), reverse=True)
        return eligible[(page - 1) * 100: page * 100], len(eligible)

    def count_success_runs_before(self, workflow_file, *, created_before):
        return self.older_success + len([run for run in self.runs if run.get("created_at", "") < created_before])

    def list_artifacts(self, run_id):
        self.calls.append(f"artifacts:{run_id}")
        return list(self.artifacts.get(run_id, []))

    def commit_tree(self, sha):
        if sha not in self.commits:
            raise ActionsError("ACTIONS_HTTP_404")
        return self.commits[sha]

    def tree_entries(self, tree_sha):
        return list(self.trees.get(tree_sha, []))

    def download_artifact(self, artifact_id):
        if artifact_id not in self.blobs:
            raise ActionsError("ACTIONS_HTTP_404")
        return self.blobs[artifact_id]


def zip_single(filename: str, text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(filename, text)
    return buffer.getvalue()


def artifact_record(artifact_id: int, name: str, data: bytes, *, expired: bool = False) -> dict[str, Any]:
    return {"id": artifact_id, "name": name, "expired": expired, "digest": "sha256:" + hashlib.sha256(data).hexdigest()}

