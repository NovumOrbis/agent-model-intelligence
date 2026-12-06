# Codex Radar adapter fixtures

All four files are project-authored synthetic contract fixtures for the Codex Radar adapter (`src/ingest/codex_radar.py`). None of them contains data fetched from Codex Radar, and none of their values describes a real benchmark, task, price or result.

| File | Shape | How it was made |
|---|---|---|
| `benchmarks.json` | Older catalog shape (`data` plus `meta`) | Written by hand for the adapter's contract tests, with placeholder tasks and models |
| `table_deepswe.json` | Older row-based table shape | Written by hand for the same tests. The `deepswe` id and the model labels are placeholders |
| `benchmarks_live_shape.json` | Catalog with `default_benchmark` and a `benchmarks` array | Written from scratch in November 2026 |
| `table_deepswe_live_shape.json` | Object-keyed live table (`cells` keyed `task\|model\|effort`) | Written from scratch in November 2026 |

**How the two live-shape files were written.** They follow only the field names and types that the adapter accepts and rejects. Every value was invented for the tests:

- benchmark ids, titles, counts, prices, times and the policy version;
- one cell per supported edge case: a scored cell, a zero-rate cell, a cell with no samples, and a single-sample cell.

They replace two earlier live-shape fixtures whose source and redistribution rights could not be shown. Those files are in no commit of this repository.

The file names keep their historical form because the tests refer to them by name.

`config/auto01.production.json` uses the two older-shape fixtures for the AUTO-01 fixture mode.
