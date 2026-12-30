#!/usr/bin/env sh
# Install florque-memory into a project. Needs uv: https://docs.astral.sh/uv/
#
# From a clone of this repository, it installs that clone:
#
#   ./install.sh
#
# Anywhere else it installs the pinned release from the package index, without a clone:
#
#   curl -LsSf https://raw.githubusercontent.com/Florque/florque-memory/main/install.sh | sh
#   curl -LsSf <same URL> | sh -s -- --dir ~/my-project --domain architecture --yes
#
# It asks for the project folder and the ontologies one by one; options answer in advance (see --help).
# FLORQUE_MEMORY_VERSION picks another release, FLORQUE_MEMORY_SOURCE another package (a wheel file).
set -eu

version="0.1.0" # the release to install; keep equal to `version` in pyproject.toml

die() {
  echo "error: $*" >&2
  exit 1
}

# The clone this script was started from; fails when it was piped into sh or downloaded on its own.
clone_dir() {
  [ -f "$0" ] || return 1
  dir="$(cd "$(dirname "$0")" && pwd -P)"
  [ -f "$dir/pyproject.toml" ] && [ -d "$dir/src/memory_engine" ] && echo "$dir"
}

asks_questions() {
  for arg in "$@"; do
    case "$arg" in --yes | -y | --help | -h) return 1 ;; esac
  done
}

# Everything runs from here, so a download that is cut short runs nothing.
main() {
  command -v uv >/dev/null 2>&1 || die "uv is required: https://docs.astral.sh/uv/"
  if repo="$(clone_dir)"; then
    exec uv run --project "$repo" memory-install "$@"
  fi
  package="${FLORQUE_MEMORY_SOURCE:-florque-memory==${FLORQUE_MEMORY_VERSION:-$version}}"
  set -- uv tool run --python ">=3.11" --from "$package" florque-memory install "$@"
  # piped into sh, stdin is this script, so the questions are answered from the terminal
  if [ ! -f "$0" ] && [ ! -t 0 ] && asks_questions "$@"; then
    (: </dev/tty) 2>/dev/null || die "no terminal to ask questions on; pass --dir FOLDER and --yes (see --help)"
    exec "$@" </dev/tty
  fi
  exec "$@"
}

main "$@"
