# darnit-hello corpus

A starter corpus for the example plugin. Each fixture is a tiny repository
plus a `labels.toml` with the expected outcome per control. The gate in
`tests/darnit_hello/test_hello_corpus.py` runs them through the shared
`darnit.testing` toolkit and fails on a false `PASS`.

| Fixture | Represents |
|---|---|
| `empty` | No README, no license |
| `placeholder` | A README that says only `TODO`, no license |
| `good` | A README that explains the project, plus a license |

Two things worth noticing:

- `HELLO-01.01` requires a README that *documents* the project, so
  `file_exists` finding one is evidence, not a conclusion. On `placeholder`
  the step's raw `PASS` is counted as a false `PASS` even though the control
  never concludes it. That is the lesson: presence is not documentation.
- `HELLO-02.01` requires only that a license file is present, so the same
  handler declares `existence = true` and may conclude `PASS`.

To add a fixture, create a directory with the repository files and a
`labels.toml`; no code change is needed. See
[Testing your plugin's checks](../../../docs/plugin-authoring/testing-your-plugin.md)
for the format.
