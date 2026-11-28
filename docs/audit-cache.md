<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Audit cache

Darnit saves full audit results so remediation can reuse a recent audit.
If the cache is missing or stale, remediation runs a fresh audit. Filtered
and subset audits do not replace the full-audit cache.

## Location

The default `AuditCacheStore` uses the system temporary directory:

```text
<tempdir>/darnit/<repo-hash>/audit-cache.json
```

`tempdir` comes from Python's `tempfile.gettempdir()`. The repository hash is
the first 16 hexadecimal characters of SHA-256 of the checkout's resolved
absolute path, so separate checkouts have separate entries.

To choose another filesystem location, set this in operator configuration
(`~/.config/darnit/config.toml`, or the file selected by `--operator-config`):

```toml
schema_version = 1

[stores.cache]
backend = "local-fs"
root = "/absolute/path/to/darnit-cache"
```

With this configuration, the file is `<root>/<repo-hash>.json`.
Other backends can implement the [AuditCacheStore protocol](plugin-authoring/stores.md).

## When cached results are rejected

The cache reader checks these conditions in order:

| Check | Reason for a cache miss |
| --- | --- |
| Read | Missing, unreadable, or malformed entry. |
| Format version | The saved version differs from the current cache format. |
| Scope | The requested framework, level, or repository trust target differs. |
| TTL | The timestamp is missing or invalid, or the entry has expired. |
| Git commit | HEAD changed, or the entry has no commit. |
| Working tree | The checkout changed between clean and dirty. |

For example, a new commit or a clean checkout becoming dirty makes the cache
stale. A level-1 audit cannot supply cached results for level-3 remediation.

The working-tree check compares a boolean, not file contents. Editing an
already-dirty checkout does not by itself invalidate the cache. Changes to
GitHub settings or credentials may also leave it usable. Run a fresh full
audit after such changes.

## TTL and configuration

The default TTL is **3,600 seconds (one hour)** from the saved audit's timestamp.
Reading the entry does not renew it. External evidence, such as GitHub settings,
can change before this expires. For checks based only on repository files,
commit and working-tree checks help detect local changes; TTL also limits how
long cached external observations can be reused without fetching them again.

Python callers of `read_audit_cache()` can pass `ttl_seconds` for an individual
read. Normal full-audit readers use the one-hour default. There is currently no
audit-cache TTL CLI flag, operator setting, or working `DARNIT_CACHE_TTL`
environment override. Configurable TTL is tracked in
[issue #192](https://github.com/darnitdevorg/darnit/issues/192).

## Forcing a fresh audit

Run a new full audit to refresh the results. Application code can explicitly
invalidate the cache with the framework-aware helper, which honors configured
stores:

```python
from darnit.tools.audit import invalidate_full_audit_cache

invalidate_full_audit_cache("/absolute/path/to/repository", "openssf-baseline")
```

Invalidation writes an expired entry rather than deleting it. The file may
remain on disk, but the next read misses and a fresh audit replaces it.
Baseline remediation invalidates the cache after making changes.

For the filesystem backend, deleting the specific cache file also forces a
miss. Stop concurrent runs first and use the configured location when one is
set.

## Concurrent access and failures

The filesystem backend writes a temporary file in the destination directory,
then publishes it using `os.replace()`. Readers see a complete old or new
entry, rather than partially written JSON. A read before the first write can
still miss.

There is no lock around an entire audit. Concurrent writers to the same key
can replace each other's results; the last replacement wins. Independent CI
jobs should use separate checkout paths or cache roots when they need isolation.
Custom backends may have different concurrency guarantees.

Read failures are treated as cache misses. Write and invalidation failures are
logged without failing the audit; failed invalidation may leave an old entry
usable. The cache is a performance aid rather than a durable audit record.
