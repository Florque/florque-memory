# Scripts

## `install.sh`

The entry point for installing florque-memory into a project. Run it from a clone of this repository.

```sh
./install.sh
```

It checks for `uv`, then starts `memory-install` (`src/memory_engine/installer.py`) in the repository's own
environment. The installer asks each question in turn and checks each answer before the next:

1. project folder (required, must exist)
2. project name (default: the folder name)
3. what to keep (default 1), which decides the ontology questions that follow:
   - 1, work only: uses `workgraph`, no further ontology questions
   - 2, work and a domain: work ontology (default `workgraph`), domain ontology, domain prefix (default `dom`) and
     bridges (a bundled set, a YAML file, or `none`)
   - 3, one ontology: a bundled name or a YAML file, used without `workgraph`; written to the manifest as `work`
4. agents (`claude`, `codex`, `pi`; default all three)
5. database file (default `<project>/.agents/memory/<name>.lbdb`)

After the summary is confirmed it:

- creates `<project>/.agents/venv` with `memory-engine` installed from this clone (`uv venv` and
  `uv pip install -e`);
- writes the manifest to `.agents/memory/project.yaml` and builds the skill into `.agents/skills/<name>-memory`
  through `build_project_skill`. Even a single-ontology install is a project, named after the project;
- links the skill into `.claude/skills/` for Claude Code. Codex and Pi read `.agents/skills/` directly;
- writes `.agents/.gitignore`, which ignores the generated `venv/`, `memory/` and `skills/`.

The generated skill's `scripts/mem` runs `.agents/venv/bin/memory-engine`, found relative to the skill folder, and
uses the project's database unless `MEMORY_DB_PATH` is set. It never runs the global CLI.

Re-run it after editing an ontology, a bridges file or the answers. The database is not touched.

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

- [Skill generation](skill.md): what the installer builds.
- [Project mode](../guides/project-mode.md): the manifest and the bridges.
