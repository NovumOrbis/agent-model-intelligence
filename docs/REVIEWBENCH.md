# ReviewBench adapter

`tools/reviewbench.py`, `tools/reviewbench_batch.py` and `tools/reviewbench_pilot.py` are an offline adapter for results of ReviewBench, a third-party benchmark of AI code reviewers, pinned to one upstream commit. They read result files that the caller already holds locally, check their structure, recompute the published aggregate arithmetic and wrap the outcome as AMI observations. They fetch nothing.

What is here:

- the three tools and their tests (`tests/test_reviewbench_adapter.py`, `tests/test_reviewbench_batch.py`, `tests/test_reviewbench_pilot.py`), which use synthetic inputs only.

What is not here:

- any ReviewBench result, task text, model output or leaderboard value. No real result was ever scored by this code;
- the validation records of the adapter work in the development repository.

The project's own rights review did not clear redistribution of ReviewBench leaderboard data, and the tools mark their output as not for publication. Check the upstream project's terms before using its data.
