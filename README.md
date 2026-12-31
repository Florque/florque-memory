# florque-memory

**A shared, structured memory for AI agents and the people who work with them.**

AI agents such as Claude Code forget everything when a session ends. florque-memory gives them a place to
keep what they learn about your project, how the pieces connect, and why things are the way they are. The
next session, or a different agent, picks up from there.

**For engineers:** With a knowledge of what is agentic AI you may skip till the section [For developers](#for-developers).

## The problem

An AI agent knows only what you tell it. You can't fit a whole project into one prompt: the decisions, the
rules, the history, who is responsible for what, and why. And that knowledge keeps growing.

The usual fix is a folder of notes in plain text or Markdown (`.md` files). It works at first. Then the notes
get long, overlap and contradict each other, and nobody knows which one still holds. To find one fact, the
agent has to read a lot of text. Worse, the *connections* between facts are buried in sentences, or were never
written down.

## The idea: a graph instead of a pile of notes

Imagine you are planning a birthday party, with one note for the plan, one for the main meal, one for the
guest list and one for each guest.

![Six Markdown files on the left, the same items connected as a graph on the right](docs/img/plain-vs-graph.svg)

On the left, nothing looks wrong. On the right, the same information is connected, and two problems stand out:

- The main meal *contains* walnuts, and Peter is *allergic to* walnuts.
- Anna and Mark are both invited, and Mark is Anna's *ex*. Seat them together at your own risk.

No single note says "this party has a problem". You see it only by following the connections.

That is a **graph**: items (*nodes*) joined by named connections (*links*, also called *edges* or
*relationships*). The name matters. "Contains" and "allergic to" both lead to walnuts, but they mean very
different things. A text search finds notes that *mention* walnuts; a graph also records *how* each item
relates to them.

## The rulebook: an ontology

A graph with no rules soon turns into another mess. One agent writes "guest", another writes "invitee", and a
third links Peter to the wrong thing.

An **ontology** is the description of what to store in the graph, how to store it, and which relationships to
expect between the entries. For the party, it would say:

| The ontology defines | Party example |
|---|---|
| What kinds of entry exist (*classes*) | person, dish, ingredient, guest list |
| What to write down about each (*fields*) | a person has a name; a dish has a name and a serving time |
| Which links are allowed (*relationships*) | a dish *contains* an ingredient; a person is *allergic to* an ingredient |
| What is mandatory (*rules*) | every dish must list its ingredients |

Think of a paper form: it has labelled boxes, some are required, and the clerk hands it back if you leave one
empty. florque-memory is that clerk. It checks every entry against the ontology **before** saving it. If
something is wrong, nothing is saved, and the agent is told exactly what to fix.

A real example: an agent tries to mark a task as done without saying what came out of it. The reply is:

> `produces` is required (required when status=done: A done work item must have at least one deliverable.)

The check covers structure, not truth. It makes sure a dish lists its ingredients; it can't know whether you
listed the right ones. That is why new entries normally start as `proposed`, until someone accepts them.

## What you can keep in it

Most memories have one or two parts.

**1. Work: what we are doing.** This part is ready to use and is called `workgraph`. It covers projects, goals,
tasks, documents, observations (such as feedback or a metric), people, and *deliverables*: the results of
finished work, such as a document or a code change.

**2. Domain: what we know.** "Domain" simply means your subject area. This part is optional, and you decide
what goes in it:

| If your project is… | the domain could hold… | and answer questions like… |
|---|---|---|
| a software product | features, components, decisions | Why was it built this way? What breaks if we change it? |
| a marketing campaign | audiences, messages, claims, channels | Which published pieces use a claim we just withdrew? |
| a novel | characters, places, events, plot threads | Who already knows the secret by chapter 7? |

Domain descriptions for [software architecture and family history](#ready-made-ontologies) are included. For
anything else, you describe your own, and [an agent can draft it for you](#describe-your-own-domain).

If you don't need to track work at all, a memory can also hold a single ontology of your choice. A family
history, for example, can use `family_tree` alone.

**Bridges** connect the two parts, so a task can point to the things it affects. In the campaign example,
the task "rewrite the landing page" could be linked to the message it changes. Months later you can ask what
was done about that message, and why.

## How it works day to day

1. You talk to your agent as usual: "Plan the spring campaign and break it into tasks."
2. The agent has a **skill**: a set of instructions, generated from your ontology, that explains what the
   memory holds and how to read and write it.
3. Before working, it looks up the entries that matter and follows their links, instead of reading everything.
4. As it learns or finishes something, it saves that to the graph. Every entry is checked first.
5. The next session, or another agent, starts from there.

The graph is stored in a file on your computer. There is no server to run and no account to create. Your
agent does see the entries it looks up, so whatever AI service it uses processes them like the rest of your
conversation.

## Install

You need a Mac or Linux computer, a terminal, [git](https://git-scm.com/), and
[uv](https://docs.astral.sh/uv/) (a free tool that installs Python programs). You also need at least one
supported agent: Claude Code, Codex, Pi or Cursor.

1. Download florque-memory:

   ```sh
   git clone https://github.com/Florque/florque-memory.git
   ```

2. Start the installer:

   ```sh
   cd florque-memory && ./install.sh
   ```

3. Answer its questions, one at a time. Where it suggests an answer in [brackets], you can press Enter.

   | Question | What it means |
   |---|---|
   | Project folder | The folder you work in with your agent |
   | Project name | Used to name the memory and the skill |
   | What to keep | `1` work only, `2` work and a domain, or `3` one ontology of your choice, without `workgraph` |
   | Ontology | *Choice 3.* The only rulebook: `family_tree`, `architecture`, or your own file |
   | Work ontology | *Choice 2.* The rulebook for work. Keep `workgraph` unless you have your own |
   | Domain ontology | *Choice 2.* The rulebook for your subject: `architecture`, `family_tree`, or your own file |
   | Domain prefix | *Choice 2.* A short label that keeps domain names apart from work names. Keep `dom` |
   | Bridges | *Choice 2.* The file that connects work and domain, or `none` |
   | Agents | Which of `claude`, `codex`, `pi` and `cursor` you use |
   | Storage | `ladybug`: one file on your computer. `json`: a folder of text files you can commit and share |
   | Database | Where the graph is stored. The suggested place is fine |

   Questions marked with a choice appear only if you pick it.

4. Check the summary and confirm. Then start a **new** agent session in your project folder, so the agent
   picks up the skill.

To install without questions, for example from a script, give the answers as options and add `--yes`. See
[Install from a script](#install-from-a-script).

Good to know:

- **Decide what to keep before you start filling the memory.** A domain can be
  [added later](#change-the-ontology-later), but not replaced or removed, and work cannot be added to a
  single-ontology memory.
- **Back up your memory.** With `ladybug` storage it is one file, `.agents/memory/<name>.lbdb` in your project. The
  installer tells git to ignore it, so pushing your project does **not** save a copy. Copy the file while no agent is
  using it. To keep the memory in git instead, choose `json`; see [Share a memory with git](#share-a-memory-with-git).
- **Don't move or delete the downloaded `florque-memory` folder.** The installed tool runs from it.
- **Changed an ontology or a bridges file?** Apply it with `mem project update`; see
  [Change the ontology later](#change-the-ontology-later). Your stored entries are kept.

[What the installer creates](#what-the-installer-creates) lists every file.

## Use it

Ask in your own words. The agent works out which entries to read or write.

**Plan and track work** (with `workgraph`):

> Create a project for our spring campaign, with the goal of 500 newsletter sign-ups by the end of May.

> Plan an initiative for the launch and break it into tasks.

> Which tasks are still open? Group them by initiative.

> The landing page copy is finished. Mark the task as done and link the document.

> Save this customer feedback and connect it to the sign-up goal: "I couldn't tell what I was signing up for."

**Research a family history** (with `family_tree`):

> Record that Ivan Petrov was born in 1902 in Tula, son of Pyotr and Anna. Source: Tula metric book 1902, entry 114.

> What do we know about Ivan Petrov's parents, and what is still unproven?

If the agent answers from general knowledge instead, mention the memory: "Check the project memory first."

## Describe your own domain

An ontology is a text file in a format called **YAML**: indented lines of `name: value`. It follows an open
standard for describing data, [LinkML](https://linkml.io/). You don't have to write it by hand. Open the
`florque-memory` folder with your agent and describe your subject:

> Create a LinkML ontology for our marketing: audiences, messages, claims and channels. A message targets an
> audience and relies on claims. Every claim needs a source. Follow `docs/guides/writing-ontologies.md` and the
> examples in `ontologies/`. Give every class `use_when` and `not_for` notes. Save it as
> `marketing_linkml.yaml`. Also write a bridges file that links tasks to the messages they change.

Read the result as you would read a form before printing it. Are these the things you care about? Are the
links between them right? Then run `./install.sh` and give it the two files. If something in them isn't
supported, the installer says what; paste that message back to your agent to fix.

### What an ontology file looks like

Here is a small one for a software project. It describes three kinds of entry: what the system *provides*
(Feature), what it is *made of* (Component), and *why* it is built that way (Decision).

How to read it:

- `classes`, at the bottom, are the kinds of entry. `use_when` and `not_for` tell the agent which one to pick.
- `slots` are the fields and links. The ones marked `edge: true` are links; `range` says what they point to.
- `depends_on` must carry a `reason`. An agent can't record that one component needs another without saying why.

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

The full guide, including bridges, is [Writing ontologies](docs/guides/writing-ontologies.md).

## Ready-made ontologies

| Name | Use it as | What it describes | Based on |
|---|---|---|---|
| `workgraph` | work | Projects, goals, initiatives, epics, tasks and bugs, deliverables, documents, signals (observations), and actors (people, teams, agents) | OKRs (goals with measurable results) and agile planning (big work split into smaller pieces) |
| `architecture` | domain, or on its own | How a software system is built: systems, components, interactions, data, flows, quality objectives, decisions, findings (problems discovered), improvements | A minimal general-purpose model |
| `family_tree` | domain, or on its own | Trees, people, families, life events, places, and sources with their reliability. Claims stay `proposed` until a source confirms them | [GEDCOM 7](https://gedcom.io/specifications/FamilySearchGEDCOMv7.html), the standard format of genealogy software |

A ready-made bridges file, `workgraph-architecture`, connects the first two.

## See the graph

You can browse the graph in your web browser with Ladybug Explorer. This needs
[Docker](https://www.docker.com/) to be running. From the `florque-memory` folder:

```sh
MEMORY_DB_PATH=/path/to/project/.agents/memory/<name>.lbdb scripts/explore.sh
```

Then open <http://localhost:8000>. The first start takes a few minutes. You see a *snapshot*, a copy made at that
moment, so run the command again to see newer entries. More options are in
[Explorer details](#explorer-details).

## Words used here

| Term | Plain meaning | Party example |
|---|---|---|
| **Agent** | An AI assistant that can take actions, such as reading and writing files | The helper planning the party |
| **Graph** | Items joined by named connections | The right side of the picture |
| **Node** | One item in the graph | Peter |
| **Link**, edge, relationship | A named connection between two items | *allergic to* |
| **Ontology** | The rulebook: what to store, how, and which links to expect | "A dish contains ingredients" |
| **Class** | A kind of item | Person |
| **Slot** | A field or a link that a class can have | name, *allergic to* |
| **Domain** | Your subject area | Party planning |
| **Bridge** | A link from the work part to the domain part | The task "order food" changes the main meal |
| **Skill** | Generated instructions that teach an agent to use the memory | The note for the helper: "check allergies here" |
| **Manifest** | A short file saying which ontologies and database a project uses | The cover page of the party folder |

---

## For developers

From here on, the README assumes you are comfortable with a command line and YAML. The Python package and main
command are named `memory-engine`; `mem` is a short alias. The distribution is named `florque-memory`.

- [Documentation index](docs/README.md): every component, with its code and purpose.
- [Writing ontologies](docs/guides/writing-ontologies.md): domain ontologies, bridges files, and what the engine checks.
- [Project mode](docs/guides/project-mode.md): work and domain ontologies in one memory.
- [Database identity](docs/guides/database-identity.md): why a database refuses to open with the wrong ontology.

Nothing about a domain is hard-coded: the skill, the validation and the agent guide are all derived from the
ontology. Data is stored in [Ladybug](https://github.com/LadybugDB/ladybug), an embedded graph database, or
optionally in [Neo4j](#neo4j-backend).

### What the installer creates

```
<project>/.agents/
  .gitignore                excludes the three folders below (with JSON storage, memory/ is not excluded)
  venv/                     the memory-engine CLI, for this project only
  memory/project.yaml       the project manifest
  memory/<name>.lbdb        the database (unless you chose another path); <name>.graph/ with JSON storage
  skills/<name>-memory/     the generated skill
<project>/.claude/skills/<name>-memory   relative link to the skill, for Claude Code
<project>/.cursor/                       a rule and an MCP server entry, for Cursor
```

Codex, Pi and Cursor read `.agents/skills/` directly. Claude Code reads `.claude/skills/`, so it gets a link. The skill's
`scripts/mem` wrapper runs the project's own CLI against the project's database, whatever is installed globally.
From a clone, the CLI is an editable install of that clone. Details: [Scripts](docs/components/scripts.md).

### Install from a script

Each question has an option: `--dir`, `--name`, `--work`, `--domain`, `--domain-prefix`, `--bridges`, `--agents`,
`--storage` and `--db`. A given option skips its question. With `--yes` nothing is asked: the rest take their
defaults, and a missing or invalid value is an error with a non-zero exit code. In a project that already has a
memory the defaults are its current settings, so `--dir FOLDER --yes` only refreshes it.

```sh
./install.sh --dir ~/my-project --domain architecture --agents claude,codex --yes
```

**Not available yet:** the commands below need the `florque-memory` release on PyPI, which is not published. They
will install the same toolkit without a clone, pinned to one version:

```sh
uvx florque-memory install
curl -LsSf https://raw.githubusercontent.com/Florque/florque-memory/main/install.sh | sh
curl -LsSf https://raw.githubusercontent.com/Florque/florque-memory/main/install.sh | sh -s -- --dir ~/my-project --yes
```

Until then, a locally built wheel does the same:

```sh
uv build
export FLORQUE_MEMORY_SOURCE="$PWD/dist/florque_memory-0.1.0-py3-none-any.whl"
uvx --from "$FLORQUE_MEMORY_SOURCE" florque-memory install --dir ~/my-project --yes
```

### Change the ontology later

The skill holds copies of the ontologies, so editing a source file has no effect until you apply it:

```sh
cd ~/my-project
mem=.agents/skills/<name>-memory/scripts/mem
$mem project update --dry-run               # check the edited files against every stored entry; changes nothing
$mem project update                         # apply, and regenerate the skill, its links and the Cursor files
$mem project update --domain architecture   # add a domain to a project without one, with its bridges
$mem project update --work my-work.yaml     # switch to your own version of the same ontology
```

Entries are never changed or deleted. If some would not fit the new ontology (a class, value or slot they use is
gone, or a new slot is required), the update is refused with the list of them, and everything keeps working as
before. To require a new slot, add it as optional, fill it in, then make it required. To edit a bundled ontology,
copy the skill's `references/work.yaml` or `domain.yaml` into your project and pass it once with `--work` or
`--domain`. Details: [Project update](docs/components/project-update.md).

### Share a memory with git

Install with `--storage json` and commit `.agents/`: the graph, the manifest and a `.gitignore` for the rest. Keep
your own ontology files inside the project too. After cloning, each person runs `./install.sh --dir FOLDER --yes`,
which reuses the committed graph. After pulling a changed ontology, run `mem project update`.

To change the storage of an existing memory: `mem export --out memory.jsonl`, move the old database away, install
again with the other `--storage`, then `mem import memory.jsonl`. The installer refuses to switch while the old
database is still in place.

### Project manifest

A project has a work ontology and, optionally, a domain ontology and bridges, in one graph and one database. The
installer writes the manifest; you can also write one by hand:

```yaml
# payments.yaml
name: payments-platform
work: workgraph                   # optional, default workgraph; a bundled name or a file
domain: architecture              # optional; without it the project is work-only
bridges: workgraph-architecture   # optional, needs a domain; a bundled name or a file
domain_prefix: dom                # optional, default dom
db: ./memory/payments.lbdb        # optional, relative to this file (default: the data dir)
backend: ladybug                  # optional; json keeps the graph as files you can commit
```

```sh
mem --project payments.yaml describe           # one guide for the whole project
mem --project payments.yaml db-path            # database file and the identity it is stamped with
memory-engine skill build-project payments.yaml
```

- **Namespacing.** Domain names get the prefix, so they can't clash with work names: `Component` is stored as
  `dom_Component`. A bare name still works when it is unambiguous.
- **Bridges.** A separate YAML file names each link: `from` one work class, `to` one or more domain classes. Each
  becomes an optional edge. Neither ontology mentions the other, so both also work on their own.

Full details, examples and limits: [Project mode](docs/guides/project-mode.md).

### Add a bundled ontology

1. Put `<name>_linkml.yaml` in `ontologies/`.
2. Cite the standard it follows, if any, in `see_also` and in the description.
3. Give every class `use_when` / `not_for` annotations. They steer agents toward the right class.
4. Optionally set a schema-level `annotations: {skill_description: "..."}` to replace the generated skill description.
5. To link it to a work ontology, write a [bridges file](docs/guides/writing-ontologies.md#2-write-a-bridges-file).

`tests/integration/test_bundled_ontologies.py` picks the new ontology up automatically. It must
load, build a skill and accept its own generated examples on Ladybug.

### Where the data lives

- **Installed projects** keep their database in `<project>/.agents/memory/`, unless another file was chosen.
- **Direct CLI use** without a `db` setting stores one file per ontology or project, `<data dir>/<name>.lbdb`:

  | OS | Data dir |
  |---|---|
  | macOS | `~/Library/Application Support/memory-engine/` |
  | Linux | `$XDG_DATA_HOME/memory-engine/` (default `~/.local/share/memory-engine/`) |
  | Windows | `%LOCALAPPDATA%\memory-engine\` |

- **Identity.** Each file records which ontology or project it was created for. Opening it with a different
  domain, a different `domain_prefix`, or a different kind of memory is refused with `ontology_mismatch`, and
  nothing is written. Only `mem project update` can add a domain to a work-only project. See
  [Database identity](docs/guides/database-identity.md).
- **Server / container.** Set `MEMORY_DATA_DIR` to persistent storage, such as
  `/var/lib/memory-engine` on a mounted volume. Never use the container's ephemeral filesystem.
  To back up, copy the files while no process has them open.
- **Concurrency.** Only one process at a time can open a file read-write. A command that finds the
  file locked retries for up to 5 seconds, then fails with `"error": "database_busy"`. That is
  enough for several agents on one machine. For many writers or several machines, use
  [Neo4j](#neo4j-backend).

### Explorer details

```sh
scripts/explore.sh family_tree                    # by ontology name, from the data dir
scripts/explore.sh workgraph --port 8001 --live   # another port, live file
docker stop memory-explorer-family-tree
```

`MEMORY_DB_PATH` overrides which file is opened, as shown in [See the graph](#see-the-graph).

The published `ghcr.io/ladybugdb/explorer` image lags behind and cannot open files written by
newer Ladybug versions ("different version… storage version"). So `explore.sh` builds Explorer
from its MIT source, with `@ladybugdb/core` pinned to the exact `ladybug` version memory-engine
uses (`mem db-path` reports it). The image is cached as `memory-engine/ladybug-explorer:<version>`,
and after you upgrade `ladybug` the next run builds a new one.

The snapshot is copied to an `explorer/<name>/` folder next to the database while no process has it open,
because the container cannot see Ladybug's file lock. `--live` serves the real file read-only instead. Don't
write with `mem` while it runs.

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

### Configuration

| Variable | CLI option | Default |
|---|---|---|
| `MEMORY_BACKEND` | `--backend` | the manifest's `backend`, else `ladybug` (or `json`, `neo4j`) |
| `MEMORY_DATA_DIR` | | per-user data dir (see [above](#where-the-data-lives)); holds the databases and generated skills |
| `MEMORY_DB_PATH` | `--db PATH` | `<data dir>/<name>.lbdb` (`.graph` for JSON); `:memory:` for a throwaway graph |
| `MEMORY_ONTOLOGY` | `--ontology PATH\|NAME` | bundled `workgraph` (a skill's `scripts/mem` pins its own) |
| `MEMORY_PROJECT` | `--project PATH` | unset; a project manifest. Replaces `MEMORY_ONTOLOGY` |
| `MEMORY_ACTOR` | | unset; when set, written to `created_by` / `updated_by` |
| `MEMORY_REMOTE_URL` | `push --remote URL` | unset; the remote project for `mem push` |
| `MEMORY_REMOTE_TOKEN` | | unset; its access token, read from the environment only |
| `NEO4J_URI` | | `bolt://localhost:7687` |
| `NEO4J_USER` / `NEO4J_PASSWORD` | | `neo4j` / `memory-engine-dev` |
| `NEO4J_DATABASE` | | server default |

CLI options take precedence over environment variables. Set `MEMORY_DB_PATH` (or `--db`) for a
one-off separate graph, for example per client or per experiment. `--ontology` and `--project`
cannot be used together.

### Direct CLI

Agents use the CLI through each skill's `scripts/mem` wrapper. Call it yourself for debugging and scripting.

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
- Updates are partial: send the `id` and only what changes. `mem set <id> <property> <value>` changes one
  property without naming the class.
- Edge slots in the payload replace that slot's edges, and omitted edge slots are kept.
  `link` / `unlink` edit one edge.
- New nodes default to `status: proposed` when the ontology has that status. `null` clears an
  optional property.
- Rejected writes change nothing. On updates, only *new* violations block the write. Violations
  that already existed are reported by `mem validate`.
- Exit codes: `0` success, `1` the request was rejected, `2` the database or the engine failed
  (`database_busy`, `database_unavailable`, `ontology_mismatch`).

`mem tools` lists the tool names and their arguments, and `mem call <tool> '<json>'` invokes any of them.
`mem mcp` serves the same tools to MCP clients: see [MCP server](docs/components/mcp.md) for Cursor, Claude Code, Codex
and other clients.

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

### JSON backend

`backend: json` in the manifest (or `--backend json`) stores the graph as a folder with one JSON file per node, so it
can be committed, diffed and merged with your code. Changes to different nodes merge cleanly; run `mem validate`
after a merge. Format and limits: [Drivers](docs/components/drivers.md#json-json_driverpy).

### Export and import

```sh
mem export --out memory.jsonl                      # the whole graph; without --out it goes to stdout
mem --backend json --db ./memory.graph import memory.jsonl
```

A snapshot is checked completely before anything is written, and only imports into the same ontology or project.
A graph that already has nodes is refused unless you pass `--merge`. See [Snapshots](docs/components/transfer.md).

### Push to a remote project

`mem push --remote URL` copies the whole graph to a project on a server, after checking that its ontology accepts it.
`--dry-run` shows what would be sent. The local graph stays in use. No Florque server is available yet: the client
follows a proposed contract, see [Push](docs/components/remote.md).

### Neo4j backend

```sh
uv sync --extra neo4j            # from the published package: 'florque-memory[neo4j]'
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
install.sh                 installer, from a clone or piped from curl: CLI, database and skills into <project>/.agents
scripts/explore.sh         serve a database in Ladybug Explorer
docs/                      component documentation (start at docs/README.md)
src/memory_engine/
  config.py           settings, data dir, bundled ontology lookup, project manifests
  cli.py              `memory-engine` / `mem` / `florque-memory`
  installer.py        `florque-memory install`: questions, flags, and the install itself
  remote.py           `mem push`: checks and upload to a remote project (proposed contract)
  project_update.py   `mem project update`: checked ontology changes for an installed project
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
  core/transfer.py    whole-graph JSONL snapshots: export, validation, import
  core/compat.py      ontology rules as data: fingerprint, comparison, checks against another side's rules
  core/errors.py      error types and codes
  database/           GraphDriver protocol, open_driver factory,
                      LadybugDriver (embedded, default), JsonDriver (files), Neo4jDynamicDriver (server)
```

### Tests

```sh
uv run pytest                     # unit + Ladybug + driver contract; Neo4j tests skip when it is down
docker compose up -d && uv run pytest tests/integration   # adds the Neo4j runs
```

`tests/integration/test_driver_contract.py` runs the same `GraphDriver` contract against the
in-memory fake, Ladybug, JSON and Neo4j, so the backends stay interchangeable. Tests never touch your
real graph or skills, because `MEMORY_DATA_DIR` points at a temp dir for every test.
