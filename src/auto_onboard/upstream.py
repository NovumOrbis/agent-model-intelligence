"""Read-only, content-addressed upstream evidence clients.

Only immutable object identities are treated as evidence: full commit SHAs and
Git blob SHAs that are recomputed locally from the fetched bytes. Branch names,
tags and releases are contextual only. Error codes never echo upstream bytes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

API_ROOT = "https://api.github.com"
SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 30


class UpstreamError(Exception):
    """A bounded upstream failure identified only by a code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def sha256_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class RepositoryFacts:
    repository_id: int
    node_id: str
    owner: str
    name: str
    archived: bool
    license_spdx: str | None
    default_branch: str


@dataclass(frozen=True)
class FileObject:
    commit: str
    path: str
    blob_sha: str
    data: bytes


class UpstreamClient(Protocol):
    def repository(self, repository_id: int) -> RepositoryFacts: ...

    def branch_head(self, owner: str, name: str, branch: str) -> str: ...

    def path_commits(
        self, owner: str, name: str, head: str, path: str, *, stop_at: str, max_pages: int
    ) -> list[str]: ...

    def file_at(self, owner: str, name: str, commit: str, path: str) -> FileObject | None: ...

    def is_ancestor(self, owner: str, name: str, base: str, head: str) -> bool: ...


def _require_sha(value: Any, code: str) -> str:
    if not isinstance(value, str) or not SHA40_RE.fullmatch(value):
        raise UpstreamError(code)
    return value


