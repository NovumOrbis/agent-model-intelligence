from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from src.auto_onboard.policy import load_policy_bundle

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = PROJECT_ROOT / "reference" / "producer-trust-v3.json"
EXPECTED_PATHS = [
    "scripts", "src", "schemas", "public", "data/public-registry", "fixtures", "policy", "pyproject.toml",
]


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(PROJECT_ROOT), *args], check=True, capture_output=True, text=True).stdout.strip()


class ProducerTrustV3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    def test_manifest_identity_matches_git_bound_activation(self) -> None:
        self.assertEqual("1.0.0", self.manifest["schema_version"])
        self.assertEqual("ami-public-reference-v3-producer-trust-2026-09-27", self.manifest["trust_id"])
        self.assertEqual(load_policy_bundle().activation["initial_trust_id"], self.manifest["trust_id"])
        self.assertEqual("NovumOrbis/agent-model-intelligence", self.manifest["repository"])
        self.assertEqual(".github/workflows/public-reference-v3.yml", self.manifest["workflow_path"])
        self.assertEqual("main", self.manifest["branch"])
        self.assertEqual(EXPECTED_PATHS, [item["path"] for item in self.manifest["trusted_objects"]])

    def test_trusted_objects_match_head(self) -> None:
        for item in self.manifest["trusted_objects"]:
            with self.subTest(path=item["path"]):
                self.assertEqual(item["sha"], git("rev-parse", f"HEAD:{item['path']}"))
                self.assertEqual(item["type"], git("cat-file", "-t", f"HEAD:{item['path']}"))

    def test_workflow_profile_matches_head_and_is_schedule_or_manual_only(self) -> None:
        profiles = self.manifest["workflow_profiles"]
        self.assertEqual(1, len(profiles))
        self.assertEqual(git("rev-parse", f"HEAD:{self.manifest['workflow_path']}"), profiles[0]["workflow_blob_sha"])
        self.assertEqual(["schedule", "workflow_dispatch"], profiles[0]["allowed_events"])

    def test_dynamic_outputs_and_consumer_are_outside_the_trust_boundary(self) -> None:
        paths = {item["path"] for item in self.manifest["trusted_objects"]}
        for dynamic in ("reference", "docs/auto-onboard", "tests", ".github"):
            self.assertNotIn(dynamic, paths)
        self.assertIn("policy", paths)

    def test_predecessors_are_empty_for_the_initial_v3_generation(self) -> None:
        self.assertEqual([], load_policy_bundle().predecessors["predecessors"])


NODE_SIMULATION = r'''
const { discover, loadTrustManifest } = require(process.argv[1]);
const manifest = loadTrustManifest(process.argv[2]);
const trustPath = process.argv[3];
const trusted = JSON.parse(require("fs").readFileSync(trustPath, "utf8"));
const profile = trusted.workflow_profiles[0];
const fullName = trusted.repository;
const [owner, repo] = fullName.split("/");
const workflowFile = trusted.workflow_path.split("/").pop();
const calls = [];
const runs = [];
for (let index = 0; index < 150; index += 1) {
  runs.push({ id: 5000 + index, status: "completed", conclusion: "success", head_branch: "main", head_sha: "e".repeat(40),
              event: "schedule", created_at: new Date(Date.parse("2026-10-09T00:00:00Z") - index * 60000).toISOString(),
              head_repository: { full_name: fullName } });
}
runs.push({ id: 42, status: "completed", conclusion: "success", head_branch: "main", head_sha: "d".repeat(40),
            event: "schedule", created_at: "2026-09-20T00:00:00Z", head_repository: { full_name: fullName } });
const ROOT_TRUSTED = "9".repeat(40);
const ROOT_BAD = "8".repeat(40);
function rootEntries(bad) {
  const entries = [{ path: ".github", type: "tree", sha: "1".repeat(40) }, { path: "data", type: "tree", sha: "3".repeat(40) }];
  for (const item of trusted.trusted_objects) {
    if (item.path.includes("/")) continue;
    entries.push({ path: item.path, type: item.type, sha: bad && item.path === "src" ? "0".repeat(40) : item.sha });
  }
  return entries;
}
const seedRegistry = trusted.trusted_objects.find((item) => item.path === "data/public-registry");
const github = {
  rest: {
    actions: {
      listWorkflowRuns: async (options) => {
        calls.push(options);
        const page = options.page || 1;
        const per = options.per_page;
        return { data: { workflow_runs: runs.slice((page - 1) * per, page * per) } };
      },
      listWorkflowRunArtifacts: async (options) => ({ data: { artifacts: [{ id: 900 + (options.run_id % 100), name: process.argv[4], expired: false, expires_at: "2026-12-31T00:00:00Z" }] } }),
    },
    git: {
      getCommit: async (options) => ({ data: { tree: { sha: options.commit_sha === "e".repeat(40) ? ROOT_BAD : ROOT_TRUSTED } } }),
      getTree: async (options) => {
        if (options.tree_sha === ROOT_BAD) return { data: { tree: rootEntries(true) } };
        if (options.tree_sha === ROOT_TRUSTED) return { data: { tree: rootEntries(false) } };
        if (options.tree_sha === "1".repeat(40)) return { data: { tree: [{ path: "workflows", type: "tree", sha: "2".repeat(40) }] } };
        if (options.tree_sha === "2".repeat(40)) return { data: { tree: [{ path: workflowFile, type: "blob", sha: profile.workflow_blob_sha }] } };
        if (options.tree_sha === "3".repeat(40)) return { data: { tree: [{ path: "public-registry", type: seedRegistry.type, sha: seedRegistry.sha }] } };
        throw new Error(`unexpected tree ${options.tree_sha}`);
      },
    },
  },
  paginate: async (method, options) => (await method(options)).data.artifacts,
};
discover({ github, owner, repo, now: Date.parse("2026-10-10T00:00:00Z"), manifest })
  .then((result) => process.stdout.write(JSON.stringify({ ok: true, result, calls })))
  .catch((error) => process.stdout.write(JSON.stringify({ ok: false, error: String(error.message), calls })));
'''


