# Writing ontologies and bridges

A memory is built from ontologies, one LinkML file each, and optionally a bridges file that links two of them.
This guide covers what to write, which subset of LinkML is supported, and how the pieces become one skill.

- **Work ontology**: plans and delivery. The bundled `workgraph` is the default.
- **Domain ontology**: everything you know about your domain. Yours.
- **Bridges file**: the links from work items to domain items. Optional.

A project is a manifest that names these three. The engine merges them into one graph and one skill. See
[project mode](project-mode.md) for the manifest and [docs/components/project.md](../components/project.md) for the merge.

## 1. Write a domain ontology

Start from a bundled ontology (`ontologies/architecture_linkml.yaml` is a good example) and keep its conventions.

```yaml
id: https://example.com/payments-domain
name: payments_domain
title: Payments domain
description: What the payments platform is made of and why it is built that way.
default_range: string
prefixes:
  linkml: https://w3id.org/linkml/
imports: [linkml:types]

slots:
  id: {identifier: true, required: true, description: "Stable id, e.g. checkout-api."}
  name: {required: true}
  summary: {description: "One to three sentences on what this is and why it matters."}
  part_of:
    range: Feature
    annotations: {edge: true}
    description: Containment. This feature is a part of that feature.
  requires:
    range: Feature
    multivalued: true
    annotations: {edge: true, edge_properties: "why: string (required)"}
    description: This feature needs that feature. Put the reason in `why`.

classes:
  Feature:
    description: A user-visible capability of the payments platform.
    annotations:
      use_when: A capability a customer or operator can rely on.
      not_for: Code modules (use Component).
    slots: [id, name, summary, part_of, requires]

  Component:
    description: A deployable unit or module that implements features.
    annotations:
      use_when: Something that runs or is built separately.
      not_for: User-visible behaviour (use Feature).
    slots: [id, name, summary]
```

Rules the engine enforces (load fails with a list of issues otherwise):

- **Every class** should have `use_when` and `not_for` annotations. They steer agents to the right class.
- **Relationships** are slots with `annotations: {edge: true}`. The range is a class (or `any_of`). A relationship
  can carry typed properties through the `edge_properties` annotation, such as the `why` above.
- **Exactly one identifier** per ontology (`identifier: true`). In a project, both ontologies must use the same one.
- **Containment**: a slot named `part_of` (or annotated `containment: true`) forms a tree. Cycles are rejected.
- **Discriminators**: a required enum attribute (for example `kind`) selects the subtype of a class.
- **Enums and values** can carry `requires` and `allowed_parent` annotations. See the bundled workgraph for examples.

### Supported LinkML subset

Schema: `id`, `name`, `title`, `description`, `prefixes`, `default_range`, `imports` (`linkml:types` only), `annotations`.
Classes: `is_a`, `abstract`, `slots`, `attributes`, `slot_usage`, `rules`, `annotations`.
Slots: `identifier`, `required`, `range`, `any_of`, `multivalued`, `annotations` (including `edge` and `edge_properties`).
Enums: `permissible_values` with annotations.
Types: `string`, `integer`, `float`, `double`, `decimal`, `boolean`, `date`, `datetime`, `uri`, `uriorcurie`, `curie`, `ncname`.

Anything else is rejected at load time, not silently ignored.

## 2. Write a bridges file

A bridge is one optional, multivalued edge from a **work class** to one or more **domain classes**. The file
names both sides, so it is the only file that knows about both ontologies. Neither ontology refers to the other.

```yaml
# payments-links.yaml
name: payments-links        # optional, default: the file name
bridges:
  - name: realizes          # the edge added to the work class
    from: Deliverable      # a work class, unprefixed
    to: [Component, Feature]  # domain classes, unprefixed
    description: This deliverable realizes that component or feature.

  - name: targets
    from: WorkItem
    to: Component
    description: This work changes that component.
```

| Key | Required | Meaning |
|---|---|---|
| `name` | yes | Edge name, `lower_snake_case`. It is stored as a relationship table (`realizes` → `REALIZES`). |
| `from` | yes | A concrete class in the work ontology. |
| `to` | yes | A domain class, or a list. Abstract classes are rejected. |
| `description` | no | Shown to agents in the skill. |

Rules:

- A bridge name must be unique per `from` class, and it cannot reuse a slot the class already has.
- Names are unprefixed here. The merge adds the domain prefix (`dom_`) itself.
- Bridges are optional. A project without a bridges file still works.
- The bridges file is checked when the project is merged. A misspelled class or a missing work class fails
  with the bridge's name in the message.

Bridges go from a work class to a domain class. To link two domain items, put a relationship in the domain
ontology (like `requires` above). To link two work items, use a relationship in the work ontology.

### Example: a delivered commit realizes a domain item

The work ontology has a `Deliverable` (the result of a task) and a `WorkItem.produces` edge to it. The bridge
says what the result touches in the domain:

```yaml
bridges:
  - name: realizes
    from: Deliverable
    to: [Component, Feature]
```

A task then reads: "`task-retry` produces `commit-abc123`, which realizes `checkout-api` and the Retry feature." The
deliverable is the entry point, and the domain items around it explain why it exists.

## 3. Bundled bridges

`ontologies/bridges/` holds bridge sets that ship with the engine. Use them by name:

| Name | Links |
|---|---|
| `workgraph-architecture` | `scope`, `targets`, `addresses`, `changes`, `implements` from `WorkItem`; `measures` from `Signal`; `realizes` from `Deliverable` |

Add a file to `ontologies/bridges/` to make a new set available by name.

## 4. Build the project

```yaml
# payments.yaml
name: payments-platform
work: workgraph                  # bundled name or a file
domain: ./payments_domain_linkml.yaml
bridges: ./payments-links.yaml   # optional: a bundled name or a file
db: ./memory/payments.lbdb       # optional
```

```sh
./install.sh   # answer "payments-platform" for the project name and the file paths above for the ontologies
```

The installer validates both ontologies and the bridges, merges them, and writes one skill. The skill folder
contains copies of everything it needs, so it still works when the original files move:

```
payments-platform-memory/
  SKILL.md                   the work and domain sections, and the list of bridges
  references/ontology.md     the merged ontology: every class, edge and bridge
  references/project.yaml    the manifest, rewritten to point at the copies
  references/work.yaml       the work ontology
  references/domain.yaml     the domain ontology (prefixed as dom_ in the graph)
  references/bridges.yaml    the bridges
  scripts/mem                a wrapper pinned to the project
```

Edit any of the YAML files and run the installer again. It regenerates the skill in place.

## 5. Check your work

```sh
mem --project payments.yaml describe          # the merged guide, for both layers and the bridges
mem --project payments.yaml db-path           # the database file and the identity it is stamped with
```

Run the tests after changing a bundled ontology or bridge set:

```sh
uv run pytest tests/integration/test_bundled_ontologies.py
```

Every bundled ontology must load, build a skill and accept its own generated examples in Ladybug.
