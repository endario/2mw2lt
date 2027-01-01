#!/usr/bin/env bash
# The recipe's digest, sha256:<hex>: over the path and content of each file in .2mw2lt/ci, and of each that
# .2mw2lt/ci/inputs names, one a line, for what linux.sh reads from elsewhere in the repository.
#   recipe.sh [<repository root>]
set -euo pipefail
cd "${1:-.}"
files=$({ find .2mw2lt/ci -type f ! -name .DS_Store; [ ! -f .2mw2lt/ci/inputs ] || grep -v -e '^#' -e '^$' .2mw2lt/ci/inputs || true; } | LC_ALL=C sort -u)
said=$(while IFS= read -r f; do [ -f "$f" ] || { echo "recipe.sh: $f is no file" >&2; exit 1; }; sha256sum -- "$f"; done <<< "$files")
printf 'sha256:%s\n' "$(sha256sum <<< "$said" | cut -d' ' -f1)"
