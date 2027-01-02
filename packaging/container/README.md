# darnit container image

Official darnit container image published to `ghcr.io/darnitdevorg/darnit` on every release tag.

> End-user install documentation: [`docs/install/container.md`](../../docs/install/container.md). This README sits next to the Dockerfile and is the source for the image's overview on GHCR.

## Pull

```bash
# Pin to a specific release
docker pull ghcr.io/darnitdevorg/darnit:v0.1.0

# Latest stable
docker pull ghcr.io/darnitdevorg/darnit:latest

# Pre-release (not promoted to :latest)
docker pull ghcr.io/darnitdevorg/darnit:v0.1.0rc1

# Rolling build of main (unsigned)
docker pull ghcr.io/darnitdevorg/darnit:edge
```

## Run

```bash
# Audit the current directory
docker run --rm -v "$PWD:/repo" ghcr.io/darnitdevorg/darnit:latest audit

# Run as the MCP server (stdio)
docker run --rm -i ghcr.io/darnitdevorg/darnit:latest mcp

# Print the bundled version
docker run --rm ghcr.io/darnitdevorg/darnit:latest --version
```

The image's `WORKDIR` is `/repo`. The entrypoint dispatches the first arg to `darnit` (for `audit`/`serve`/`list`/`plan`/`profiles`/`validate`/`init`/`run`/`harness`/`config` / `install`/`--version`/`--help`), to `darnit serve` for `mcp`, or executes the user's command directly otherwise.

## Image contents

- **Base**: `python:3.12-slim-bookworm`
- **darnit**: installed from the release workflow's built wheels for the pinned `darnit-mcp` version (the version is recorded as the `org.opencontainers.image.version` OCI label)
- **CLIs**: `git`, `gh` (GitHub CLI from `cli.github.com`)
- **Runtime user**: `darnit` (uid 10001), non-root

What's deliberately **not** in the image:
- `pip` from a build context (the runtime stage has the venv pre-built; no in-place installs)
- Build toolchain (gcc, make, etc.)
- Apt or pip caches
- Shell history

## Platforms

The release image is multi-arch:
- `linux/amd64`
- `linux/arm64`

`docker pull` automatically selects the right manifest for your host.

## Signatures

Every release tag (stable and pre-release) is signed with cosign keyless OIDC.

```bash
cosign verify ghcr.io/darnitdevorg/darnit:v0.1.0 \
  --certificate-identity-regexp '^https://github\.com/darnitdevorg/darnit/\.github/workflows/release\.yml@' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

The `:edge` rolling build is **not** signed — it's for development only.

## SBOM

Each signed image has an SPDX-JSON SBOM attached via cosign attestation:

```bash
cosign download attestation ghcr.io/darnitdevorg/darnit:v0.1.0 \
  | jq -r '.payload' | base64 -d | jq '.predicate' > darnit-sbom.spdx.json
```

## Size

Compressed-size target: 300 MB (soft). The release workflow records the size in each release's notes and emits a workflow warning if growth exceeds 15% vs. the previous release.

## Building locally

The image is normally built by the release pipeline, but you can build it locally for testing. The Dockerfile installs the darnit wheels from `dist/` in the build context, so build them first:

```bash
# 1. Build the wheels into dist/<package>/, the layout the Dockerfile expects.
while IFS= read -r pkg; do
  [ -z "$pkg" ] && continue
  uv build --package "$pkg" --out-dir "dist/$pkg"
done < packaging/pypi/public-packages.txt

# 2. Export the dependency versions uv.lock pins. The Dockerfile passes this
#    file to pip as --constraint and refuses to build without it.
uv export --frozen --no-dev --no-hashes --no-emit-workspace -o dist/constraints.txt

# 3. Build the image for the current platform. VERSION must be the version
#    of the wheels you just built.
VERSION=$(awk -F'"' '/^version[[:space:]]*=/{print $2; exit}' pyproject.toml)
docker build \
  --build-arg VERSION="$VERSION" \
  -t darnit-local \
  -f packaging/container/Dockerfile \
  .

docker run --rm -v "$PWD:/repo" darnit-local audit
```

The `--build-arg VERSION` is required. The Dockerfile refuses to build without it, and fails if `dist/` has no wheel of that version for one of the darnit packages or no `dist/constraints.txt`. Only the dependencies are downloaded, from PyPI, at the versions `uv.lock` pins.

## Recovery from a bad image

PyPI versions are immutable, container tags are not. If a published image is broken:

- For **`:vX.Y.Z` tags** (immutable in spirit): do **not** repush. Roll forward to `vX.Y.Z+1`. The bad tag stays for historical resolution.
- For **`:latest`**: the next stable release will move it forward automatically.

Detailed procedures: [`packaging/RECOVERY.md`](../RECOVERY.md#container-image).

## See also

- [Container image contract](../../specs/012-packaging-distribution/contracts/container-image-contract.md) — full spec
- [Release workflow](../../.github/workflows/release.yml) — where the image is built and signed
- [User-facing install doc](../../docs/install/container.md)
