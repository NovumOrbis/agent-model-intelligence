const fs = require("fs");
const path = require("path");

const WORKFLOW_PATH = ".github/workflows/public-reference-v3.yml";
const WORKFLOW_BRANCH = "main";
const ARTIFACT_NAME = "ami-v0-public-reference-v3";
// Aligned with the 90-day artifact retention: every run created within the last
// 91 days is eligible, newest first, bounded by a hard cap of 400 runs.
const SEARCH_WINDOW_DAYS = 91;
const MAX_RECENT_RUNS = 400;
const RUNS_PER_PAGE = 100;
const TRUST_MANIFEST_PATH = path.join(__dirname, "..", "producer-trust-v3.json");
const SHA_RE = /^[0-9a-f]{40}$/;
const ALLOWED_EVENTS = new Set(["schedule", "workflow_dispatch"]);

function exactKeys(value, expected, label) {
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    throw new Error(`${label} has unexpected keys`);
  }
}

function loadTrustManifest(manifestPath = TRUST_MANIFEST_PATH) {
  let value;
  try {
    value = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  } catch (error) {
    throw new Error(`AMI producer trust manifest could not be loaded: ${error.message}`);
  }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new Error("AMI producer trust manifest must be an object");
  }
  exactKeys(
    value,
    ["schema_version", "trust_id", "repository", "workflow_path", "branch", "trusted_objects", "workflow_profiles"],
    "AMI producer trust manifest",
  );
  if (value.schema_version !== "1.0.0") {
    throw new Error("AMI producer trust manifest schema_version mismatch");
  }
  if (typeof value.trust_id !== "string" || value.trust_id.length === 0) {
    throw new Error("AMI producer trust manifest trust_id is invalid");
  }
  if (value.workflow_path !== WORKFLOW_PATH || value.branch !== WORKFLOW_BRANCH) {
    throw new Error("AMI producer trust manifest workflow identity mismatch");
  }
  if (typeof value.repository !== "string" || value.repository.length === 0) {
    throw new Error("AMI producer trust manifest repository is invalid");
  }
  if (!Array.isArray(value.trusted_objects) || value.trusted_objects.length === 0) {
    throw new Error("AMI producer trust manifest trusted_objects is empty");
  }
  const paths = new Set();
  for (const item of value.trusted_objects) {
    if (!item || typeof item !== "object" || Array.isArray(item)) {
      throw new Error("AMI producer trust object is invalid");
    }
    exactKeys(item, ["path", "type", "sha"], "AMI producer trust object");
    if (typeof item.path !== "string" || !item.path || item.path.startsWith("/") || item.path.includes("..")) {
      throw new Error("AMI producer trust object path is invalid");
    }
    if (item.type !== "tree" && item.type !== "blob") {
      throw new Error(`AMI producer trust object type is invalid: ${item.path}`);
    }
    if (!SHA_RE.test(item.sha)) {
      throw new Error(`AMI producer trust object SHA is invalid: ${item.path}`);
    }
    if (paths.has(item.path)) {
      throw new Error(`AMI producer trust object path is duplicated: ${item.path}`);
    }
    paths.add(item.path);
  }
  if (!Array.isArray(value.workflow_profiles) || value.workflow_profiles.length === 0) {
    throw new Error("AMI producer trust manifest workflow_profiles is empty");
  }
  const profileIds = new Set();
  for (const profile of value.workflow_profiles) {
    if (!profile || typeof profile !== "object" || Array.isArray(profile)) {
      throw new Error("AMI producer trust workflow profile is invalid");
    }
    exactKeys(profile, ["profile_id", "workflow_blob_sha", "allowed_events"], "AMI producer trust workflow profile");
    if (typeof profile.profile_id !== "string" || !profile.profile_id || profileIds.has(profile.profile_id)) {
      throw new Error("AMI producer trust workflow profile_id is invalid or duplicated");
    }
    profileIds.add(profile.profile_id);
    if (!SHA_RE.test(profile.workflow_blob_sha)) {
      throw new Error(`AMI producer trust workflow SHA is invalid: ${profile.profile_id}`);
    }
    if (
      !Array.isArray(profile.allowed_events) ||
      profile.allowed_events.length === 0 ||
      new Set(profile.allowed_events).size !== profile.allowed_events.length ||
      profile.allowed_events.some((event) => !ALLOWED_EVENTS.has(event))
    ) {
      throw new Error(`AMI producer trust workflow events are invalid: ${profile.profile_id}`);
    }
  }
  return value;
}

function isUsableArtifact(artifact, now) {
  if (!artifact || artifact.expired !== false || typeof artifact.expires_at !== "string") {
    return false;
  }
  const expiresAt = Date.parse(artifact.expires_at);
  return Number.isFinite(expiresAt) && expiresAt > now;
}

