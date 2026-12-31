# Push to a remote project (`remote.py`, `core/compat.py`)

> **The wire contract below is a proposal.** No released Florque server implements it yet. The client is tested
> against a small reference server, `tests/reference_server.py`. The contract may change until a server ships.

`mem push` copies a whole local graph to a project on a server, for when a solo project becomes a team's.

```sh
export MEMORY_REMOTE_TOKEN=...                              # only from the environment, there is no option for it
mem push --remote https://florque.example/projects/acme --dry-run   # check everything, upload nothing
mem push --remote https://florque.example/projects/acme
```

| Option | Meaning |
|---|---|
| `--remote URL` | The remote project; default `MEMORY_REMOTE_URL` |
| `--dry-run` | Run every check that needs no upload, and show what would be sent and where |
| `--merge` | Allow a remote that already has nodes |
| `--timeout SECONDS` | Limit for each of the two requests, 120 by default |

**The local graph is only read, and stays the one that `mem` and a skill's `scripts/mem` use.** A push is a copy, not a
switch: later local changes are not sent until you push again, and remote changes do not come back. Working directly on a
remote graph is separate, planned work.

## What leaves your machine

The entire graph: every node and edge with all properties and timestamps, **archived nodes**, and the
`created_by` / `updated_by` names. The snapshot also names the project and its ontologies. `--dry-run` shows the counts, the size, those names
and the address.

Nothing else is sent: no file paths, user name or host name. The requests also carry the token and
`User-Agent: florque-memory/<version>`. As with any connection, the server sees your IP address.

## What is checked

1. The local graph fits its own ontology.
2. The remote is the same project: equal [identity](../guides/database-identity.md).
3. The remote's ontology accepts this graph. The rules of the merged ontology are compared by fingerprint:
   - equal: `"match": "identical"`;
   - different: the graph is validated here against the **remote's** rules. If it fits, the push goes on and reports
     `"match": "compatible"` with the differences. If not, it is refused with every node concerned and the differences.
4. The remote is empty, or `--merge` is given.
5. The snapshot is within the remote's size limit.

