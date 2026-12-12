#!/bin/sh
# Points a project at a published tag of omniflux-kit and pins its commit in uv.lock, safely. Copy this file to the
# consuming project's scripts/ and run it from anywhere:
#
#   scripts/use-kit.sh v0.1.0
#
# It rewrites the tag of every omniflux-kit source in pyproject.toml, upgrades only the kit's packages in uv.lock,
# fails if the pinned commit is not the tag's, and syncs the environment from the lock. uv runs in its container
# (Docker-only hosts). The repo is public: no credential is needed. uv fetches git sources with the git CLI, which
# the slim uv image lacks, so it is installed first. The tag is checked before anything is rewritten.
set -eu
tag="${1:?usage: use-kit.sh vX.Y.Z}"
repo="https://github.com/anexa-digital/omniflux-kit"
image="${UV_IMAGE:-ghcr.io/astral-sh/uv:0.12.22-python3.14-trixie-slim}"
cd "$(dirname "$0")/.."
# An annotated tag lists its commit on the peeled line (^{}), which sorts last; a lightweight tag has one line.
refs=$(git ls-remote "$repo" "refs/tags/$tag" "refs/tags/$tag^{}") || { echo "cannot reach $repo" >&2; exit 1; }
expected=$(printf '%s\n' "$refs" | tail -n 1 | cut -c1-40)
[ -n "$expected" ] || { echo "$tag is not a tag of $repo" >&2; exit 1; }
sed -i -E "s#(git = \"$repo(\\.git)?\", tag = \")[^\"]+\"#\\1$tag\"#g" pyproject.toml
packages=$(grep -oE '^(omniflux-[a-z]+) *= *\{ *git = "'"$repo" pyproject.toml | sed -E 's/ *=.*//' | sort -u)
[ -n "$packages" ] || { echo "pyproject.toml has no omniflux-kit source" >&2; exit 1; }
upgrades=$(for name in $packages; do printf ' --upgrade-package %s' "$name"; done)
# The whole repository is mounted, so a project in a subdirectory still sees its path sources (../contracts).
root=$(git rev-parse --show-toplevel)
prefix=$(git rev-parse --show-prefix)
docker run --rm -v "$root":/src -w "/src/$prefix" \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e OWNER="$(id -u):$(id -g)" "$image" sh -c "
    export DEBIAN_FRONTEND=noninteractive && apt-get update -qq && apt-get install -y -qq --no-install-recommends git >/dev/null &&
    uv lock$upgrades && uv sync --locked --all-groups -q && chown \"\$OWNER\" uv.lock"
pinned=$(grep -oE "omniflux-kit\\?subdirectory=[^#\"]+#[0-9a-f]{40}" uv.lock | sed 's/.*#//' | sort -u)
if [ "$pinned" != "$expected" ]; then
  echo "uv.lock pins $(echo "$pinned" | tr '\n' ' ')but $tag is $expected" >&2
  exit 1
fi
echo "omniflux-kit $tag pinned at $(echo "$expected" | cut -c1-7) ($(echo $packages | tr ' ' ','))"
