#!/usr/bin/env sh
# Install florque-memory into a project. Run it from a clone of this repository:
#
#   git clone git@github.com:Florque/florque-memory.git florque-memory
#   cd florque-memory && ./install.sh
#
# It starts the interactive installer, which asks for the project folder and the ontologies one by one,
# then installs the CLI, the database and the skills into <project>/.agents. Needs uv: https://docs.astral.sh/uv/
set -e
repo="$(cd "$(dirname "$0")" && pwd -P)"
if ! command -v uv >/dev/null 2>&1; then
  echo "error: uv is required: https://docs.astral.sh/uv/" >&2
  exit 1
fi
exec uv run --project "$repo" memory-install "$@"
