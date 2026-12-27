# Benchmark Pear jq against jq 1.8.2

On macOS or Linux, follow the README setup for [Pear](../../README.md#build-and-run) and [jq 1.8.2](../../README.md#verify-against-upstream-jq). The [driver](../scripts/bench.py) uses only the Python 3 standard library. From the project root, choose one command:

- `python3 -B .groundwork/scripts/bench.py` writes reports to `.groundwork/tmp/bench/`.
- `groundwork verify jq-bench --fresh` saves reports in the check's evidence directory. Inspect the run with `groundwork view report <run-id>`.

## Workloads

`compact` through `group` use the same 10,000 synthetic JSON Lines requests from [`cli.workload()`](../scripts/cli.py).

| ID | Operation |
| --- | --- |
| `startup` | Run `-n null` without input. |
| `compact` | Read and write compact JSON with `-c .`. |
| `field` | Print each service with `-r .request.service`. |
| `filter` | Use `-c` and `cli.FILTER` to emit ID, service and status for responses with status ≥ 400. |
| `reduce` | Sum `duration_ms` over `inputs`. |
| `sort` | Use `sort_by` to get the IDs of the 10 longest requests. |
| `group` | Use `group_by` to count requests per service. |
| `regex` | Capture the numeric ID from each request path in 1,000 JSON Lines records. |
| `range` | Sum the values from `range(10000)`. |

## Measurements

The driver compiles `main.pr` once at `-O 3` to `.groundwork/tmp/pear-jq-bench`. Both binaries use a temporary `HOME`, `LC_ALL=C` and `TZ=UTC`. For each workload, the driver warms up each binary once. It then runs six measured trials per binary, alternating which runs first. Each process must exit with status 0 and empty stderr. Stdout must match the upstream warm-up byte for byte.

Wall time (ms) covers process launch through exit, including standard I/O through pre-opened temporary files. It excludes compilation, input generation and output checks. `os.wait4` supplies each process's peak resident memory (MiB).

Inspect `benchmark.md` for medians and `benchmark.json` for individual trials. A Pear/jq ratio above 1 means Pear took more time or used more memory for that workload. `result.json` supplies Groundwork with the check outcome and measurements. There is no performance threshold.
