# Changelog fragments

Pull requests do not edit `CHANGELOG.md`. Each change adds its entry here as
its own file, and the release collects the files into `CHANGELOG.md`. Two open
pull requests never touch the same file, so they never conflict over the
changelog.

## Adding an entry

Name the file `<number>.<type>.md`:

- `<number>` is the pull request number, or the issue number if you don't
  have the pull request number yet. For a second entry from the same pull
  request, add a suffix: `123-2.fixed.md`.
- `<type>` is the `CHANGELOG.md` heading the entry goes under: `added`,
  `changed`, `deprecated`, `removed`, `fixed` or `security`.

The file holds the entry text as it should appear in `CHANGELOG.md`, without
the leading `- `. For example, `changes/856.fixed.md`:

```markdown
`darnit audit` and `darnit plan` now exit 1 with an error when `--include`,
`--exclude` or `--tags` leave no controls (fixes #856).
```

Describe what a user of darnit will notice, and reference the issue it fixes.

## When an entry is required

CI (the `Changelog` workflow) fails a pull request that:

- edits `CHANGELOG.md`;
- changes anything under `packages/` and adds no fragment, unless it has the
  `skip-changelog` label, which a maintainer adds for a change users will not
  notice, such as a refactor;
- adds a file here whose name does not follow the pattern above, or that is
  empty.

Check locally with:

```bash
python scripts/changelog.py check --base upstream/main
```

## At release

The maintainer cutting the release runs:

```bash
python scripts/changelog.py collect X.Y.Z
```

It turns `## [Unreleased]` into `## [X.Y.Z] - <today>`, adds each fragment
under its heading, newest pull request first, above the entries already there,
merges repeated headings, deletes the fragments, and leaves an empty
`## [Unreleased]` on top. `--dry-run` prints the result without changing
anything.
