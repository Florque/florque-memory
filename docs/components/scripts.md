# Scripts

## `install.sh`

The entry point for installing florque-memory into a project. One script serves both cases:

```sh
./install.sh                                  # in a clone: installs that clone
curl -LsSf <raw URL of install.sh> | sh       # elsewhere: installs the pinned release
```

It checks for `uv`, then starts the installer (`src/memory_engine/installer.py`):

- in a clone, `memory-install` in the repository's own environment;
- otherwise, `florque-memory install` from the pinned `florque-memory` release, through `uv tool run`. This needs the
  release on PyPI, which is **not published yet**. `FLORQUE_MEMORY_VERSION` picks another version. When the script is
  piped into `sh`, questions are read from the terminal (`/dev/tty`); without a terminal, pass `--dir` and `--yes`.

All arguments go to the installer. It asks each question in turn and checks each answer before the next:

1. project folder (required, must exist)
2. project name (default: the folder name)
3. what to keep (default 1), which decides the ontology questions that follow:
   - 1, work only: uses `workgraph`, no further ontology questions
   - 2, work and a domain: work ontology (default `workgraph`), domain ontology, domain prefix (default `dom`) and
     bridges (a bundled set, a YAML file, or `none`)
   - 3, one ontology: a bundled name or a YAML file, used without `workgraph`; written to the manifest as `work`
4. agents (`claude`, `codex`, `pi`, `cursor`; default all)
5. storage (`ladybug`, one file, or `json`, a folder that can be committed; default `ladybug`)
6. database (default `<project>/.agents/memory/<name>.lbdb`, or `.graph` for JSON)

### Options

| Option | Answers | Default with `--yes` |
|---|---|---|
| `--dir FOLDER` | 1 | none: required |
| `--name NAME` | 2 | the folder name |
| `--work ONTOLOGY` | 3, work or single ontology | `workgraph` |
| `--domain ONTOLOGY\|none` | 3, domain | `none`; required with `--bridges` or `--domain-prefix` |
| `--domain-prefix PREFIX` | 3, prefix | `dom` |
| `--bridges BRIDGES\|none` | 3, bridges | `workgraph-architecture` for that pair, otherwise `none` |
| `--agents LIST` | 4 | all |
| `--storage ladybug\|json` | 5 | `ladybug` |
| `--db PATH` | 6 | `<project>/.agents/memory/<name>.lbdb` or `.graph` |
| `--yes`, `-y` | the confirmation, and never prompts | |

A given option skips its question; without `--yes` the others are still asked. Any ontology option replaces the
"what to keep" question. Options are checked by the same rules as answers, and an invalid one is an error (exit code 2).

### What it does

After the summary is confirmed it:

- creates `<project>/.agents/venv` and installs the CLI there: editable from a clone, or exactly the running version
  (`florque-memory==<version>`) from a release. `FLORQUE_MEMORY_SOURCE` overrides this with a wheel file or any
  requirement `uv pip install` accepts, and `install.sh` honours it too. For another index, set uv's own `UV_INDEX`
  or `UV_FIND_LINKS`;
- runs that CLI's `init`, which creates the database (tables and identity stamp) or checks and migrates an existing
  one. If the database belongs to another ontology or project, the installer stops with the reason and leaves the
  existing manifest and skill as they were;
- writes the manifest to `.agents/memory/project.yaml` and builds the skill into `.agents/skills/<name>-memory`
  through `build_project_skill`. Even a single-ontology install is a project, named after the project;
- links the skill into `.claude/skills/` for Claude Code. Codex, Pi and Cursor read `.agents/skills/` directly;
- for Cursor, adds a rule and an [MCP server entry](mcp.md#cursor) in `.cursor/`;
- writes `.agents/.gitignore`, which ignores `venv/`, `memory/` and `skills/`; with JSON storage it ignores
  `venv/`, `skills/` and Ladybug files, so the graph and the manifest can be committed.

The generated skill's `scripts/mem` runs `.agents/venv/bin/memory-engine`, found relative to the skill folder, and
uses the project's database unless `MEMORY_DB_PATH` is set. It never runs the global CLI.

### Running it again

What the database holds is kept. The existing manifest supplies the defaults, so `--yes` without other options
refreshes the CLI and the skill and changes no setting. Agents default to those set up before; on a computer without
the skill, such as a new clone, to all. A manifest that cannot be read is an error, not overwritten. If the project
folder was moved or copied, it uses the database in its own `.agents/memory`.

To apply an edited ontology, use [`mem project update`](project-update.md): it checks the stored entries first, which
the installer does not.

### JSON storage and git

The manifest then holds paths relative to itself for everything inside the project, so it works in any clone. The
installer warns about files outside the project and about a `.gitignore` that hides the graph. In a clone, run it
again (`--dir FOLDER --yes`) to create the CLI and the skill around the committed graph.

Changing `--storage` is refused while the old graph exists, because the new one would start empty. The message lists
the steps: `mem export`, move the old graph away, install with the new storage, `mem import`.

## `explore.sh`

Serves a database in Ladybug Explorer for browsing.

```sh
scripts/explore.sh family_tree                     # snapshot at http://localhost:8000
scripts/explore.sh workgraph --port 8001 --live    # read-only view of the live file
```

The official Explorer image lags behind the Ladybug version in use, so the script builds Explorer from
source, pinned to the same Ladybug version. The default serves a snapshot copied while no process holds
the database. `--live` serves the real file read-only; do not write with `mem` while it runs.

## Related

- [Project update](project-update.md): changing the ontology of an installed project.
- [Skill generation](skill.md): what the installer builds.
- [Project mode](../guides/project-mode.md): the manifest and the bridges.
