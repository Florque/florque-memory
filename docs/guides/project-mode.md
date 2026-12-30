# Project mode

A project memory holds two ontologies in one graph and one database:

- a **work** ontology, by default the bundled `workgraph` (projects, goals, initiatives, epics,
  tasks, documents, signals, actors);
- a **domain** ontology you choose, for example `architecture` (systems, components, data entities,
  decisions, findings) or your own.

Work and domain have different owners and change at different speeds. Work edges to domain items
are the link between "what was done" and "what changed in the system".

To keep one ontology without `workgraph`, for example `family_tree`, choose "One ontology" in `./install.sh`. In
a manifest, name it as `work` and leave out `domain`; its class names then stay unprefixed.

## 1. Write a manifest

```yaml
# payments.yaml
name: payments-platform        # project name; the database and skill are named after it
work: workgraph                # optional, default: workgraph (bundled name or a file path)
domain: architecture           # optional: bundled name or a file path
bridges: workgraph-architecture # optional: bundled bridge set name or a file path
domain_prefix: dom             # optional, default: dom
db: ./memory/payments.lbdb     # optional: where the graph file lives (default: the data dir)
```

Relative paths (`work`, `domain`, `bridges`, `db`) resolve against the manifest's folder. Unknown keys are rejected.
`work` and `domain` must be different ontologies. The manifest only references the ontologies; it holds no schema.

### Keep a project's data in the project

Put the manifest in the project and set `db` next to it:

```
my-project/
  .memory/
    project.yaml        # name, domain, db: ./graph/payments.lbdb
    graph/payments.lbdb # created on first use
  .claude/skills/       # the project skill is linked here
```

```sh
./install.sh      # asks for the project folder and the ontologies; the manifest is written to <project>/.agents/memory/
```

To keep the graph next to the project instead of in `.agents/memory/`, answer the database question with a path
inside the project, such as `my-project/.memory/graph/payments.lbdb`.

Then:

- Add `*.lbdb` and `*.lbdb.wal` to the project's `.gitignore`, or commit them if the graph should be shared
  through git (a binary file, so merges are not possible).
- A Ladybug file must not be on a network filesystem or shared between hosts. Keep it on the machine that
  runs the agent.
- Without `db`, the file lives in the data dir and is named after the project, so anyone running the skill
  from any folder shares it.

Precedence for the file: `--db` or `MEMORY_DB_PATH` first, then the manifest `db`, then the data dir.

## 2. Use it

```sh
mem --project payments.yaml describe          # one guide covering both modules
mem --project payments.yaml db-path           # database file and the identity it will be stamped with
export MEMORY_PROJECT=$PWD/payments.yaml      # or set it once for the session
```

Or build a skill for the project:

```sh
memory-engine skill build-project payments.yaml --out ./payments-memory   # a skill folder, for a manual setup
./install.sh                                                             # the interactive installer, which does this for you
```

## 3. How the domain is named in the graph

Every domain class, enum and edge gets the prefix, so names never collide with the work side:

| In the domain ontology | In the project graph |
|---|---|
| class `Component` | `dom_Component` |
| enum `Status` | `dom_Status` |
| edge `part_of` | `dom_part_of` (relationship `DOM_PART_OF`) |

Property names stay as they are, because they live inside their own node table. The work ontology
is never prefixed, so its data is the same in a standalone database and in a project.

A bare name also works when it is unambiguous: `Component` resolves to `dom_Component`. An exact
match always wins, so a work class called `Component` is never shadowed.

## 4. Bridges: linking work to the domain

Bridges are the links between the two ontologies. They live in their own YAML file, so neither ontology
names the other and the work ontology stays usable on its own:

```yaml
# workgraph-architecture (bundled: ontologies/bridges/workgraph-architecture.yaml)
name: workgraph-architecture
bridges:
  - name: targets           # the edge added to the work class
    from: WorkItem          # a work class, unprefixed
    to: [Component]         # domain classes, unprefixed; the merge adds the prefix
    description: This work changes that component.
```

- Each bridge adds one **optional, multivalued** edge to its work class, pointing at the domain classes in `to`.
- The merge checks both ends. An unknown work class, an unknown or abstract domain class, or a name the work class
  already uses is an error that names the bridge.
- Without a bridges file the project still works; the graph simply has no links.

The bundled set `workgraph-architecture` provides:

| Work class (`from`) | Edge | Domain classes (`to`) |
|---|---|---|
| `WorkItem` | `scope` | `System` |
| `WorkItem` | `targets` | `Component` |
| `WorkItem` | `addresses` | `Finding` |
| `WorkItem` | `changes` | `DataEntity` |
| `WorkItem` | `implements` | `Decision` |
| `Signal` | `measures` | `Component`, `System` |
| `Deliverable` | `realizes` | `Component`, `DataEntity` |

`Deliverable` is a work class: the result of a task, such as a commit, pull request or release. A task links to
its results with the work edge `produces`. A result then `realizes` the domain items it touches. Example:

```sh
mem remember WorkItem -j '{"id":"t-retry", ..., "produces":["commit-abc123"], "targets":["checkout-api"]}'
mem remember Deliverable -j '{"id":"commit-abc123", ..., "realizes":["checkout-api"]}'
mem context checkout-api                # the task and the deliverable show as incoming links
```

To write your own domain ontology and bridges, see [writing ontologies](writing-ontologies.md).

## 5. What the merged project does not do

- **Containment** (the tree that `mem context` walks) is the work ontology's. A domain edge named
  `part_of` becomes `dom_part_of` and is an ordinary edge, not a containment edge.
- **Cross-module requirements** do not exist: a bridge can never make a class uncreatable.
- **Versions** of each module are not recorded. The identity stamp records names and the prefix only
  (see [database identity](database-identity.md)).

## Related

- [Project merge](../components/project.md): how the merge is implemented.
- [Configuration](../components/config.md): manifest loading and the settings for `--project`.
- [Skill generation](../components/skill.md): the "Work and domain" section of a project skill.