The server repeats these checks. Only the server can check the *merged* graph, so `--merge --dry-run` cannot promise
that a merge will be accepted. `--merge` works as in [import](transfer.md#import-rules): nodes with the same id are
replaced, even if the remote ones are newer, and all others are kept.

## When a push fails

| Error | Exit | Meaning |
|---|---|---|
| `usage_error` | 1 | No URL or token, or a URL that is not accepted |
| `validation_error` | 1 | The local graph is empty or violates its ontology |
| `remote_ontology_mismatch` | 1 | Another project, or rules that do not accept the graph |
| `remote_rejected` | 1 | Token refused, remote not empty, graph too large, redirect, or refused by the server's own checks |
| `remote_unavailable` | 2 | Not reachable, timeout, server failure, or an answer that cannot be used |

If the connection breaks during the upload, the message says that the push may or may not have been applied.
**Run the same command again.** Without `--merge`, a push that was applied is recognised (`"outcome": "already_pushed"`).
With `--merge`, it is applied again, with the same result unless somebody edited those nodes in between: their edits
are then replaced. There are no automatic retries.

## Security

- The token goes only into the `Authorization` header. It is removed from any remote text before that is shown.
- `https` is required, with normal certificate checks. `http` is accepted for `localhost`, `127.0.0.0/8` and `::1`.
- Redirects are never followed, so the token cannot reach another address.
- URLs with credentials, a query or a fragment are refused, without repeating them in the message.
- Answers are limited to 8 MiB and checked field by field. Remote text is shortened and stripped of control characters.
- Proxy variables such as `HTTPS_PROXY` are not used. For a private certificate authority, set `SSL_CERT_FILE`.

## Proposed wire contract: `florque-memory-remote/1`

The configured URL names one project. Both requests carry `Authorization: Bearer <token>`. Answers are JSON objects.
A change that breaks clients gets a new contract name and a new path (`/v2`).

### `GET <url>/v1/project`

```json
{
  "contract": "florque-memory-remote/1",
  "identity": {"schema": 1, "kind": "project", "name": "acme", "work": "workgraph", "domain": null, "domain_prefix": null},
  "ontology": {"fingerprint": "sha256:...", "document": {"version": 1, "...": "..."}},
  "graph": {"nodes": 0, "seed_key": null},
  "limits": {"max_snapshot_bytes": 50000000}
}
```

- `identity` is the stamp of `core/identity.py`.
- `document` holds the rules of the merged ontology, below. `fingerprint` is computed from it.
- `seed_key` is the `Idempotency-Key` of the push that filled this graph when it was empty; `null` if there was none,
  or if the graph is empty now.

### `POST <url>/v1/snapshots?merge=true|false`

The body is a [snapshot](transfer.md), byte for byte what `mem export` writes.

| Header | Value |
|---|---|
| `Content-Type` | `application/x-ndjson` |
| `Idempotency-Key` | SHA-256 of the body, hexadecimal; the server verifies it |
| `Florque-Ontology` | The fingerprint of the remote ontology that the client checked against |

The server must, as one step that no other write can interrupt:

1. refuse if its ontology no longer has that fingerprint (`ontology_changed`);
2. if the graph has nodes and `merge` is `false`: answer with the stored result if the key equals `seed_key`,
   otherwise refuse (`graph_not_empty`);
3. validate the snapshot, and the merged graph, by the import rules;
4. store all of it or nothing. If the graph was empty, store the key and the result with it, in the same transaction.

Answer, status 200: `{"imported": {"nodes": 6, "edges": 6}, "created": 6, "replaced": [], "unchanged": 0}`, where
`replaced` lists ids. The client checks that the numbers match what it sent.

### Errors

`{"error": "<code>", "message": "...", "issues": ["..."]}`; `issues` is optional. Any status except 200 means that nothing
was stored, but the client does not rely on that for 408, 429 and 5xx, which may come from a proxy.

| Status | Code | |
|---|---|---|
| 400 | `bad_request` | Unreadable request, or the key is not the hash of the body |
| 401 / 403 | `unauthorized` / `forbidden` | Unknown token / token without the right to push here |
| 404 | `not_found` | No such project |
| 409 | `graph_not_empty`, `ontology_changed` | See above |
| 413 | `too_large` | Over `max_snapshot_bytes` |
| 422 | `invalid_snapshot` | The snapshot or the merged graph does not fit; `issues` says why |

### The ontology document

```
{"version": 1, "identifier": "id", "containment": "part_of",
 "classes": {"WorkItem": {"is_a": null, "abstract": false, "discriminator": "kind",
   "slots": {"title": {"ranges": ["string"], "required": true, "multivalued": false, "identifier": false,
                       "edge": false, "edge_properties": {}}},
   "rules": [{"when": {"kind": "bug"}, "require": ["severity"]}]}},
 "enums": {"WorkItemKind": {"task": {"allowed_parent": ["WorkItem:epic"], "requires": []}}}}
```

It has only what decides whether a graph is valid. Descriptions, titles, comments and the order of declarations are
left out, so rewording an ontology does not change its fingerprint. Equivalent LinkML types are written alike (`uri` as
`string`). The fingerprint is `sha256:` plus the SHA-256 of the document as JSON with sorted keys, no spaces and
`\u` escapes for non-ASCII text.

## Functions

| Function | Purpose |
|---|---|
| `Remote.from_env(url, timeout)` | The configured remote; `ValueError` for a bad URL or token |
| `push(snapshot, ontology, remote, merge=False, dry_run=False)` | All checks and the upload; returns the report |
| `ontology_document(ontology)`, `fingerprint(document)` | The rules as data, and their hash |
| `ontology_from_document(document, name)` | Back to an `Ontology`; `OntologyError` for anything malformed |
| `differences(local, remote)` | What differs, by class, slot, enum and value |
