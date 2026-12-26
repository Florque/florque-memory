# florque-memory

## The problem

Working with agents, it is impossible to put all the context into a hand-written prompt. The
knowledge and principles behind a project have to be shared with every agent and every session,
and they keep growing: decisions, components, features, why things are built the way they are.

Storing all of it in Markdown or any other plain text works at first, then stops working. Files
get long, overlap and contradict each other, and nobody can tell which part still holds. Finding
the right fact means reading everything, and the links between facts (this feature needs that
one, this task delivered that change, this component exists because of that decision) are lost
inside prose.

What is needed is a dynamic, structured way to store and retrieve knowledge: a **graph**.

Think of notes for a birthday party: one file for the party plan, one for the main meal, one for each
guest. Each file is a *node*. The connections between them (who is invited, what the meal contains, who
is allergic to what) are *links*, and a set of nodes joined by links is a **graph**. Each link has a name,
so "contains" and "allergic to" are different, and you can follow them one step at a time.

An **ontology** is the description of the graph: what kinds of entry it holds, how each one is stored, and
which relationships are expected between them. In the party example it says that a *person* can be *allergic
to* an *ingredient*, a *dish* *contains* ingredients, a *guest list* *invites* people, and two people can be
*ex partners of* each other. It is written once, and every write is checked against it, so the notes stay
consistent even when many agents write to them.

![Plain text versus graph: six Markdown files on the left, the same items as a graph on the right](docs/img/plain-vs-graph.svg)

*Left: six files whose names say nothing about each other. Right: the same items as a graph. Following the
links shows that the main meal contains walnuts, Peter is allergic to walnuts, and Mark is Anna's ex, so
inviting both is unsafe.*

florque-memory stores work- and domain-related information as a graph of interconnected items.
The connections are logical, not only semantic. For example, a task *produces* a deliverable,
which *realizes* a component, and a feature *requires* another feature *because* of a stated reason. An agent can follow those links
to get exactly the context a task needs, and the ontology guarantees that every write keeps the
graph consistent.

**A structured knowledge layer for agents and apps.**

florque-memory stores what agents learn as a typed graph, defined by **LinkML** ontologies. An ontology
says which classes exist, which fields and relationships are allowed, and what each one is for. Every write
is validated against it, so the data stays structured and trustworthy even when many agents and sessions
write to it over time.

You use it in one of two ways:

- **Work only.** The bundled `workgraph` ontology covers plans and delivery: projects, goals, initiatives,
  tasks, documents, signals and the results of work. It is enough to track what is planned and done.
- **Work and domain.** Add your own domain ontology to describe what the project is made of: features,
  components, decisions, and the principles and reasons behind them. A bridges file links the two, so a
  task can point at the domain items it changes.

The ontology is also the agent's guide. Each class carries a *use when* and a *not for* note, and the
generated skill tells the agent which classes matter, which links to follow and how to write and read them.
So an agent does not need the whole project in its prompt. It asks the graph for what the task needs, and
stores what it learns in the right place.

