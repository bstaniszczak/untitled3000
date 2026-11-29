# Test vectors

Language-neutral test cases for pure logic (`src/untitled3000/core/`): plain JSON that any
implementation or tool can run; the Python suite runs them through `test_vectors.py`. A
vector says *what* the function returns for an input, never how.

## Layout

```
tests/vectors/<area>/<name>.json
```

`<area>` is the logic under test (usually the `core` module, e.g. `patch_lines`), `<name>`
one aspect of it (e.g. `map`, `selection`).

## Schema

```json
{
  "description": "what the cases of this file check",
  "cases": [
    {
      "id": "unique_within_the_file",
      "description": "optional: what this case is about",
      "input": {"...": "the arguments, as a JSON object"},
      "expected": "the result, any JSON value"
    }
  ]
}
```

- **Plain JSON only**: objects, arrays, strings, numbers, `true` / `false` / `null` — no
  tuples, sets, `NaN` / `Infinity`, comments or trailing commas. A missing value is `null`.
- **Positions**: lines and rows are the numbers the function itself uses (say in the file's
  `description` whether 0- or 1-based); character offsets are **code points** (not UTF-8
  bytes, not UTF-16 units).
- Text is UTF-8; line ends inside strings are written as they are (`\n`, `\r\n`).
- Error results are stable codes (`{"error": "crosses_hunks"}`), never messages.
- `id`s are unique within a file; the pytest id is `<area>/<name>/<id>`.

## Running them

`uv run pytest tests/vectors` — one test per case. `test_vectors.py` keeps a table
`ADAPTERS`: `"<area>/<name>"` (or `"<area>"` for every file of the area) → a small function
that takes the case's `input`, calls the real code and returns plain JSON values, which
are compared with `expected`. `test_vector_files_are_well_formed` checks the schema and
that every file has an adapter.

## Adding vectors

New or changed pure-logic behaviour gets vectors in the same commit: add the cases (or a
file) and, for a new file, its adapter. The existing pytest tests stay; vectors state the
behaviour as plain data.

| Area | Files | Code |
|---|---|---|
| `patch_lines` | `map`, `selection`, `find` | `core/patch_lines.py`: rows of a unified diff ↔ review comment lines |