async function resolveGitObject({ github, owner, repo, commitSha, objectPath, treeCache, rootTreeSha }) {
  let treeSha = rootTreeSha;
  const parts = objectPath.split("/");
  for (let index = 0; index < parts.length; index += 1) {
    let entries = treeCache.get(treeSha);
    if (!entries) {
      const response = await github.rest.git.getTree({ owner, repo, tree_sha: treeSha });
      entries = response && response.data && Array.isArray(response.data.tree) ? response.data.tree : null;
      if (!entries) {
        throw new Error(`AMI producer tree could not be read at ${commitSha}`);
      }
      treeCache.set(treeSha, entries);
    }
    const entry = entries.find((item) => item && item.path === parts[index]);
    if (!entry || typeof entry.sha !== "string" || typeof entry.type !== "string") {
      return null;
    }
    if (index === parts.length - 1) {
      return { sha: entry.sha, type: entry.type };
    }
    if (entry.type !== "tree") {
      return null;
    }
    treeSha = entry.sha;
  }
  return null;
}

async function verifyProducer({ github, owner, repo, run, manifest }) {
  if (`${owner}/${repo}` !== manifest.repository) {
    return null;
  }
  if (!run || !SHA_RE.test(run.head_sha || "") || typeof run.event !== "string") {
    return null;
  }
  if (
    run.head_repository &&
    typeof run.head_repository.full_name === "string" &&
    run.head_repository.full_name !== manifest.repository
  ) {
    return null;
  }

  let commit;
  try {
    commit = await github.rest.git.getCommit({ owner, repo, commit_sha: run.head_sha });
  } catch (_) {
    return null;
  }
  const rootTreeSha = commit && commit.data && commit.data.tree && commit.data.tree.sha;
  if (!SHA_RE.test(rootTreeSha || "")) {
    return null;
  }
  const treeCache = new Map();
  let workflowObject;
  try {
    workflowObject = await resolveGitObject({
      github,
      owner,
      repo,
      commitSha: run.head_sha,
      objectPath: WORKFLOW_PATH,
      treeCache,
      rootTreeSha,
    });
  } catch (_) {
    return null;
  }
  if (!workflowObject || workflowObject.type !== "blob") {
    return null;
  }
  const profile = manifest.workflow_profiles.find(
    (item) => item.workflow_blob_sha === workflowObject.sha && item.allowed_events.includes(run.event),
  );
  if (!profile) {
    return null;
  }

  for (const expected of manifest.trusted_objects) {
    let observed;
    try {
      observed = await resolveGitObject({
        github,
        owner,
        repo,
        commitSha: run.head_sha,
        objectPath: expected.path,
        treeCache,
        rootTreeSha,
      });
    } catch (_) {
      return null;
    }
    if (!observed || observed.type !== expected.type || observed.sha !== expected.sha) {
      return null;
    }
  }
  return profile.profile_id;
}

async function discover({ github, owner, repo, now = Date.now(), manifest = loadTrustManifest() }) {
  if (!manifest || manifest.repository !== `${owner}/${repo}`) {
    throw new Error("AMI producer trust manifest repository mismatch");
  }
  const since = new Date(now - SEARCH_WINDOW_DAYS * 24 * 60 * 60 * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
  const listed = [];
  for (let page = 1; page <= MAX_RECENT_RUNS / RUNS_PER_PAGE; page += 1) {
    const response = await github.rest.actions.listWorkflowRuns({
      owner,
      repo,
      workflow_id: WORKFLOW_PATH,
      branch: WORKFLOW_BRANCH,
      status: "completed",
      created: `>=${since}`,
      per_page: RUNS_PER_PAGE,
      page,
    });
    const batch = response.data.workflow_runs || [];
    listed.push(...batch);
    if (batch.length < RUNS_PER_PAGE) {
      break;
    }
  }

  const runs = listed
    .filter(
      (run) =>
        run &&
        run.status === "completed" &&
        run.conclusion === "success" &&
        run.head_branch === WORKFLOW_BRANCH &&
        Number.isSafeInteger(run.id) &&
        SHA_RE.test(run.head_sha || "") &&
        typeof run.event === "string",
    )
    .sort((left, right) => Date.parse(right.created_at) - Date.parse(left.created_at))
    .slice(0, MAX_RECENT_RUNS);

  for (const run of runs) {
    const artifacts = await github.paginate(github.rest.actions.listWorkflowRunArtifacts, {
      owner,
      repo,
      run_id: run.id,
      per_page: 100,
    });
    const matches = artifacts.filter((artifact) => artifact && artifact.name === ARTIFACT_NAME);
    if (matches.length !== 1 || !isUsableArtifact(matches[0], now)) {
      continue;
    }
    const artifact = matches[0];
    if (!Number.isSafeInteger(artifact.id)) {
      continue;
    }
    const profileId = await verifyProducer({ github, owner, repo, run, manifest });
    if (!profileId) {
      continue;
    }
    return {
      "run-id": String(run.id),
      "run-head-sha": run.head_sha,
      "artifact-id": String(artifact.id),
      "producer-trust-id": manifest.trust_id,
      "producer-trust-profile": profileId,
    };
  }

  throw new Error("No usable successful AMI Public Reference V3 artifact from a trusted producer was found in the retention-aligned run scan");
}

module.exports = {
  ARTIFACT_NAME,
  MAX_RECENT_RUNS,
  SEARCH_WINDOW_DAYS,
  TRUST_MANIFEST_PATH,
  WORKFLOW_BRANCH,
  WORKFLOW_PATH,
  discover,
  isUsableArtifact,
  loadTrustManifest,
  resolveGitObject,
  verifyProducer,
};
