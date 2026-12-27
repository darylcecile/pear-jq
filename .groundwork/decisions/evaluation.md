# Evaluate supported records in compact form

**Status:** Accepted

Avoid building and copying full `Value` trees when a filter needs only selected fields. Use source text or `std.json.Value` where possible. The general evaluator still uses `Value`. All paths use [pure Pear](pear-runtime.md).

## Parsing and evaluation

- Use `duplicates: "last"` for direct field selection in projections, reductions and ordering. This matches jq without tracking every key. `std.json` still validates skipped and overwritten values.
- When a full tree or a selected object contains duplicate keys, retry the row with the jq parser at the original input position. Also retry for excessive nesting, multiple documents or required numeric spellings that `std.json` would change.
- Compile supported pure filters once to a register program with numeric opcodes. These instructions are specific to Pear jq. They cannot produce upstream jq bytecode traces or disassembly.
- Use the general evaluator for unsupported filters, including updates and general generators. If an instruction cannot handle a record, evaluate that same record with its original source position. Never retry a record after writing any of its results.
- For simple arithmetic reductions over `inputs`, collections or `range`, use native Pear integers only while the operation is exact and preserves the sign of zero. Check operands and intermediate results. Resume with ordinary jq operations at the first unsupported step, without reading the input again or repeating earlier steps.
- For eligible `--slurp` pipelines with `sort_by` or `group_by` followed by a slice or summary, keep source rows and their keys in input order. Keys must be all integers or all strings. Build trees only for rows the result needs. On fallback, expand the saved rows in input order.
- Use a stable merge sort on ordinary Pear lists of row indices. This preserves input order for equal keys. Packed index access was slower in trials.

## Batching and output

Process complete buffered rows in order. Advance past only the rows the program handled. Leave the first unsupported row and any incomplete line for the normal reader.

For literal field paths, use `std.json.select_field` for an unguarded lookup such as `.name`. Use a document cursor and `field_at` for nested paths or leading comparisons against literals. Validate the whole row, but check numeric spelling only in values used by the comparison or output.

For compact output such as `select(.status == "open") | {id, title}`, test the guard first. Build the object directly only when keys are fixed and unique and every field path yields a scalar already formatted for the requested output. Finish the object before writing so any failure can return the untouched row to the normal reader.

Batched `inputs` reductions can also use `select_field`. Accept only exact integer tokens except negative zero. Check each arithmetic result before advancing.

Keep pending stdout bounded and flush with `builder.drain_bytes` before diagnostics and at exit. `stdout_writer` was slower in trials. Flush earlier results before writing large results directly. With `--unbuffered` or terminal stdout, write each result immediately. The buffer limit does not bound memory for a single value, a rendered result or `--slurp`.
