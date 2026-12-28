<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Audit cache

Darnit saves full audit results so remediation can reuse a recent audit.
If the cache is missing or stale, remediation runs a fresh audit. Filtered
and subset audits do not replace the full-audit cache.

## Location

The default `AuditCacheStore` uses the user's private cache directory (`user_cache_root()`):

```text
<user-cache-root>/audit-cache/<repo-hash>/audit-cache.json
```

`user-cache-root` resolves to `${XDG_CACHE_HOME:-$HOME/.cache}/darnit` on Linux,
`~/Library/Caches/darnit` on macOS, and `%LOCALAPPDATA%\darnit\Cache` on Windows.
On POSIX systems, cache directories are created with `0o700` permissions, cache
files are written with `0o600` permissions, and symlinked or foreign-owned
cache paths are refused. The repository hash is the first 16 hexadecimal
characters of SHA-256 of the checkout's resolved absolute path, so separate
checkouts have separate entries.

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
| Configuration | The framework or resolved operator configuration differs from the configuration used for the cached audit. |
| TTL | The timestamp is missing or invalid, or the entry has expired. |
| Git commit | HEAD changed, or the entry has no commit. |
| Working tree | The checkout changed between clean and dirty, or the saved or current state is unknown because Git could not determine it. |

The configuration check uses a SHA-256 digest of the normalized framework and
operator configuration. The cache stores the digest only, not the configuration.
Changes to pass overrides, custom controls, LLM or trust settings, or framework
configuration therefore cause a cache miss even when the checkout is unchanged.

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

To change the full-audit cache lifetime, set a positive integer in operator
configuration (`~/.config/darnit/config.toml`, or the file selected by
`--operator-config`):

```toml
schema_version = 1

[cache]
ttl_seconds = 300
```

Full-audit readers use this lifetime across frameworks. Retained pending-question
results use the same lifetime and keep the original audit timestamp. `[cache]` controls
expiry independently of `[stores.cache]`, which selects the storage backend.
Repository settings cannot override the lifetime. There is no TTL-specific CLI
flag or `DARNIT_CACHE_TTL` environment override. Per-control TTL overrides and
disabling expiry are not supported (see
[issue #192](https://github.com/darnitdevorg/darnit/issues/192)).

Python callers of `read_audit_cache()` can still pass `ttl_seconds` for an
individual read.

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