class GitHubUpstreamClient:
    """Minimal GitHub REST client. The token only raises rate limits."""

    def __init__(
        self,
        token: str | None = None,
        *,
        opener: Callable[[urllib.request.Request, float], Any] | None = None,
        retries: int = 3,
    ):
        self._token = token
        self._opener = opener or (lambda request, timeout: urllib.request.urlopen(request, timeout=timeout))
        self._retries = retries

    def _request(self, url: str, *, accept: str = "application/vnd.github+json") -> tuple[int, bytes]:
        headers = {
            "Accept": accept,
            "User-Agent": "ami-auto-onboard",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        last_code = "UPSTREAM_UNREACHABLE"
        for attempt in range(self._retries):
            request = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with self._opener(request, DEFAULT_TIMEOUT_SECONDS) as response:
                    body = response.read(MAX_RESPONSE_BYTES + 1)
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise UpstreamError("UPSTREAM_RESPONSE_TOO_LARGE")
                    return int(getattr(response, "status", 200)), body
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return 404, b""
                last_code = f"UPSTREAM_HTTP_{exc.code}"
                if exc.code < 500 and exc.code != 429:
                    raise UpstreamError(last_code) from None
            except (urllib.error.URLError, TimeoutError, OSError):
                last_code = "UPSTREAM_UNREACHABLE"
            if attempt + 1 < self._retries:
                time.sleep(2 ** attempt)
        raise UpstreamError(last_code)

    def _json(self, url: str) -> Any:
        status, body = self._request(url)
        if status == 404:
            return None
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise UpstreamError("UPSTREAM_MALFORMED_JSON") from None

    def repository(self, repository_id: int) -> RepositoryFacts:
        value = self._json(f"{API_ROOT}/repositories/{int(repository_id)}")
        if not isinstance(value, Mapping):
            raise UpstreamError("REPOSITORY_NOT_FOUND")
        full_name = value.get("full_name")
        if not isinstance(full_name, str) or full_name.count("/") != 1:
            raise UpstreamError("REPOSITORY_MALFORMED")
        owner, name = full_name.split("/")
        license_value = value.get("license")
        spdx = license_value.get("spdx_id") if isinstance(license_value, Mapping) else None
        return RepositoryFacts(
            repository_id=int(value.get("id", -1)),
            node_id=str(value.get("node_id", "")),
            owner=owner,
            name=name,
            archived=bool(value.get("archived", True)),
            license_spdx=spdx if isinstance(spdx, str) else None,
            default_branch=str(value.get("default_branch", "")),
        )

    def branch_head(self, owner: str, name: str, branch: str) -> str:
        url = f"{API_ROOT}/repos/{owner}/{name}/commits/{urllib.parse.quote(branch, safe='')}"
        status, body = self._request(url, accept="application/vnd.github.sha")
        if status == 404:
            raise UpstreamError("BRANCH_NOT_FOUND")
        return _require_sha(body.decode("ascii", "replace").strip(), "BRANCH_HEAD_MALFORMED")

    def path_commits(
        self, owner: str, name: str, head: str, path: str, *, stop_at: str, max_pages: int
    ) -> list[str]:
        _require_sha(head, "HEAD_MALFORMED")
        _require_sha(stop_at, "BOUNDARY_MALFORMED")
        collected: list[str] = []
        for page in range(1, max_pages + 1):
            query = urllib.parse.urlencode({"sha": head, "path": path, "per_page": 100, "page": page})
            value = self._json(f"{API_ROOT}/repos/{owner}/{name}/commits?{query}")
            if not isinstance(value, list):
                raise UpstreamError("HISTORY_MALFORMED")
            for item in value:
                sha = _require_sha(item.get("sha") if isinstance(item, Mapping) else None, "HISTORY_MALFORMED")
                if sha == stop_at:
                    return collected
                collected.append(sha)
            if len(value) < 100:
                break
        raise UpstreamError("HISTORY_INCOMPLETE")

    def path_history(self, owner: str, name: str, head: str, path: str, *, max_pages: int = 20) -> list[str]:
        """AO-0 tooling: every commit touching ``path`` reachable from ``head`` (newest first)."""

        _require_sha(head, "HEAD_MALFORMED")
        collected: list[str] = []
        for page in range(1, max_pages + 1):
            query = urllib.parse.urlencode({"sha": head, "path": path, "per_page": 100, "page": page})
            value = self._json(f"{API_ROOT}/repos/{owner}/{name}/commits?{query}")
            if value is None:
                return collected
            if not isinstance(value, list):
                raise UpstreamError("HISTORY_MALFORMED")
            for item in value:
                collected.append(_require_sha(item.get("sha") if isinstance(item, Mapping) else None, "HISTORY_MALFORMED"))
            if len(value) < 100:
                return collected
        raise UpstreamError("HISTORY_INCOMPLETE")

    def file_at(self, owner: str, name: str, commit: str, path: str) -> FileObject | None:
        _require_sha(commit, "COMMIT_MALFORMED")
        quoted = urllib.parse.quote(path, safe="/")
        value = self._json(f"{API_ROOT}/repos/{owner}/{name}/contents/{quoted}?ref={commit}")
        if value is None:
            return None
        if not isinstance(value, Mapping) or value.get("type") != "file" or value.get("encoding") != "base64":
            raise UpstreamError("FILE_OBJECT_MALFORMED")
        blob_sha = _require_sha(value.get("sha"), "FILE_OBJECT_MALFORMED")
        try:
            data = base64.b64decode(str(value.get("content", "")), validate=False)
        except ValueError:
            raise UpstreamError("FILE_OBJECT_MALFORMED") from None
        if git_blob_sha(data) != blob_sha:
            raise UpstreamError("UPSTREAM_HASH_MISMATCH")
        return FileObject(commit=commit, path=path, blob_sha=blob_sha, data=data)

    def is_ancestor(self, owner: str, name: str, base: str, head: str) -> bool:
        _require_sha(base, "COMMIT_MALFORMED")
        _require_sha(head, "COMMIT_MALFORMED")
        if base == head:
            return True
        value = self._json(f"{API_ROOT}/repos/{owner}/{name}/compare/{base}...{head}?per_page=1")
        if not isinstance(value, Mapping):
            return False
        return value.get("status") in {"ahead", "identical"}


class FixtureUpstreamClient:
    """Deterministic in-memory upstream used by tests and replay evidence.

    ``spec`` shape::

        {"repository": {...RepositoryFacts fields...},
         "branches": {"main": "<sha>"},
         "commits": [{"sha": "<sha>", "parent": "<sha>|null",
                      "files": {"path": "text" | null}}],
         "tamper": ["<commit>:<path>", ...]}

    File contents are cumulative along the parent chain; ``null`` deletes.
    """

    def __init__(self, spec: Mapping[str, Any]):
        self._spec = spec
        repo = spec["repository"]
        self._repository = RepositoryFacts(**repo)
        self._commits = {item["sha"]: item for item in spec["commits"]}
        self._tamper = set(spec.get("tamper", []))
        self.calls: list[tuple[str, ...]] = []

    def _check_repo(self, owner: str, name: str) -> None:
        if (owner, name) != (self._repository.owner, self._repository.name):
            raise UpstreamError("REPOSITORY_NOT_FOUND")

    def _chain(self, head: str) -> list[str]:
        chain = []
        current: str | None = head
        while current is not None:
            if current not in self._commits:
                raise UpstreamError("COMMIT_NOT_FOUND")
            chain.append(current)
            current = self._commits[current].get("parent")
        return chain

    def _files(self, commit: str) -> dict[str, str]:
        state: dict[str, str] = {}
        for sha in reversed(self._chain(commit)):
            for path, text in self._commits[sha].get("files", {}).items():
                if text is None:
                    state.pop(path, None)
                else:
                    state[path] = text
        return state

    def repository(self, repository_id: int) -> RepositoryFacts:
        self.calls.append(("repository", str(repository_id)))
        if repository_id != self._repository.repository_id:
            raise UpstreamError("REPOSITORY_NOT_FOUND")
        return self._repository

    def branch_head(self, owner: str, name: str, branch: str) -> str:
        self._check_repo(owner, name)
        self.calls.append(("branch_head", branch))
        head = self._spec["branches"].get(branch)
        if head is None:
            raise UpstreamError("BRANCH_NOT_FOUND")
        return head

    def path_commits(
        self, owner: str, name: str, head: str, path: str, *, stop_at: str, max_pages: int
    ) -> list[str]:
        self._check_repo(owner, name)
        self.calls.append(("path_commits", head, path, stop_at))
        collected = []
        for sha in self._chain(head):
            if path not in self._commits[sha].get("files", {}):
                continue
            if sha == stop_at:
                return collected
            collected.append(sha)
            if len(collected) > max_pages * 100:
                break
        raise UpstreamError("HISTORY_INCOMPLETE")

    def file_at(self, owner: str, name: str, commit: str, path: str) -> FileObject | None:
        self._check_repo(owner, name)
        self.calls.append(("file_at", commit, path))
        files = self._files(commit)
        if path not in files:
            return None
        data = files[path].encode("utf-8")
        blob_sha = git_blob_sha(data)
        if f"{commit}:{path}" in self._tamper:
            data = data + b"\n# tampered\n"
        if git_blob_sha(data) != blob_sha:
            raise UpstreamError("UPSTREAM_HASH_MISMATCH")
        return FileObject(commit=commit, path=path, blob_sha=blob_sha, data=data)

    def is_ancestor(self, owner: str, name: str, base: str, head: str) -> bool:
        self._check_repo(owner, name)
        try:
            return base in self._chain(head)
        except UpstreamError:
            return False
