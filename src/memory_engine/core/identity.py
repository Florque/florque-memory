"""Identity stamp: what ontology or project a database was created for.

Each database stores one stamp when it is opened. Opening it later with a different identity (another
domain, another domain prefix, or a project named like a standalone ontology) is refused before any
table is touched. Only identity is compared, never ontology content, so an ontology that grows still
migrates as before. One change is possible, and only through `project update`: adding a domain to a project
that has none (`adds_domain`).
"""

from __future__ import annotations

from typing import Any

from .errors import OntologyMismatchError
from .parser import Ontology

IDENTITY_SCHEMA = 1


def identity_of(ontology: Ontology) -> dict[str, Any]:
    modules = ontology.annotations.get("modules")
    if not modules:
        return {"schema": IDENTITY_SCHEMA, "kind": "ontology", "name": ontology.name}
    return {
        "schema": IDENTITY_SCHEMA,
        "kind": "project",
        "name": ontology.name,
        "work": modules["work"],
        "domain": modules["domain"],
        "domain_prefix": modules["domain_prefix"],
    }


def describe(identity: dict[str, Any]) -> str:
    if identity.get("kind") == "project":
        return (
            f"project `{identity.get('name')}` (work `{identity.get('work')}`, "
            f"domain `{identity.get('domain')}`, prefix `{identity.get('domain_prefix')}`)"
        )
    return f"ontology `{identity.get('name')}`"


def adds_domain(stored: dict[str, Any], current: dict[str, Any]) -> bool:
    """Whether `current` is the project `stored` with a domain where it had none. It is the only identity change
    that keeps every existing entry's meaning; opening a database never makes it, `project update` does."""
    return (
        stored.get("kind") == current.get("kind") == "project"
        and stored.get("domain") is None
        and current.get("domain") is not None
        and stored == {**current, "domain": None, "domain_prefix": None}
    )


def check_identity(stored: dict[str, Any], current: dict[str, Any]) -> None:
    if stored == current:
        return
    hint = "use a different project name or --db, or restore the ontology or manifest it was created with"
    if adds_domain(stored, current):
        hint = "to add a domain to this project, run `mem project update --domain ONTOLOGY`"
    elif adds_domain(current, stored):
        hint = "a domain was added to this project, perhaps on another computer: run `mem project update` to catch up"
    raise OntologyMismatchError(
        "This database was created for a different ontology or project. Nothing was written.",
        [
            f"database was created for {describe(stored)}",
            f"it was opened with {describe(current)}",
            hint,
        ],
    )
