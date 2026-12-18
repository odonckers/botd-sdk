#!/usr/bin/env bash
# Sets every package to one version and rewrites CHANGELOG.md, then stages
# both. With no argument, git-cliff picks the version from the commits.
#
#   .github/scripts/version.sh [X.Y.Z]
#
# The release workflow runs it; it needs git-cliff, npm and uv.
set -euo pipefail
cd "$(dirname "$0")/../.."

version="${1:-$(git cliff --bumped-version 2> /dev/null)}"
version="${version#v}"
if ! [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "error: '$version' is not a version such as 0.2.0" >&2
  exit 1
fi
if git rev-parse -q --verify "refs/tags/v$version" > /dev/null; then
  echo "error: v$version is already tagged" >&2
  exit 1
fi

(cd typescript && npm version "$version" --no-git-tag-version --allow-same-version > /dev/null)
(cd python && uv version "$version" --no-sync > /dev/null)
# Go modules take their version from the go/vX.Y.Z tag alone.
git cliff --tag "v$version" --output CHANGELOG.md

git add typescript/package.json typescript/package-lock.json python/pyproject.toml python/uv.lock CHANGELOG.md
echo "$version"
