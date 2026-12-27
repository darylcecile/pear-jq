# pear-jq

`pear-jq` is a command-line JSON processor written entirely in Pear. It targets [jq 1.8.2](https://github.com/jqlang/jq/releases/tag/jq-1.8.2) compatibility.

## Build and run

Put a [Pear](https://github.com/darylcecile/pear) build from commit `bf8a3e2` or later on `PATH`. Compile and run the CLI from the project root:

```sh
pear compile main.pr -O 3 -o ./jq
./jq --help
```

Use `./jq [options] 'filter' [file ...]`. Omit the files to read from standard input.

```sh
# Print the titles of open issues, one per line.
printf '%s\n' '[{"title":"Fix login","open":true},{"title":"Update docs","open":false}]' |
  ./jq -r '.[] | select(.open) | .title'
# Fix login

# Collect multiple records into an array and sum their counts.
printf '%s\n' '{"count":4}' '{"count":7}' | ./jq -s 'map(.count) | add'
# 11

# Build an object from a shell argument without reading input.
./jq -nc --arg name Ada '{user: $name}'
# {"user":"Ada"}

# Decode a NUL and a Unicode surrogate pair, then show their code points.
printf '%s\n' '"\u0000\ud83c\udf50"' | ./jq -c 'explode | [., implode]'
# [[0,127824],"\u0000🍐"]
```

## Compatibility with jq 1.8.2

The CLI reads standard input and named files incrementally. It processes complete buffered rows in order and limits pending output. Use `--unbuffered` to write each result immediately. This is the default for terminal output. `debug` and `stderr` write to standard error as the filter runs.

Supported pure filters can run directly on compact `std.json` records. Direct field lookups use the last value of a repeated key. When building a tree for a full record or selected object, the CLI falls back to the jq parser for duplicate keys. That parser also handles nesting beyond 128 levels and exact numeric literals such as `1.2300` and `-0`. Other filters use the general evaluator. See the [evaluation design](.groundwork/decisions/evaluation.md) for details.

- `$ENV` and `env` expose the process environment. Missing keys return `null`. Select individual keys to avoid printing secrets.
- If `~/.jq` is a directory, the CLI searches it for modules by default. Use `-L directory` to replace the default search path. Repeat `-L` to search multiple directories. If `~/.jq` is a file, the CLI loads its definitions even with `-L`.
- A nonempty `NO_COLOR` disables automatic color. `-C` forces color and `-M` disables it. `JQ_COLORS` sets the palette.

### Known gaps

- Large JSON values and `--slurp` can use substantial memory. `--rawfile` and `--slurpfile` still read whole files as UTF-8 text.
- Pear skips environment names and values that are not valid UTF-8.
- The CLI does not search the upstream `$ORIGIN/../lib/jq` and `$ORIGIN/../lib` directories relative to the executable. Use `-L` to specify these directories.
- `localtime` and `strflocaltime` use UTC. Some calendar format directives are unavailable.
- Regular expressions do not support backreferences.
- Results for extreme numeric values and stack depth limits can differ from jq.
- Pear jq uses its own numeric instructions for supported filters. It accepts `--debug-trace`, `--debug-trace=all` and `--debug-dump-disasm` without producing jq bytecode traces or disassembly.

## Verify against upstream jq

The verification scripts in `.groundwork/scripts/` use Python 3 and its standard library. Neither Python nor upstream jq is required to run `./jq`.

Download the [jq 1.8.2 release binary](https://github.com/jqlang/jq/releases/tag/jq-1.8.2) for your platform. Make it executable and put it on `PATH` as `jq`. Check that `command -v jq` points to the upstream binary. On Apple silicon, you can instead use this location, where the driver checks the release checksum:

```sh
mkdir -p .groundwork/tmp
curl -fL https://github.com/jqlang/jq/releases/download/jq-1.8.2/jq-macos-arm64 \
  -o .groundwork/tmp/jq-macos-arm64
chmod +x .groundwork/tmp/jq-macos-arm64
```

From a Git checkout, run the smoke check. It builds a separate Pear executable and compares sample output and exit codes with upstream jq.

```sh
groundwork trace status
groundwork verify jq-smoke --fresh
```

Add `--trace current` only if the trace matches your session. Use the returned run ID in `groundwork view report <run-id>`.

For the optional upstream survey, fetch the tagged source once and use the smoke build:

```sh
git clone --depth 1 --branch jq-1.8.2 https://github.com/jqlang/jq.git .groundwork/tmp/jq
python3 .groundwork/scripts/survey.py .groundwork/tmp/pear-jq-smoke
```

The survey writes `.groundwork/tmp/jq-survey.json`. It covers `tests/*.test` and excludes shell, C API and fuzz tests. See the [verification guide](.groundwork/guides/jq.md) for coverage limits, timing details and how to read the reports.

## Benchmark against upstream jq

On macOS or Linux, set up [Pear](#build-and-run) and [upstream jq 1.8.2](#verify-against-upstream-jq). Run this command from the project root with Python 3:

```sh
python3 -B .groundwork/scripts/bench.py
```

The driver builds Pear jq once at `-O 3` and checks output against jq on [nine workloads](.groundwork/guides/bench.md). Open `.groundwork/tmp/bench/benchmark.md` for median wall time and peak resident memory. `benchmark.json` contains the individual trials.

To save the same reports as Groundwork evidence, run `groundwork verify jq-bench --fresh`.
