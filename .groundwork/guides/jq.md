# Pear jq verification

Run from the project root. Review the source and dependencies against the [pure Pear runtime decision](../decisions/pear-runtime.md). See the [evaluation decision](../decisions/evaluation.md) for parser and evaluator fallback, checked reductions and output order. The external Python 3 drivers use only the standard library. They do not establish implementation language or full jq compliance.

## CLI samples and timing

Use a Git working tree with Pear built from commit `bf8a3e2` or later on `PATH`. On Apple silicon, the [driver](../scripts/cli.py) checks `.groundwork/tmp/jq-macos-arm64` against the [1.8.2 release checksum](https://github.com/jqlang/jq/releases/download/jq-1.8.2/sha256sum.txt). Elsewhere, or when the file is absent, it requires `jq-1.8.2` on PATH.

```sh
groundwork trace status
groundwork verify jq-smoke --fresh
groundwork view report <run-id>
```

Add `--trace current` to `verify` only for a matching active trace. Outside a Git working tree, `python3 .groundwork/scripts/cli.py` writes evidence to `.groundwork/tmp/jq-smoke/` without a Groundwork run ID.

The driver runs `pear compile main.pr -O 3 -o .groundwork/tmp/pear-jq-smoke`. Both CLIs get an empty temporary `HOME` under `.groundwork/tmp/` so they cannot load a personal `~/.jq`. The driver passes only synthetic variables to the binaries. Keep the host environment out of filters and evidence.

Inspect `cli.json` for each filter and input. Completed commands compare all stdout bytes and the exit status. For stdout over 1 KiB, the report stores the byte count and SHA-256 digest. The `syntax-error`, `runtime-error` and `buffered-error` samples also compare all stderr bytes against jq 1.8.2 and record `stderr_matches` and diagnostic excerpts.

Check these runtime samples:

- `environment`: `$ENV` and `env` each return `"pear"` for `JQ_SAMPLE` and `null` for `MISSING`.
- `unicode`: `explode` returns `[0,233,127824]` for escaped NUL, é and 🍐. `implode` reconstructs the string.
- `colors`: `-C` forces ANSI output through a pipe. `JQ_COLORS=31:32:33:34:35:36:37:30` sets the string color to `35`.
- `deep-json`, `duplicate-key` and `number-literals`: read 140 nested arrays and the following document, keep the last value of a repeated key, and preserve `9007199254740993`, `1.2300` and `-0`.
- `records` and `mixed-records`: `.name` returns `Ada` then `Lin`. `.request.service` returns `search`, `null`, `null` and `billing` across shared and split lines.
- `cursor-values`: after `search`, raw `.request.service` output contains `a"b`, a NUL byte and `c` on the second line. The next lines return `9007199254740993` and `null` for a missing key.
- `cursor-input-error`: a trailing comma in `tags` invalidates the second record after `.request.service`. Expect only `search` on stdout and exit status 5.
- `guarded-records`: `select(.status >= 400)` uses the last repeated `status` and preserves `500.00` in the projection. Expect IDs `2`, `3` and `4` in order.
- `optional-field` and `shadow-select`: optional access skips a wrong type and continues. A user definition overrides `select`.
- `reduce-integers`, `reduce-mixed` and `reduce-overflow`: check rounding across 2⁵³, a fractional value followed by a missing field, and a sum beyond the signed 64-bit range. Expect `1`, `10.5` and `9223372036854776000`, respectively.
- `sorted-ties`: a slice that splits a tie must preserve input order and return IDs `[2,1]`.
- `buffered-stream` and `buffered-error`: compare all 15,000 lines of `range(15000)`. Check that `search` reaches stdout when the next record causes an error at `<stdin>:4` with exit status 5.

The live checks keep stdin open with `--unbuffered -nc`. Both binaries must emit the first complete line within one second. After receiving `7\n`, `inputs` and `first(inputs)` must emit `7\n` on stdout. With no input, `range(0;1000000)` must emit `0\n`. For `live-stderr`, `inputs | stderr | empty` must write `ready\n` to stderr before EOF. The driver records the stream, bytes, elapsed time and outcome in `cli.json`, then stops and reaps each process. These checks cover the first result only.

The smoke check uses stdin and pipes. It does not exercise streaming named files, module discovery in `~/.jq`, `-L` search precedence or automatic terminal color with `NO_COLOR`.

Inspect `jsonl.json` for one warm-up and five timed runs per binary, in alternating order. Each run filters the same 10,000 request records on stdin. The driver checks all 4,000 expected output rows byte for byte. Medians include startup and pipe I/O. They exclude compilation, fixture generation and comparison. No speed threshold is set.

## Optional upstream survey

Use a fresh build from the previous step and the jq 1.8.2 source tree at `.groundwork/tmp/jq/`:

```sh
python3 -B .groundwork/scripts/survey.py .groundwork/tmp/pear-jq-smoke
```

The [survey](../scripts/survey.py) runs each `tests/*.test` filter twice, in separate processes with identical inputs and options. Each process gets only `LC_ALL=C`, `TZ=UTC` and `PAGER=less`. The survey passes `-L .groundwork/tmp/jq/tests/modules` for fixture modules.

The verified jq 1.8.2 CLI supplies `expected_exit`. The candidate must match that status and the fixture's ordered JSON results, including any output before an error. The survey checks compile diagnostics for `%%FAIL` unless the fixture specifies `IGNORE MSG`. It excludes upstream shell, C API and fuzz tests. A passing smoke check says nothing about the survey result.

To check the survey itself on Apple silicon, use the official binary in both roles:

```sh
python3 -B .groundwork/scripts/survey.py .groundwork/tmp/jq-macos-arm64 --output .groundwork/tmp/jq-reference-results.json
```

The default is up to four workers. Use `--workers 1` to run serially. Depth and large-number probes always run one at a time. Each process has a three-second deadline, a 1 MiB limit per output stream and a 512 MiB memory target. Linux enforces an address-space limit. macOS samples resident memory with `ps`, so a short peak can exceed the target.

Inspect `.groundwork/tmp/jq-survey.json` or specify `--output PATH`. Check both binary hashes against the smoke result. The report groups results by file and records each filter, source line, expected values, exit codes and failure details. Candidate timeouts and detected resource limits count as failures. If the reference hits a limit or terminates by signal, the case is skipped. Exit `1` indicates failures. Exit `2` indicates incomplete coverage or unavailable setup. Exit `0` requires every surveyed case to pass.
