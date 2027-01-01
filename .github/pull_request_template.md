## Summary

<!-- Brief description of changes -->

## Type of Change

- [ ] Bug fix (non-breaking change fixing an issue)
- [ ] New feature (non-breaking change adding functionality)
- [ ] Breaking change (fix or feature causing existing functionality to change)
- [ ] Documentation update
- [ ] Refactoring (no functional changes)

## Changelog

- [ ] Added `changes/<PR number>.<type>.md` with the entry users will read (see `changes/README.md`), or this change needs none. Do not edit `CHANGELOG.md`; the release writes it.

## Framework Changes Checklist

If this PR modifies the darnit framework (`packages/darnit/`):

- [ ] Updated the framework spec (`docs/architecture/framework-design.md`) if behavior changed. Do not change the spec version; the maintainer sets it at merge.
- [ ] Ran `uv run python scripts/validate_sync.py --verbose` and it passes

## Control/TOML Changes Checklist

If this PR modifies controls or TOML configuration:

- [ ] Control metadata defined in TOML (not Python code)
- [ ] SARIF fields (description, severity, help_url) included where appropriate
- [ ] Ran validation to confirm TOML schema compliance

## How this was verified

What did you run? Tick every level you actually ran on this branch. "Only CI" is
an acceptable answer; say so rather than ticking more.

- [ ] Nothing beyond CI
- [ ] Unit tests locally (`uv run pytest tests/`), and `uv run ruff check .`
- [ ] darnit against a real repository (name the repository and commit below)
- [ ] On the platform this change is about (OS, shell or terminal below)
- [ ] Added or changed tests for this change

<!--
Below, paste the commands you ran and what you saw, or link a gist:
- For a bug fix: the failure on main, and the result on this branch.
- For a change in behavior: the run against a real repository, not only unit tests.
- For a platform-specific fix (Windows, a shell, a terminal, a filesystem):
  OS and version, Python version, terminal or shell, and whether output went
  to a console, a pipe or a file. If you could not run it on that platform,
  say so and say how you simulated it.
- For GitHub API behavior: the request and response, with tokens and private
  names redacted. The test suite's simulated GitHub cannot show what the real
  API does.
-->

**What I did not test:**

<!-- Anything you could not run or check. "Nothing" only if that is true. -->

## AI assistance

- [ ] No AI assistance was used
- [ ] AI assistance was used

<!-- If used: which tool(s), and which parts of this PR are AI-generated. -->

Who ran the verification above?

- [ ] I ran it myself
- [ ] An AI tool ran it in my session, and I read the output
- [ ] Not run beyond CI

## Additional Notes

<!-- Any additional context, screenshots, or information -->
