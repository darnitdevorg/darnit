# CEL Expression Reference

CEL (Common Expression Language) is used in darnit TOML configurations to evaluate pass results. This reference covers syntax, context variables, and common pitfalls.

## Where CEL is Used

CEL expressions appear in the `expr` field of TOML `[[passes]]` entries:

```toml
[[controls."MY-01".passes]]
handler = "exec"
command = ["gh", "api", "/repos/$OWNER/$REPO"]
output_format = "json"
expr = 'output.json.private == false'
```

After any handler runs, the orchestrator evaluates the `expr` field:
- CEL evaluates to `true` → **PASS**
- CEL evaluates to `false` → **INCONCLUSIVE** (pipeline continues to next pass)
- CEL evaluation error → falls through to handler's exit code / default behavior

## Syntax Rules

CEL uses **C/Java-style syntax**, NOT Python syntax.

### Boolean operators

| Operator | CEL | Python (WRONG) |
|----------|-----|----------------|
| AND | `&&` | ~~`and`~~ |
| OR | `\|\|` | ~~`or`~~ |
| NOT | `!` | ~~`not`~~ |

```
# CORRECT
expr = 'output.json.enabled == true && output.exit_code == 0'
expr = '!(output.any_match)'

# WRONG — will cause parse errors
expr = 'output.json.enabled == true and output.exit_code == 0'
expr = 'not output.any_match'
```

### Comparison operators

Standard C-style: `==`, `!=`, `<`, `>`, `<=`, `>=`

### String operations

```
# Contains
output.stdout.contains("success")

# Starts with / ends with
output.stdout.startsWith("OK")
output.stdout.endsWith(".md")

# Size
output.stdout.size() > 0
```

### List operations

```
# Size
output.json.items.size() > 0

# Check if list contains value
"admin" in output.json.roles

# Exists (any element matches)
output.json.items.exists(x, x.name == "README.md")
```

## Available Context Variables

### For `exec` handler

| Variable | Type | Description |
|----------|------|-------------|
| `output.stdout` | string | Standard output from command |
| `output.stderr` | string | Standard error from command |
| `output.exit_code` | int | Exit code from command |
| `output.json` | object | Parsed JSON (when `output_format = "json"`) |

### For `pattern` handler

| Variable | Type | Description |
|----------|------|-------------|
| `output.any_match` | bool | Whether any content pattern matched |
| `output.files_found` | int | Number of files matching `files` |
| `output.matches` | object | Per-pattern match results |

### For API responses

| Variable | Type | Description |
|----------|------|-------------|
| `response.status_code` | int | HTTP status code |
| `response.body` | string | Response body |
| `response.headers` | object | Response headers |

### Project context

| Variable | Type | Description |
|----------|------|-------------|
| `project.*` | various | Values from `.project/project.yaml` |

## Custom Functions

| Function | Signature | Purpose |
|----------|-----------|---------|
| `file_exists(path)` | `string → bool` | Check if file exists at path |
| `json_path(obj, path)` | `object, string → value` | Extract value using dotted path |

## TOML String Escaping

This is the most common source of bugs. A regex inside a CEL expression goes
through two layers of escaping: TOML reads the string first, then CEL reads the
string literal inside the expression (the `"..."` passed to `matches()`).

### Literal strings (single-quoted) — PREFERRED

In TOML literal strings (`'...'`), backslashes are **literal characters**. TOML
passes them to CEL unchanged.

CEL then expands the escape sequences in its own string literal (the `"..."`
passed to `matches()`): `\\` becomes one backslash, and `\n`, `\t`, `\b`
and the other CEL escapes become control characters. So write **two
backslashes for every backslash the regex needs**:

```toml
# matches() gets the regex  \bversion\s+\d+\.\d+\b
expr = 'output.stdout.matches("\\bversion\\s+\\d+\\.\\d+\\b")'
```

One backslash only works by accident. `\.`, `\d` and `\s` are not CEL
escapes; darnit's CEL library (cel-python) keeps them as written, although the
CEL specification makes an unknown escape a parse error. `\b`, `\t` and the
other CEL escapes are expanded, so with one backslash `\b` becomes a backspace
character and a word boundary silently never matches.

`openssf-baseline.toml` uses the two-backslash form, for example
`Apache-2\\.0` in `OSPS-LE-02.01`.

### Basic strings (double-quoted)

In TOML basic strings (`"..."`), backslashes ARE escape characters, so TOML
expands them before CEL does:

```toml
expr = "output.stdout.matches(\"version\\s+\\d+\\\\.\\d+\")"
# Messy — avoid this. Use literal strings instead.
```

### Escaping in a TOML literal string

| TOML literal string | Regex `matches()` uses | Matches |
|---------------------|------------------------|---------|
| `'\\.'` | `\.` | A literal dot (recommended) |
| `'\.'` | `\.` | A literal dot (works in cel-python only) |
| `'\\\\.'` | `\\.` | A backslash, then any character |
| `'\\b'` | `\b` | A word boundary |
| `'\b'` | A backspace character | A backspace, so a word boundary never matches |
| `'\\n'` | `\n` | A newline |
| `'\n'` | A newline character | A newline |

### Patterns in `regex` and `pattern` steps are not CEL

The `pattern` of a `regex` or `pattern` step goes to Python's `re` directly,
with no CEL layer. There, in a TOML literal string, `'\.env'` matches `.env`,
but `'\\.env'` is a backslash followed by any character and never matches
`.env` (#918). The two-backslash rule above applies only to `expr`.

## Common Pitfalls

### 1. Using Python-style boolean operators

```toml
# WRONG — CEL parse error
expr = 'not output.any_match'
expr = 'output.json.enabled and output.exit_code == 0'

# CORRECT
expr = '!(output.any_match)'
expr = 'output.json.enabled && output.exit_code == 0'
```

### 2. Two backslashes in a `regex` step pattern

```toml
# WRONG — Python re receives \\.env: a backslash, then any character
pattern = { patterns = { env_files = '\\.env' } }

# CORRECT — Python re receives \.env: a literal dot
pattern = { patterns = { env_files = '\.env' } }
```

Inside a CEL `expr` it is the other way round: use two backslashes; see
[TOML String Escaping](#toml-string-escaping).

### 3. Missing parentheses with negation

```toml
# Ambiguous — add explicit parentheses
expr = '!output.any_match'

# Clear
expr = '!(output.any_match)'
```

### 4. Accessing nested JSON without null checks

```toml
# May error if output.json is null or missing key
expr = 'output.json.settings.enabled == true'

# Safer — check key exists first
expr = 'has(output.json.settings) && output.json.settings.enabled == true'
```

### 5. Comparing with wrong types

```toml
# WRONG — exit_code is int, "0" is string
expr = 'output.exit_code == "0"'

# CORRECT
expr = 'output.exit_code == 0'
```

## Examples from OpenSSF Baseline

```toml
# Simple boolean check
expr = 'output.json.two_factor_requirement_enabled == true'

# Negated match (file should NOT exist)
expr = 'output.files_found == 0'

# Combined check
expr = 'output.exit_code == 0 && output.json.default_branch_protection.enabled == true'

# Pattern match result
expr = 'output.any_match'

# Negated pattern match
expr = '!(output.any_match)'
```

## Next Steps

- [Implementation Development](implementation-development.md) — Full implementation guide
- [Tutorial: Add a New Control](../tutorials/add-new-control.md) — Use CEL in practice
- Back to [Getting Started](README.md)
