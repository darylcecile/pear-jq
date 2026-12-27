# Implement jq in pure Pear

**Status:** Accepted

The project requires a pure Pear implementation. Use Pear and its standard library for the CLI and build tools. Keep Python and upstream jq confined to independent verification. The CLI must not delegate filters to external programs or native helpers.

## Build and deployment

Use Pear built from commit `bf8a3e2` or later. Run `pear compile main.pr -O 3 -o ./jq` from the project root. Deploy the executable alone.

## Standard library boundaries

- JSON escapes use `String.from_codepoint`. `codepoint_at`, `codepoints` and `String.from_codepoints` operate on Unicode scalar values, including NUL. Combine a valid JSON surrogate pair before conversion. Pear rejects isolated surrogates.
- `std.env.names()` lists variable names. `std.env.get(name)` returns a `Secret`. Calling `.use()` exposes a plain string to jq filters through `$ENV` and `env`. Run verification with synthetic variables because filters can print them.
- Use `HOME` for the default `~/.jq` module search. `-L` replaces the default search directories. A readable `~/.jq` file still supplies definitions. Honor `NO_COLOR` for automatic color and `JQ_COLORS` for the palette.
- Read named inputs in chunks with `std.stream.reader` and `std.stream.read`. Use the same UTF-8 decoder as stdin because a read can split a character. `std.cli.write_stderr` writes and flushes bytes immediately, including when stderr is redirected.
- Flush buffered stdout with `builder.drain_bytes`. It empties the builder before the write, so a failed partial write cannot replay buffered output.

## Runtime limits

Whole values and slurped inputs still need memory. Pear exposes only UTF-8 environment strings. Local date functions use UTC. Some calendar directives and regex backreferences are unavailable. Extreme numeric values and stack limits can differ from jq. The evaluator has no jq bytecode to trace or disassemble. See [known gaps](../../README.md#known-gaps).
