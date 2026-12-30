# Contributing

Bug reports, questions and small fixes are welcome. For a larger change, please open an issue first.

## Set up

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```sh
git clone https://github.com/Florque/florque-memory.git
cd florque-memory
uv sync
uv run pytest
```

Neo4j tests are skipped unless a server is running. The tests use temporary data, not your real memory.

To try a command safely, point it at a temporary database:

```sh
MEMORY_DB_PATH="$(mktemp -d)/try.lbdb" uv run mem describe
```

## Pull requests

- Keep each one to a single topic, and say what changes for users.
- Add a test for new behaviour or a fixed bug.
- Update the matching page in `docs/` when behaviour changes.
- For a new ontology, follow [Writing ontologies](docs/guides/writing-ontologies.md).
- Never attach a real memory database. It may hold private information.

Please do not report security problems in a public issue. [OWNER: add a private contact]

[OWNER: add the license that contributions fall under, once it is chosen]
