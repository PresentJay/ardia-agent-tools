# Local read benchmark

Ardia 0.2.50 / CLI 0.7.0, Apple M4 Pro. A running MCP server opens a fresh background tab, reads one heading on a synthetic loopback page, and closes the tab on every call. Both implementations were warmed up, then measured in alternating order, 15 samples each. No model calls, real accounts, or internet latency.

| Version | Median | p90 |
| --- | ---: | ---: |
| 0.2.0 (`2ade9bc`) | 741.1 ms | 757.0 ms |
| 0.2.1 | 546.4 ms | 576.7 ms |

The median fell by 194.7 ms (26.3%). 0.2.1 calls shared Python functions directly, instead of spawning the Python wrapper for every stage, and batches navigation plus the read through the official CLI. Cleanup still runs separately. These numbers do not measure long-lived parallel loads or represent a browser-to-browser comparison.

Reproduce using [the contributor guide](CONTRIBUTING.md).
