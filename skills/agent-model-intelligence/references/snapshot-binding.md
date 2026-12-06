# Snapshot binding

Snapshot selection belongs to the host or `ami-harness`, never to the Skill.
The harness accepts one of the existing shared-resolver modes:

```text
ami-harness --snapshot-path /path/to/immutable/snapshot
ami-harness --snapshot-root /path/to/state --snapshot-id <id>
ami-harness --snapshot-root /path/to/state
```

Pinned snapshots may also require `--expected-content-digest` and/or
`--expected-snapshot-digest`. With no ID, the state root resolves
`channels/latest.json`; only when canonical latest is absent may the resolver
use compatibility `CURRENT.json`. An invalid canonical latest never falls back.
Conflicting or duplicate selectors fail closed.

The harness calls `FoundationSnapshot.resolve` directly and then passes the
validated result to `FoundationQueryCore` and `FoundationSkill`. It never
accepts a snapshot path in request `arguments`, creates a snapshot, mutates a
pointer, or uses a caller argument to bypass validation. Every returned core
result retains its shared schema, snapshot, content-digest, and mapping context.
