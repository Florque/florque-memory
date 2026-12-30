# Project update (`project_update.py`)

`mem project update` applies changed ontologies to a project set up by the [installer](scripts.md) and regenerates
what agents read: `SKILL.md`, the ontology copies in `references/`, `scripts/mem`, the skill link and the Cursor rule
and server entry. Only agents that were set up before get files.

## Which project

1. `--dir FOLDER`
2. the project of the skill that runs it. `scripts/mem` sets `MEMORY_PROJECT` to the copy inside the skill; the
   command finds the project around that copy and works from its real manifest, `.agents/memory/project.yaml`
3. the current folder, or the nearest one above it with an installed memory

It uses the database named in that manifest and ignores `MEMORY_DB_PATH` and `MEMORY_BACKEND`.

## Options

Without options it reads the ontology files named in the manifest again. `--work`, `--domain` and `--bridges` replace
one reference in the manifest (a file or a bundled name; `--bridges none` removes them). `--domain-prefix` is for a
domain being added. A file inside the generated skill is refused, because the next update replaces it.

## Checks

The graph is opened read-only first. The update is refused, with every reason listed and nothing changed, if

- the ontologies are invalid or do not merge;
- the [identity](../guides/database-identity.md) would change, other than by adding a first domain;
- a table cannot take the change (Ladybug: a different type for an existing slot);
- an entry that fits the ontology in use would not fit the new one. Issues an entry already had are reported as
  `existing_issues` and do not block.

There is no option to override a refusal. `--dry-run` stops after these checks.

## Applying

The graph is opened read-write and checked again, so an entry written in between counts. Under the same lock the
tables are extended, the identity stamp is updated if a domain was added, and the manifest and the skill are replaced.
If a step fails, the stamp, manifest and skill are put back. Added tables stay; the ontology in use ignores them.

A Ladybug file is only written by the version the project uses: another `mem` with a different Ladybug version stops
and points to the project's own `scripts/mem`.

## Related

- [Database identity](../guides/database-identity.md)
- [Snapshots](transfer.md): the validation used here.
