#!/bin/sh
# Points a project at a published tag of omniflux-kit and pins its commit in uv.lock, safely. Copy this file to the
# consuming project's scripts/ and run it from anywhere:
#
#   scripts/use-kit.sh v0.1.0
#
# It rewrites the tag of every omniflux-kit source in pyproject.toml, upgrades only the kit's packages in uv.lock,
# fails if the pinned commit is not the tag's, and syncs the environment from the lock. uv runs in its container
# (Docker-only hosts); the repo is private, so ~/.git-credentials is mounted read-only for git.
set -eu
tag="${1:?usage: use-kit.sh vX.Y.Z}"
repo="https://github.com/anexa-digital/omniflux-kit"
image="${UV_IMAGE:-ghcr.io/astral-sh/uv:0.12.22-python3.14-trixie-slim}"
cd "$(dirname "$0")/.."
sed -i -E "s#(git = \"$repo(\\.git)?\", tag = \")[^\"]+\"#\\1$tag\"#g" pyproject.toml
packages=$(grep -oE '^(omniflux-[a-z]+) *= *\{ *git = "'"$repo" pyproject.toml | sed -E 's/ *=.*//' | sort -u)
[ -n "$packages" ] || { echo "pyproject.toml has no omniflux-kit source" >&2; exit 1; }
upgrades=$(for name in $packages; do printf ' --upgrade-package %s' "$name"; done)
docker run --rm -v "$PWD":/src -w /src -v "$HOME/.git-credentials":/root/.git-credentials:ro \
  -e UV_PROJECT_ENVIRONMENT=/tmp/venv -e OWNER="$(id -u):$(id -g)" "$image" sh -c "
    git config --global credential.helper store &&
    uv lock$upgrades && uv sync --locked --all-groups -q && chown \"\$OWNER\" uv.lock"
expected=$(git ls-remote "$repo" "refs/tags/$tag" | cut -c1-40)
[ -n "$expected" ] || { echo "$tag is not a tag of $repo" >&2; exit 1; }
pinned=$(grep -oE "omniflux-kit\\?subdirectory=[^#\"]+#[0-9a-f]{40}" uv.lock | sed 's/.*#//' | sort -u)
if [ "$pinned" != "$expected" ]; then
  echo "uv.lock pins $(echo "$pinned" | tr '\n' ' ')but $tag is $expected" >&2
  exit 1
fi
echo "omniflux-kit $tag pinned at $(echo "$expected" | cut -c1-7) ($(echo $packages | tr ' ' ','))"