@unittest.skipUnless(shutil.which("node"), "Node.js is required to exercise the discovery helpers")
class ConsumerIsolationTests(unittest.TestCase):
    def simulate(self, helper: Path, manifest: Path, trusted_view: Path, artifact_name: str) -> dict:
        result = subprocess.run(["node", "-e", NODE_SIMULATION, str(helper), str(manifest), str(trusted_view), artifact_name],
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)

    def test_v3_consumer_accepts_trusted_v3_run_beyond_twenty_runs(self) -> None:
        output = self.simulate(PROJECT_ROOT / "reference/v3/discover.js", MANIFEST_PATH, MANIFEST_PATH, "ami-v0-public-reference-v3")
        self.assertTrue(output["ok"], output.get("error"))
        self.assertEqual("42", output["result"]["run-id"])
        self.assertEqual("ami-public-reference-v3-producer-trust-2026-09-27", output["result"]["producer-trust-id"])
        first = output["calls"][0]
        self.assertEqual(".github/workflows/public-reference-v3.yml", first["workflow_id"])
        self.assertTrue(first["created"].startswith(">=2026-07-11"))
        self.assertEqual(2, len(output["calls"]))

    def test_v3_consumer_rejects_v2_trust_view(self) -> None:
        foreign = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        foreign["trust_id"] = "ami-public-reference-v2-producer-trust-2026-09-08"
        foreign["workflow_path"] = ".github/workflows/daily-source-refresh.yml"
        for profile in foreign["workflow_profiles"]:
            profile["workflow_blob_sha"] = "0" * 40
        with tempfile.TemporaryDirectory() as temporary:
            view = Path(temporary) / "foreign-trust.json"
            view.write_text(json.dumps(foreign), encoding="utf-8")
            output = self.simulate(PROJECT_ROOT / "reference/v3/discover.js", MANIFEST_PATH, view, "ami-v0-public-reference-v3")
        self.assertFalse(output["ok"])


class V3ValidatorTests(unittest.TestCase):
    def test_v3_validator_accepts_v3_and_rejects_v2(self) -> None:
        from tests.test_ao8_public_reference_v3 import PublicReferenceV3Tests
        from reference.v3.validate_reference import ReferenceValidationError, validate_reference

        case = PublicReferenceV3Tests("test_genesis_publishes_seed_scope_and_reviewed_catchup_with_zero_observations")
        case.setUp()
        _, reference = case.run_producer()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "models-reference.json").write_text(json.dumps(reference), encoding="utf-8")
            outputs = validate_reference(root)
            self.assertEqual("3.0.0", outputs["reference-version"])
            self.assertEqual("2", outputs["rights-dynamic-included-model-count"])
            v2 = dict(reference, reference_version="2.0.0")
            (root / "models-reference.json").write_text(json.dumps(v2), encoding="utf-8")
            with self.assertRaises(ReferenceValidationError):
                validate_reference(root)


if __name__ == "__main__":
    unittest.main()
