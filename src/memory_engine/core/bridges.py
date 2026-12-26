"""Bridges: the links between a work ontology and a domain ontology, declared in their own YAML file.

    name: workgraph-architecture          # optional, default: the file name
    bridges:
      - name: targets                     # the edge added to the work class
        from: WorkItem                    # a work class, unprefixed
        to: [Component]                   # domain classes, unprefixed; the merge adds the prefix
        description: This work changes that component.   # optional

A bridge is an optional, multivalued edge from one work class to one or more domain classes. The
file is the only place that names classes from both ontologies: neither ontology refers to the
other, so the work ontology works on its own. Class names are checked against the ontologies when
the project is merged (core/project.py), not here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import OntologyError

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_TOP_KEYS = {"name", "bridges"}
_BRIDGE_KEYS = {"name", "from", "to", "description"}


@dataclass(frozen=True)
class Bridge:
    name: str
    source: str  # work class
    targets: tuple[str, ...]  # domain classes, as written in the domain ontology
    description: str = ""


@dataclass(frozen=True)
class BridgeSet:
    name: str
    bridges: tuple[Bridge, ...] = field(default_factory=tuple)
    source: Path | None = None


def parse_bridges(data: Any, *, name: str, where: str) -> BridgeSet:
    """Validate the shape of a bridges document. `where` names the file in error messages."""
    if not isinstance(data, dict):
        raise OntologyError(f"Bridges file `{where}` must be a mapping")
    unknown = sorted(set(data) - _TOP_KEYS)
    if unknown:
        raise OntologyError(f"Bridges file `{where}` has unknown keys: {', '.join(unknown)}")
    raw_name = data.get("name", name)
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise OntologyError(f"`name` in bridges file `{where}` must be a non-empty string")
    items = data.get("bridges")
    if not isinstance(items, list):
        raise OntologyError(f"Bridges file `{where}` needs a `bridges` list")

    bridges: list[Bridge] = []
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(items, start=1):
        at = f"bridge {index} in `{where}`"
        if not isinstance(item, dict):
            raise OntologyError(f"{at} must be a mapping")
        unknown = sorted(set(item) - _BRIDGE_KEYS)
        if unknown:
            raise OntologyError(f"{at} has unknown keys: {', '.join(unknown)}")
        edge = item.get("name")
        if not isinstance(edge, str) or not _NAME.match(edge):
            raise OntologyError(f"{at} needs a `name` in lower_snake_case (it becomes the edge name)")
        source = item.get("from")
        if not isinstance(source, str) or not source.strip():
            raise OntologyError(f"{at} needs `from`: the work class that gets the edge")
        to = item.get("to")
        if isinstance(to, str):
            to = [to]
        if not isinstance(to, list) or not to or not all(isinstance(t, str) and t.strip() for t in to):
            raise OntologyError(f"{at} needs `to`: one or more domain classes")
        if len(set(to)) != len(to):
            raise OntologyError(f"{at} lists a domain class twice")
        description = item.get("description", "")
        if not isinstance(description, str):
            raise OntologyError(f"`description` of {at} must be a string")
        key = (source.strip(), edge)
        if key in seen:
            raise OntologyError(f"{at} repeats the edge `{edge}` on `{source.strip()}`")
        seen.add(key)
        bridges.append(
            Bridge(name=edge, source=source.strip(), targets=tuple(t.strip() for t in to), description=description)
        )
    return BridgeSet(name=raw_name.strip(), bridges=tuple(bridges))


def load_bridges(path: str | Path) -> BridgeSet:
    """Read a bridges file. Its name defaults to the file name without the extension."""
    source = Path(path)
    if not source.is_file():
        raise OntologyError(f"Bridges file `{path}` does not exist")
    try:
        data = yaml.safe_load(source.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise OntologyError(f"Bridges file `{source}` is not valid YAML: {exc}") from exc
    parsed = parse_bridges(data, name=source.stem, where=str(source))
    return BridgeSet(name=parsed.name, bridges=parsed.bridges, source=source.resolve())
