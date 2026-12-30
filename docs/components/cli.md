# CLI (`cli.py`)

The `memory-engine` command, also installed as `mem` and `florque-memory`. Every command prints one JSON object,
except `install`, `describe` (markdown) and `export` without `--out` (the snapshot itself).

## Global options

These apply to every command except `install` and `project`, and must come before it.

| Option | Environment variable | Meaning |
|---|---|---|
| `--ontology PATH\|NAME` | `MEMORY_ONTOLOGY` | Single ontology |
| `--project PATH` | `MEMORY_PROJECT` | Project manifest (replaces `--ontology`) |
| `--db PATH` | `MEMORY_DB_PATH` | Ladybug file, JSON graph folder, or `:memory:` |
| `--backend ladybug\|json\|neo4j` | `MEMORY_BACKEND` | Storage backend |

## Commands

| Command | Purpose |
|---|---|
| `install` | Install the toolkit into a project; see [Scripts](scripts.md) |
| `project update [--dir D] [--work REF] [--domain REF] [--domain-prefix P] [--bridges REF] [--dry-run]` | Apply changed ontologies to an installed project; see [Project update](project-update.md) |
| `init` | Create the database: tables or constraints, and the identity stamp (idempotent) |
| `describe [--class C] [--format md\|json]` | The ontology guide |
| `remember CLASS -j JSON` or `-p key=value` | Create or update a node and its edges |
| `set ID FIELD VALUE [--text]` | Change one property; `null` clears it, `--text` takes VALUE literally |
| `link FROM SLOT TO [-p key=value]` | Add one edge |
| `unlink FROM SLOT TO` | Remove one edge |
| `recall CLASS [-w slot=value] [--limit N]` | Exact-match listing |
| `search TEXT [--class C]` | Substring search |
| `get ID [--depth 1-3]` | A node and its neighbours |
| `context ID` | Working context: containment chain, children, links |
| `validate` | Check the whole graph |
| `export [--format jsonl] [--out FILE]` | Write the whole graph as a [snapshot](transfer.md), to stdout without `--out` |
| `import FILE [--merge]` | Load a snapshot (`-` reads stdin) |
| `push [--remote URL] [--merge] [--dry-run] [--timeout S]` | Copy the whole graph to a [remote project](remote.md) (proposed contract, no server yet) |
| `call TOOL JSON` | Invoke an agent tool |
| `tools` | List agent tools |
| `mcp` | Serve the agent tools over [MCP](mcp.md) (stdio); prints protocol messages, not an envelope |
| `db-path` | Database file, Ladybug version and the identity this ontology stamps |
| `skill build ONTOLOGY [--out DIR]` | Generate a single-ontology skill |
| `skill build-project MANIFEST [--out DIR]` | Generate a project skill |

## Exit codes

| Code | Meaning | Examples |
|---|---|---|
| 0 | Success | |
| 1 | Request rejected; fix it using `issues` | validation error, unknown class, not found, invalid ontology, `usage_error` (bad options or JSON), `remote_rejected` |
| 2 | Changing the request will not help | `database_busy`, `database_unavailable`, `ontology_mismatch`, `configuration_error`, `remote_unavailable`, `internal_error` |

## Behaviour

- Command line mistakes are printed as the envelope too, with `usage` and `help` fields.
- Ontology and manifest errors are printed as the error envelope before any command runs.
- `db-path` does not open the database, so it never waits for the file lock.
- `describe` reads the ontology only, so it works without a database.

## Related

- [Configuration](config.md): how the options and variables are resolved.
- [Errors](errors.md): the codes in the envelope.
- [Agent tools](tools.md): the same operations as named tools.
