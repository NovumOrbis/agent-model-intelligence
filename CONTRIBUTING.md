# Contributing to AMI

> **Development is paused (research archive).** Active development ended on 31 October 2026. There is no maintenance schedule, release plan, live data production or source-onboarding programme. Issues and pull requests are not actively monitored; the rules below preserve the governance boundary that shaped this repository and apply on a best-effort basis only if a submission is ever reviewed, with no commitment to respond or merge.

Contributions, if inspected at all, must preserve the project's factual, provenance-tracked Foundation boundary and must not re-enable scheduled collection or live services.

## Historical and best-effort contribution boundaries

- Documentation corrections and clarifications.
- Offline tests that protect existing contracts and fail-closed behavior.
- Rights or provenance corrections backed by links to upstream terms.
- Narrowly scoped defect fixes to existing offline contracts (note that `scripts/`, `src/`, `schemas/`, `public/`, `data/public-registry/`, `fixtures/`, `policy/`, `pyproject.toml` and `.github/workflows/public-reference-v3.yml` are pinned in `reference/producer-trust-v3.json`, so modifying any of them breaks `tests/test_ao9_producer_trust_v3.py` unless trust is explicitly rebound by the owner).

Third-party payloads, benchmark-result dumps, scraped data, vendor-document excerpts, and real-data fixtures are not accepted through pull requests. Use synthetic-only fixtures when a test needs data-shaped input.

AMI is not onboarding new upstream data sources or publishing new snapshots. Although `.github/ISSUE_TEMPLATE/source_proposal.yml` is retained as part of the historical repository configuration, do not paste third-party source data into any issue or pull request; unknown provenance remains denied.

Ranking, scoring, recommendation, and routing features remain out of scope for AMI.

## Pull requests

Keep any pull request focused and state its effect on the Foundation boundary and on producer-trust-pinned paths. Inbound terms equal outbound terms (Apache-2.0 for code and schemas, CC BY 4.0 for project-owned documentation). There is no DCO requirement. Support is best-effort only.

Run the relevant offline tests locally and report the exact commands and results. Historical references to release promotion describe the pre-pause governance design; no release or tag promotion is active on this archive.

Please do not include personal contact details, private source material, credentials, or copied third-party data in an issue or pull request.
