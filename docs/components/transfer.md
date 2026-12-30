# Snapshots (`core/transfer.py`)

A snapshot is a whole graph as JSONL text. It does not depend on the storage backend, so it moves a memory
between Ladybug, JSON and Neo4j, or serves as a backup.

```sh
mem export --out memory.jsonl     # prints the usual JSON envelope with the counts
mem export > memory.jsonl         # prints the snapshot itself, no envelope
mem import memory.jsonl           # into an empty graph
mem import memory.jsonl --merge   # into a graph that already has nodes
```

If `export` without `--out` fails, stdout holds the error envelope and the exit code is not 0. `import` rejects such a file.

## Format

```
{"format": "memory-engine-graph", "version": 1, "identifier": "id", "identity": {...}, "counts": {"nodes": 2, "edges": 1}}
{"type": "node", "id": "epic-1", "class": "WorkItem", "props": {"title": "..."}}
{"type": "node", "id": "task-1", "class": "WorkItem", "props": {"due": {"$date": "2027-03-31"}}}
{"type": "edge", "from": "task-1", "rel": "PART_OF", "to": "epic-1", "props": {"created_at": {"$datetime": "..."}}}
```

- Nodes are sorted by id, edges by `from`, `rel`, `to`. The same graph always gives the same bytes.
- Archived nodes, `created_*` / `updated_*` and edge properties are included.
- `identity` is the [identity stamp](../guides/database-identity.md) of the ontology or project.
- `counts` reveals a truncated file.

## Import rules

1. The file must parse completely. Every damaged line is reported, with its number.
2. The identity must match the ontology or project in use (`ontology_mismatch` otherwise).
3. Every node and edge must fit the ontology. Values are stored as given and never converted, so a value of the
   wrong type is an issue even if the CLI would accept it. All issues are reported.
4. A graph that already has nodes is refused, unless `--merge` is given. With `--merge`:
   - a snapshot node **replaces** the stored node with the same id, with all its properties and outgoing edges, even if
     the stored one is newer; the result lists the replaced ids;
   - stored nodes that are not in the snapshot are kept;
   - the merged graph is validated too, and refused if it has a violation that was not there before.
5. Everything is written in one step, or nothing is.

A graph with existing violations can be exported, but its snapshot is refused on import until they are fixed.
On a Neo4j server, which may hold several ontologies, only nodes of this ontology's classes are exported.

## Functions

They work on text and drivers, not on files or the command line.

| Function | Purpose |
|---|---|
| `create_snapshot(db, ontology)` | `Snapshot(identity, identifier, nodes, edges)` of everything stored |
| `dump_snapshot(snapshot)` | JSONL text |
| `parse_snapshot(text)` | Text or UTF-8 bytes to a `Snapshot`; `ValidationError` lists all damage |
| `snapshot_issues(snapshot, ontology)` | Everything that does not fit the ontology, as a list |
| `validate_snapshot(snapshot, ontology)` | The same plus the identity check, as an error |
| `import_snapshot(db, ontology, snapshot, merge=False)` | Validate and store; returns created, replaced and unchanged nodes |
