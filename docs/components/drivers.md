# Database drivers (`database/`)

The engine depends only on the `GraphDriver` protocol (`database/base.py`). Four implementations
exist: Ladybug (embedded, default), JSON files (embedded), Neo4j (server), and an in-memory fake used by unit tests.

## The protocol

| Group | Methods |
|---|---|
| Schema | `ensure_schema(schema)` |
| Reads | `get_nodes(ids)`, `find_nodes(labels, filters, edge_filters, text, text_keys, exclude, limit)`, `edges(from_ids, to_ids, rel)` |
| Writes | `write_node(id, label, props, create_props, replace_edges)`, `add_edge(...)`, `remove_edge(...)`, `load_graph(nodes, edges)` (snapshot import: values stored as given) |
| Identity | `read_meta(name)`, `write_meta(name, value)` |
| Lifecycle | `close()` |

`ident(name)` in `base.py` is the only way labels, relationship types and property keys reach a query.
It checks that the name is a plain identifier and back-quotes it. Values are always query parameters.

## Opening a driver

`database/__init__.py: open_driver(settings, ontology)`:

1. Build the identity (`core/identity.py`).
2. Ladybug and JSON: open the file or folder (retrying a lock for up to 5 seconds, then `database_busy`). Neo4j: connect
   and verify.
3. Read the stored identity; refuse a mismatch with `ontology_mismatch`. Nothing is created or changed
   on refusal.
4. Ladybug: apply the schema. JSON has none to apply. Neo4j: schema is not applied here; `mem init` creates its constraints.
5. Write the identity if it differs from the stored one (first open, or adoption).

## Ladybug (`ladybug_driver.py`)

- One node table per class and one relationship table per edge type, with typed columns
  (see [schema](schema.md)).
- `ensure_schema` adds missing tables, columns and relationship pairs. A type change is refused.
- The catalogue is read back on open, so queries only use columns that exist.
- The identity lives in the reserved table `_MemoryMeta`, which the catalogue leaves out.
- Only one process can open a file read-write. The engine is designed for one writer per file.

## JSON (`json_driver.py`)

A folder meant to be committed with the source code. Choose it with `backend: json` in the project manifest,
`--backend json` or `MEMORY_BACKEND=json`. The default path is `<data dir>/<name>.graph`.

```
payments.graph/
  memory.json         format, version and the identity stamp
  nodes/task-1.json   one file per node: class, properties and outgoing edges
  .gitignore          ignores the lock, temporary files and staging folders
```

```json
{
  "id": "task-1",
  "class": "WorkItem",
  "props": {
    "created_at": {"$datetime": "2026-12-30T10:00:00.000000Z"},
    "due": {"$date": "2027-03-31"},
    "title": "Add payment step"
  },
  "edges": [
    {"rel": "PART_OF", "to": "epic-1", "props": {"created_at": {"$datetime": "2026-12-30T10:00:00.000000Z"}}}
  ]
}
```

- **Diffs.** Keys and edges are sorted, one per line. A write replaces one file, atomically.
- **Merges.** Branches that add or edit different nodes never touch the same file, so git merges them. Branches
  that edit the same node conflict, at least on `updated_at`: resolve the file by hand. A single sorted file
  would conflict whenever two branches add nodes that sort next to each other.
- **After a merge, run `mem validate`.** It reports what a text merge cannot see, such as an edge whose target was
  deleted on the other branch.
- **Damaged files.** Conflict markers, bad JSON, duplicate keys or a renamed file fail every command with
  `database_error`, naming the file. Nothing is skipped and nothing is written.
- **File names.** An id made of lowercase letters, digits, `.`, `_` and `-` is the file name. Other ids get a readable
  part plus a hash, because file systems may ignore case.
- **Locking.** As with Ladybug, one process at a time can open the graph read-write. If git or an editor changes a
  node file while it is open, writing that node is refused.
- **Cypher.** `mem query` loads the graph into a temporary read-only Ladybug file and runs there, in Ladybug's
  dialect. It is refused while the graph has broken edges.
- **Type changes.** Like Neo4j, stored values keep their type when a slot's type changes; `mem validate` reports
  values that no longer fit.
- The whole graph is read on every command: about 0.15 s for 3,000 nodes, and 1 s for a Cypher query.

## Neo4j (`neo4j_driver.py`)

- Every node has the `Node` label plus its class label. Constraints and an index on the identifier are
  created by `mem init`.
- Cypher labels and relationship types are interpolated only after `ident` checks them. Property keys
  are never interpolated.
- Native driver errors are translated into the `DatabaseError` family.
- The identity is one `_MemoryMeta` node per ontology name, so one server can host several ontologies.
- Install with `pip install 'florque-memory[neo4j]'`.

## Fake (`tests/fakes.py: InMemoryDriver`)

Same semantics as the other two, in memory. Used by unit tests of the engine, parser and skill
generation.

## Contract tests

`tests/integration/test_driver_contract.py` runs the same tests against the fake, Ladybug, JSON and Neo4j. Neo4j
is skipped when no server is reachable. The identity round-trip is part of the contract.

## Related

- [Database identity](../guides/database-identity.md): what the stamp means.
- [Configuration](config.md): how the backend and file path are chosen.

## Read-only access

- **Ladybug:** `read_only=True` opens the file with `Database(path, read_only=True)`. The engine refuses writes;
  a read-only open never creates a database, never writes the identity stamp and never migrates tables.
- **Neo4j:** `read_only=True` runs `read_query` in a read-mode session (`default_access_mode=READ`). The server
  refuses writes inside it. This path is verified only when a Neo4j server is available (`docker compose up -d`).
- A read-write driver refuses `read_query` with `query_failed`, so raw queries always go through a read-only connection.