Each ontology becomes an [Agent Skill](#install-a-skill). Agents can search and load context safely, 
and they can create and update records safely. An invalid write is rejected with the reasons and changes nothing, so the agent fixes it and retries.

Nothing is hard-coded: change the ontology, and the skill, validation and agent guide all follow.
By default the data lives in [Ladybug](https://github.com/LadybugDB/ladybug), an embedded graph
database stored in one file with no server. [Neo4j](#neo4j-backend) is optional.

A memory can hold just a work ontology (plans, goals, what is done) or also a
domain ontology (for software domain: systems, components, findings) in one graph, linked by [bridges](#project-mode-work--domain-in-one-memory) to have graph branches connected.

A minimal domain ontology for a software project could look like this. It has three classes: what the
system *provides*, what it is *made of*, and why it is built that way.

```yaml
id: https://example.com/software-domain
name: software_domain
title: Software domain
description: What a software system provides, what it is made of, and why.
default_range: string
prefixes:
  linkml: https://w3id.org/linkml/
imports: [linkml:types]

slots:
  id: {identifier: true, required: true, description: "Stable id, e.g. checkout-api."}
  name: {required: true}
  summary: {description: "One to three sentences on what this is and why it matters."}
  part_of:
    range: Component
    annotations: {edge: true}
    description: "This component is part of that component."
  depends_on:
    range: Component
    multivalued: true
    annotations: {edge: true, edge_properties: "reason: string (required)"}
    description: "This component needs that component. Say why in reason."
  implements:
    range: Feature
    multivalued: true
    annotations: {edge: true}
    description: "This component implements that feature."
  justified_by:
    range: Decision
    multivalued: true
    annotations: {edge: true}
    description: "This component exists or is shaped this way because of that decision."

classes:
  Feature:
    description: A capability the system provides to its users.
    annotations:
      use_when: Something a user or another system can rely on.
      not_for: Code modules (use Component).
    slots: [id, name, summary]

  Component:
    description: A deployable unit or module that implements features.
    annotations:
      use_when: Something that is built, deployed or run separately.
      not_for: User-visible behaviour (use Feature).
    slots: [id, name, summary, part_of, depends_on, implements, justified_by]

  Decision:
    description: A choice about how the system is built, with the reason for it.
    annotations:
      use_when: A technology, pattern or trade-off that others must respect.
      not_for: Plans or tasks (use WorkItem in the work ontology).
    slots: [id, name, summary]
```



> The Python package and CLI are named `memory-engine`.

## Documentation

- [Documentation index](docs/README.md): every component, with its code and purpose.
- [Writing ontologies](docs/guides/writing-ontologies.md): how to write a domain ontology and a bridges file, and what the engine checks.
- [Project mode](docs/guides/project-mode.md): work and domain ontologies in one memory, and the bridges between them.
- [Database identity](docs/guides/database-identity.md): why a database refuses to open with the wrong ontology.

## Install into a project

The toolkit (the memory CLI, the database and the skills) is installed into your project, under
`.agents/`, so each project has its own memory. Prerequisite: [uv](https://docs.astral.sh/uv/).

1. Clone florque-memory:

   ```sh
   git clone git@github.com:Florque/florque-memory.git florque-memory
   ```

2. Run the installer from the clone:

   ```sh
   cd florque-memory && ./install.sh
   ```

3. The installer asks one question at a time. You give the project folder (required), a name, the work
   ontology (default `workgraph`), the domain ontology (a bundled name, a YAML file, or `none`), the
   bridges between them, the agents to set up (`claude`, `codex`, `pi`), and the database file. Each
   answer is checked before the next question.

4. After you confirm the summary, it installs:

   ```
   <project>/.agents/
     venv/                     the memory-engine CLI, for this project only
     memory/project.yaml       the project manifest: work ontology, and the domain if you chose one
     skills/<name>-memory/     the generated skill; Codex and Pi read this folder directly
   <project>/.claude/skills/<name>-memory   a link to the skill, for Claude Code
   ```

   The database is `.agents/memory/<name>.lbdb` unless you choose another file. The generated `scripts/mem`
   in each skill runs the project's CLI and uses that database.

Re-run `./install.sh` after you edit an ontology, a bridges file or the answers. It regenerates the skill and
refreshes the CLI. The database is never touched. The `venv/`, `memory/` and `skills/` folders are generated
per machine, so the installer writes a `.agents/.gitignore` that ignores them.

What each agent reads:

| Agent | Where it looks for project skills | Set up by the installer |
|---|---|---|
| Claude Code | `.claude/skills/` | a relative link to `.agents/skills/<name>-memory` |
| Codex | `.agents/skills/` | nothing; it reads the folder |
| Pi | `.agents/skills/` | nothing; it reads the folder |

The installer needs an editable clone: the project CLI points at the clone, so keep it where it is.
Start a new agent session in the project to load the skill.

## Use it from Claude

You talk to Claude normally, and the skill tells it how to use the graph. Before writing, it reads
the ontology and searches for existing records, so it updates them instead of creating duplicates.
New records start as `proposed` until someone accepts them.

### With a bundled ontology

With `workgraph-memory` installed:

> What projects are currently in the workgraph?

> Add a project for the florque-memory app, with two objectives: reliable skills and MCP-based install.

> Plan an initiative for LLM evals of the generated skills. Break it into epics and tasks.

> Which work items are still open? Group them by initiative.

> Log a bug under the eval harness epic: runs leak into the real database when MEMORY_DATA_DIR is unset.

With `family-tree-memory` installed:

> Record that Ivan Petrov was born in 1902 in Tula, son of Pyotr and Anna. Source: Tula metric book 1902, entry 114.

> What do we know about Ivan Petrov's parents, and what is still unproven?

### With a custom ontology

Describe your domain and let Claude draft the ontology:

> Create a LinkML ontology for tracking customer orders, products and suppliers. Follow the
> conventions of the ontologies in `ontologies/`: `use_when` / `not_for` annotations on every
> class, and only the supported LinkML subset from the README. Save it as `orders_linkml.yaml`.

Then install it into your project with `./install.sh`, choosing `./orders_linkml.yaml` as the domain
ontology (or as the work ontology for a work-only memory), and start using it in a new session.

> Add supplier Bloomfield Farms and link the tulip products they supply.

If the YAML uses something the engine does not support, the install fails with a list of issues.
Paste them back to Claude to fix. Tips for a good ontology:

- Give every class `use_when` / `not_for` annotations. They steer agents toward the right class.
- Set a schema-level `annotations: {skill_description: "..."}` to replace the generated skill description.
- Stay within the [supported LinkML subset](#supported-linkml-subset).

## Project mode: work + domain in one memory

A project combines two ontologies in one graph and one database:

- a **work** ontology (default `workgraph`): projects, goals, initiatives, epics, tasks, documents,
  signals, actors;
- a **domain** ontology you choose, for example `architecture`: systems, components, data entities,
  decisions, findings.

It is defined by a small manifest that references the two ontologies and, optionally, a bridges file:

```yaml
# payments.yaml
name: payments-platform
work: workgraph        # optional, default workgraph
domain: architecture   # required
bridges: workgraph-architecture   # optional: a bundled name or a file; see writing-ontologies.md
domain_prefix: dom     # optional, default dom
db: ./memory/payments.lbdb   # optional: keep the graph next to the project (default: the data dir)
```

```sh
mem --project payments.yaml describe           # one guide for both modules
mem --project payments.yaml db-path            # database file and the identity it is stamped with
memory-engine skill build-project payments.yaml
```

- **Namespacing.** Domain names get the prefix, so there are no clashes: `Component` is
  `dom_Component`. A bare name still works when it is unambiguous.
- **Bridges.** A separate YAML file names the links: `from` a work class, `to` one or more domain
  classes. Each bridge becomes one optional edge. Neither ontology names the other, so the work
  ontology works on its own. The bundled `workgraph-architecture` set links work items to systems,
  components, findings, data and decisions, and deliverables to components.

Full details, examples and limits: [docs/guides/project-mode.md](docs/guides/project-mode.md).

## Bundled ontologies

`ontologies/` collects ready-to-use ontologies. Where possible they are aligned with open
standards, so the data maps to existing tools. You can use each one by name, and each becomes a
`<name>-memory` skill.

| Name | Skill | What it models | Based on |
|---|---|---|---|
| `workgraph` | `workgraph-memory` | Program management: project, objectives / key results, initiatives → epics → tasks, documents, signals, actors | OKRs + agile work breakdown |
| `architecture` | `architecture-memory` | Software architecture for healthchecks and improvement planning: systems, components, interactions, data, quality objectives, decisions, findings, improvements. It is the domain side of a project | Minimal, domain-agnostic model |
| `family_tree` | `family-tree-memory` | Genealogy: trees, people, families, life events, nested historical places, sources with citation quality; claims stay `proposed` until a source confirms them | [GEDCOM 7](https://gedcom.io/specifications/FamilySearchGEDCOMv7.html) (INDI, FAM, EVEN, PLAC, SOUR, PEDI, QUAY) |

To add one:

1. Put `<name>_linkml.yaml` in `ontologies/`.
2. Cite the standard it follows in `see_also` and in the description.
3. Give every class `use_when` / `not_for` annotations.
4. To link it to a work ontology, write a bridges file (see [writing ontologies](docs/guides/writing-ontologies.md#2-write-a-bridges-file)).

`tests/integration/test_bundled_ontologies.py` picks the new ontology up automatically. It must
load, build a skill and accept its own generated examples on Ladybug.

## Where the data lives

- **One database file per ontology or project.** The default path is `<data dir>/<name>.lbdb`, for
  example `workgraph.lbdb` or `payments-platform.lbdb`. Each skill is isolated, while all projects,
  agents and sessions that use the same ontology or project share one graph.
- **Project-local data.** A project's manifest can set `db`, so its graph lives next to the project
  instead of in the data dir. See [keep a project's data in the project](docs/guides/project-mode.md#keep-a-projects-data-in-the-project).
- **Identity.** Each file records which ontology or project it was created for. Opening it with a
  different domain, a different `domain_prefix`, or a different kind of memory is refused with
  `ontology_mismatch`, and nothing is written. See [docs/guides/database-identity.md](docs/guides/database-identity.md).
- **Data dir** (it also holds the generated skills):

  | OS | Data dir |
  |---|---|
  | macOS | `~/Library/Application Support/memory-engine/` |
  | Linux | `$XDG_DATA_HOME/memory-engine/` (default `~/.local/share/memory-engine/`) |
  | Windows | `%LOCALAPPDATA%\memory-engine\` |

- **Server / container.** Set `MEMORY_DATA_DIR` to persistent storage, such as
  `/var/lib/memory-engine` on a mounted volume. Never use the container's ephemeral filesystem.
  To back up, copy the files while no process has them open.
- **Concurrency.** Only one process at a time can open a file read-write. A command that finds the
  file locked retries for up to 5 seconds, then fails with `"error": "database_busy"`. That is
  enough for several agents on one machine. For many writers or several machines, use
  [Neo4j](#neo4j-backend).

## Viewing the graph

```sh
scripts/explore.sh family_tree          # → http://localhost:8000 (Ladybug Explorer)
scripts/explore.sh workgraph --port 8001 --live
docker stop memory-explorer-family-tree
```

The published `ghcr.io/ladybugdb/explorer` image lags behind and cannot open files written by
newer Ladybug versions ("different version… storage version"). So `explore.sh` builds Explorer
from its MIT source, with `@ladybugdb/core` pinned to the exact `ladybug` version memory-engine
uses (`mem db-path` reports it). The image is cached as `memory-engine/ladybug-explorer:<version>`.
The first build takes a few minutes, and after you upgrade `ladybug` the next run builds a new image.

By default it serves a **snapshot**, copied to `<data dir>/explorer/<name>/` while no process has
the database open, because the container cannot see Ladybug's file lock. Re-run it to refresh the
snapshot after new writes. `--live` serves the real file read-only instead. Don't write with `mem`
while it runs.

## Ontology reference

### How the ontology maps to the graph

- Each concrete class is a node label (Neo4j: plus a shared `:Node` label with a unique `id` constraint;
  Ladybug: a node table with `id` as primary key, and ids are kept unique across tables).
- Slots annotated `edge: true` are relationships, named in UPPER_SNAKE case (`part_of` → `PART_OF`).
  Their targets come from `range` or `slot_usage` `any_of`. Single-valued edges are replaced, not duplicated.
- `edge_properties: "role: Role (required)"` declares typed properties on an edge.
- The containment slot (`part_of`, or one annotated `containment: true`) forms a tree. Cycles are rejected.
- A class's required enum attribute (e.g. `WorkItem.kind`) is its *discriminator*. Annotations on its
  values add constraints: `allowed_parent: "WorkItem:epic,WorkItem:initiative"` and `requires: "serves"`.
- `rules` with `equals_string` preconditions and `required: true` postconditions are enforced.
- Bridges: declared in a bridges file, and checked against both ontologies when the project merges (see [writing ontologies](docs/guides/writing-ontologies.md#2-write-a-bridges-file)).

### Supported LinkML subset

Schema `id/name/title/description/prefixes/default_range/imports (linkml:types only)/annotations`;
classes `is_a/abstract/slots/attributes/slot_usage/rules/annotations`;
slots `identifier/required/range/any_of/multivalued/annotations`;
enums with `permissible_values` and annotations;
types `string, integer, float, double, decimal, boolean, date, datetime, uri, uriorcurie, curie, ncname`.
Anything else is rejected at load time rather than silently ignored.

Load-time checks also catch:

- unknown ranges and slots;
- `is_a` cycles;
- inconsistent `allowed_parent` references;
- **circular requirements**: classes whose required edges can only be satisfied by classes that can
  never be created themselves;
- bridges that name an unknown class, or reuse a slot their work class already has.

---

## Advanced: direct CLI and programmatic use

Agents use the CLI through each skill's `scripts/mem` wrapper. You rarely need to call it yourself.
The sections below cover debugging, scripting and integration. Component-level documentation is in
[docs/README.md](docs/README.md).

### Configuration

| Variable | CLI option | Default |
|---|---|---|
| `MEMORY_BACKEND` | `--backend` | `ladybug` (or `neo4j`) |
| `MEMORY_DATA_DIR` | | per-user data dir (see [above](#where-the-data-lives)); holds the databases and generated skills |
| `MEMORY_DB_PATH` | `--db PATH` | `<data dir>/<name>.lbdb`; `:memory:` for a throwaway graph |
| `MEMORY_ONTOLOGY` | `--ontology PATH\|NAME` | bundled `workgraph` (a skill's `scripts/mem` pins its own) |
| `MEMORY_PROJECT` | `--project PATH` | unset; a project manifest. Replaces `MEMORY_ONTOLOGY` |
| `MEMORY_ACTOR` | | unset; when set, written to `created_by` / `updated_by` |
| `NEO4J_URI` | | `bolt://localhost:7687` |
| `NEO4J_USER` / `NEO4J_PASSWORD` | | `neo4j` / `memory-engine-dev` |
| `NEO4J_DATABASE` | | server default |

CLI options take precedence over environment variables. Set `MEMORY_DB_PATH` (or `--db`) for a
one-off separate graph, for example per client or per experiment. `--ontology` and `--project`
cannot be used together.

### Direct CLI

```sh
uv sync
uv run mem describe              # what the bundled workgraph ontology allows
uv run mem remember Project -p id=florque -p title=Florque -p summary="Flower shop platform."
uv run mem context florque
uv run memory-engine skill build path/to/ontology.yaml   # build a skill without linking it
uv run memory-engine skill build-project payments.yaml   # build a project skill
```

```sh
mem remember WorkItem -j '{"title":"Add payment step","summary":"Wizard step to connect payouts.",
                           "kind":"task","part_of":"init-wizard","depends_on":["task-auth"]}'
```

- Writes upsert by `id`. If `id` is omitted, one is generated (`workitem-1a2b3c4d`).
- Edge slots in the payload replace that slot's edges, and omitted edge slots are kept.
  `link` / `unlink` edit one edge.
- New nodes default to `status: proposed` when the ontology has that status. `null` clears an
  optional property.
- Rejected writes change nothing. On updates, only *new* violations block the write. Violations
  that already existed are reported by `mem validate`.
- Exit codes: `0` success, `1` the request was rejected, `2` the database is unusable
  (`database_busy`, `database_unavailable`, `ontology_mismatch`).

`mem tools` lists the tool names and their arguments, and `mem call <tool> '<json>'` invokes any of them.

### Programmatic use

```python
from memory_engine import OntologyEngine, load_ontology
from memory_engine.database.ladybug_driver import LadybugDriver
from memory_engine.tools import handle_agent_call

ontology = load_ontology("ontologies/workgraph_linkml.yaml")
engine = OntologyEngine(ontology, LadybugDriver("memory.lbdb", ontology.identifier))
engine.init()                    # create the tables
handle_agent_call(engine, "get_context", {"id": "init-wizard"})
# Neo4j: Neo4jDynamicDriver("bolt://localhost:7687", ("neo4j", "memory-engine-dev"))
```

A project is loaded the same way: `from memory_engine.core.project import load_project`, then
`load_project("payments.yaml")` returns the merged ontology.

### Neo4j backend

```sh
uv sync --extra neo4j            # or: pip install 'memory-engine[neo4j]'
docker compose up -d             # Neo4j 5 on bolt://localhost:7687 (neo4j / memory-engine-dev)
export MEMORY_BACKEND=neo4j
uv run mem init                  # constraints + indexes
```

### Ladybug schema and migrations

The database is one file plus a transient `.wal`. The CLI opens it for each command and creates or
migrates the tables on open, so you never need `mem init`. Running it anyway does no harm.
Two ontologies must not share a file, because their tables would clash; the identity stamp now
refuses that (see [database identity](docs/guides/database-identity.md)). Ladybug cannot share one
file across hosts or network filesystems.

Ladybug is schema-first. Each concrete class becomes a node table with typed columns, and each
edge slot becomes a rel table whose FROM/TO pairs are the class pairs the ontology allows
(`core/schema.py`). When the ontology grows (new classes, slots, edge targets or edge properties),
the change is applied the next time the database is opened. A slot's type change (e.g. string →
integer) cannot be migrated in place, and the error says so.

### Layout

```
ontologies/                predefined ontologies, bundled into the wheel (workgraph_linkml.yaml → `workgraph`)
install.sh                 interactive installer: CLI, database and skills into <project>/.agents
scripts/explore.sh         serve a database in Ladybug Explorer
docs/                      component documentation (start at docs/README.md)
src/memory_engine/
  config.py           settings, data dir, bundled ontology lookup, project manifests
  cli.py              `memory-engine` / `mem`
  tools.py            tool registry + handle_agent_call (JSON in, JSON envelope out)
  core/parser.py      LinkML subset → Ontology model, load-time validation
  core/bridges.py     bridges file → validated bridge set
  core/project.py     work + domain ontologies + bridges → one merged ontology (prefixing, bridge edges)
  core/identity.py    identity stamp: what a database was created for, and the refusal
  core/casting.py     loose input (CLI strings, LLM JSON) → declared types
  core/engine.py      OntologyEngine: validated upserts, links, recall, context, validate
  core/guide.py       ontology → agent-facing markdown / JSON
  core/schema.py      ontology → GraphSchema (node/rel tables and typed columns)
  core/skill.py       ontology or project → Agent Skill (SKILL.md, references, scripts/mem)
  core/errors.py      error types and codes
  database/           GraphDriver protocol, open_driver factory,
                      LadybugDriver (embedded, default), Neo4jDynamicDriver (server)
```

### Tests

```sh
uv run pytest                     # unit + Ladybug + driver contract; Neo4j tests skip when it is down
docker compose up -d && uv run pytest tests/integration   # adds the Neo4j runs
```

`tests/integration/test_driver_contract.py` runs the same `GraphDriver` contract against the
in-memory fake, Ladybug and Neo4j, so the backends stay interchangeable. Tests never touch your
real graph or skills, because `MEMORY_DATA_DIR` points at a temp dir for every test.
