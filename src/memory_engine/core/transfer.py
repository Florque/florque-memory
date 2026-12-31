"""Portable snapshots: a whole graph as JSONL text, independent of the storage backend.

    {"format": "memory-engine-graph", "version": 1, "identifier": "id", "identity": {...}, "counts": {...}}
    {"type": "node", "id": ..., "class": ..., "props": {...}}          sorted by id
    {"type": "edge", "from": ..., "rel": ..., "to": ..., "props": {...}}   sorted by from, rel, to

Values are encoded as in core/jsonio.py. The same graph always gives the same bytes. Everything is included:
archived nodes, timestamps, actors and edge properties.

These are plain functions on text and drivers; files and the command line stay in cli.py:

    create_snapshot(db, ontology) -> Snapshot -> dump_snapshot -> text
    text -> parse_snapshot -> Snapshot -> import_snapshot(db, ontology, snapshot)
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ..database.base import META_ID, Column, Edge, GraphDriver, Node
from .casting import CastError, cast_slot, cast_value
from .engine import SYSTEM_PROPERTIES, OntologyEngine
from .errors import OntologyMismatchError, ValidationError
from .identity import check_identity, describe, identity_of
from .jsonio import decode_props, dumps, encode, loads
from .parser import TYPE_KINDS, Ontology
from .schema import EDGE_SYSTEM_COLUMNS, SYSTEM_COLUMNS, schema_for

FORMAT = "memory-engine-graph"
FORMAT_VERSION = 1

_FIELDS = {
    "node": {"type": str, "id": str, "class": str, "props": dict},
    "edge": {"type": str, "from": str, "rel": str, "to": str, "props": dict},
}


@dataclass(frozen=True)
class Snapshot:
    """A graph at one moment. Nodes and edges are sorted; node props include the identifier."""

    identity: dict[str, Any]  # core/identity.py: the ontology or project it was exported from
    identifier: str  # the ontology's identifier slot
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]

    @property
    def counts(self) -> dict[str, int]:
        return {"nodes": len(self.nodes), "edges": len(self.edges)}


def _snapshot(identity: Mapping[str, Any], identifier: str, nodes: Iterable[Node], edges: Iterable[Edge]) -> Snapshot:
    return Snapshot(
        dict(identity),
        identifier,
        tuple(sorted(nodes, key=lambda n: n.id)),
        tuple(sorted(edges, key=lambda e: (e.src, e.rel, e.dst))),
    )


# ---------------------------------------------------------------- export


def create_snapshot(db: GraphDriver, ontology: Ontology) -> Snapshot:
    """Everything stored in `db`. A Neo4j server can hold several ontologies, so there only nodes of this
    ontology's classes are taken; an embedded database holds one ontology and is taken whole."""
    labels = [c.name for c in ontology.concrete_classes()] if db.backend == "neo4j" else None
    nodes = db.find_nodes(labels=labels)
    ids = {n.id for n in nodes}
    return _snapshot(identity_of(ontology), ontology.identifier, nodes, (e for e in db.edges() if e.src in ids))


def _node_line(node: Node, identifier: str) -> str:
    props = {k: encode(v) for k, v in sorted(node.props.items()) if k != identifier}
    return dumps({"type": "node", "id": node.id, "class": node.cls, "props": props})


def _edge_line(edge: Edge) -> str:
    props = {k: encode(v) for k, v in sorted(edge.props.items())}
    return dumps({"type": "edge", "from": edge.src, "rel": edge.rel, "to": edge.dst, "props": props})


def dump_snapshot(snapshot: Snapshot) -> str:
    """JSONL text, one trailing newline. Encode it as UTF-8 and write it without newline translation."""
    header = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "identifier": snapshot.identifier,
        "identity": dict(sorted(snapshot.identity.items())),
        "counts": snapshot.counts,
    }
    lines = [dumps(header)]
    lines += [_node_line(n, snapshot.identifier) for n in snapshot.nodes]
    lines += [_edge_line(e) for e in snapshot.edges]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- parse


def _parse_header(line: str) -> tuple[dict[str, Any], str, dict[str, int]]:
    """(identity, identifier, counts). Without a valid header nothing else can be trusted, so this raises."""
    try:
        header = loads(line)
    except ValueError:
        header = None
    if not isinstance(header, dict) or header.get("format") != FORMAT:
        raise ValidationError(f"This is not a {FORMAT} snapshot: the first line must be its header")
    if header.get("version") != FORMAT_VERSION:
        raise ValidationError(
            f"The snapshot has format version {header.get('version')!r}; this memory-engine reads {FORMAT_VERSION}"
        )
    identity, identifier, counts = header.get("identity"), header.get("identifier"), header.get("counts")
    if (
        not isinstance(identity, dict)
        or not isinstance(identifier, str)
        or not isinstance(counts, dict)
        or any(type(counts.get(k)) is not int for k in ("nodes", "edges"))
    ):
        raise ValidationError("The snapshot header needs `identity`, `identifier` and `counts` of nodes and edges")
    return identity, identifier, counts


def _parse_line(line: str, identifier: str) -> Node | Edge:
    raw = loads(line)
    fields = _FIELDS.get(raw.get("type")) if isinstance(raw, dict) and isinstance(raw.get("type"), str) else None
    if fields is None:
        raise ValueError("`type` must be `node` or `edge`")
    if set(raw) != set(fields):
        raise ValueError(f"a {raw['type']} needs exactly {', '.join(f'`{f}`' for f in fields)}")
    for name, kind in fields.items():
        if not isinstance(raw[name], kind) or not (raw[name] or kind is dict):
            raise ValueError(f"`{name}` must be {'an object' if kind is dict else 'non-empty text'}")
    props = decode_props(raw["props"])
    if raw["type"] == "edge":
        return Edge(raw["from"], raw["rel"], raw["to"], props)
    if identifier in props:
        raise ValueError(f"`props` must not repeat `{identifier}`")
    return Node(raw["id"], raw["class"], {identifier: raw["id"], **props})


def parse_snapshot(text: str | bytes) -> Snapshot:
    """Read JSONL text. Raises ValidationError listing every malformed line, duplicate and count mismatch.
    Line order does not matter. Whether the content fits an ontology is checked by `snapshot_issues`."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationError(f"The snapshot is not UTF-8 text: {exc}") from None
    first, *lines = text.split("\n")  # not splitlines(): text values may contain U+2028 and similar
    identity, identifier, counts = _parse_header(first)

    issues: list[str] = []
    nodes: dict[str, Node] = {}
    edges: dict[tuple[str, str, str], Edge] = {}
    for number, line in enumerate(lines, start=2):
        if not line.strip():
            continue
        try:
            item = _parse_line(line, identifier)
            if isinstance(item, Node):
                if item.id in nodes:
                    raise ValueError(f"node `{item.id}` appears twice")
                nodes[item.id] = item
            else:
                key = (item.src, item.rel, item.dst)
                if key in edges:
                    raise ValueError(f"edge `{item.src}` -[{item.rel}]-> `{item.dst}` appears twice")
                edges[key] = item
        except ValueError as exc:
            issues.append(f"line {number}: {exc}")
    for kind, found in (("nodes", len(nodes)), ("edges", len(edges))):
        if found != counts[kind]:
            issues.append(f"the header promises {counts[kind]} {kind}, but {found} could be read")
    if issues:
        raise ValidationError("The snapshot is damaged or incomplete", issues)
    return _snapshot(identity, identifier, nodes.values(), edges.values())


# ---------------------------------------------------------------- validate


class _View:
    """The two reads `OntologyEngine.validate` makes, on a graph that is not in any database."""

    def __init__(self, nodes: Iterable[Node], edges: Iterable[Edge]):
        self._nodes, self._edges = list(nodes), list(edges)

    def find_nodes(self) -> list[Node]:
        return self._nodes

    def edges(self) -> list[Edge]:
        return self._edges


def _graph_issues(ontology: Ontology, nodes: Iterable[Node], edges: Iterable[Edge]) -> list[str]:
    found = OntologyEngine(ontology, _View(nodes, edges)).validate()["issues"]  # type: ignore[arg-type]
    return [f"`{i['id']}`" + (f" ({i['class']})" if "class" in i else "") + f": {i['issue']}" for i in found]


_PYTHON_TYPES = {"string": "str", "integer": "int", "float": "float", "boolean": "bool", "date": "date",
                 "datetime": "datetime"}


def _type_issue(value: Any, column: Column, cast: Any = None) -> str | None:
    """Why `value` cannot be stored unchanged in `column`. `cast(value)` is its canonical form, if known.
    Validation accepts anything that can be cast, but an import does not convert: it stores what it was given."""
    items = value if isinstance(value, list) else [value]
    if isinstance(value, list) != column.list or any(type(v).__name__ != _PYTHON_TYPES[column.type] for v in items):
        return f"must be {'a list of ' if column.list else ''}{column.type}, got {dumps(encode(value))}"
    if cast is not None:
        try:
            canonical = cast(value)
        except CastError:
            return None  # validation reports it
        if encode(canonical) != encode(value):
            return f"must be written as {dumps(encode(canonical))}, got {dumps(encode(value))}"
    return None


def _storage_issues(snapshot: Snapshot, ontology: Ontology) -> list[str]:
    """What graph validation does not look at: value types, engine-managed fields and edges from nowhere."""
    schema = schema_for(ontology)
    issues = []
    for node in snapshot.nodes:
        if node.id == META_ID or node.id != node.id.strip():
            issues.append(f"`{node.id}` is not a valid id")
        cls = ontology.classes.get(node.cls)
        columns = schema.node_tables.get(node.cls)
        if cls is None or columns is None:
            continue  # validation reports the unknown class
        for key, value in node.props.items():
            if key == snapshot.identifier or key not in columns or value is None:
                if value is None:
                    issues.append(f"`{node.id}` ({node.cls}): `{key}` is null; leave it out instead")
                continue
            slot = cls.slots.get(key)
            # a slot with several value types is stored as text, which has no single canonical form
            single = slot is not None and len({TYPE_KINDS.get(r, "string") for r in slot.ranges}) == 1
            cast = (lambda v, s=slot: cast_slot(s, v, ontology.enums)) if single and key not in SYSTEM_COLUMNS else None
            if reason := _type_issue(value, columns[key], cast):
                issues.append(f"`{node.id}` ({node.cls}): `{key}` {reason}")
    ids = {n.id: n for n in snapshot.nodes}
    for edge in snapshot.edges:
        name = f"`{edge.src}` -[{edge.rel}]-> `{edge.dst}`"
        source = ids.get(edge.src)
        if source is None:
            issues.append(f"{name}: the source node does not exist")
            continue
        cls = ontology.classes.get(source.cls)
        slot = cls.slots.get(ontology.slot_for_rel(edge.rel) or "") if cls else None
        table = schema.rel_tables.get(edge.rel)
        if slot is None or table is None:
            continue
        for key, value in edge.props.items():
            prop = slot.edge_properties.get(key)
            if key in SYSTEM_PROPERTIES and key not in EDGE_SYSTEM_COLUMNS:
                issues.append(f"{name}: edges have no `{key}`")
            elif value is None:
                issues.append(f"{name}: `{key}` is null; leave it out instead")
            elif key in EDGE_SYSTEM_COLUMNS or prop is not None:
                cast = (lambda v, p=prop: cast_value(v, p.range, ontology.enums)) if prop else None
                if reason := _type_issue(value, table.props[key], cast):
                    issues.append(f"{name}: `{key}` {reason}")
    return issues


def snapshot_issues(snapshot: Snapshot, ontology: Ontology) -> list[str]:
    """Every way the snapshot does not fit the ontology. Empty means it can be imported into an empty graph."""
    if snapshot.identifier != ontology.identifier:
        return [f"the snapshot identifies nodes by `{snapshot.identifier}`, the ontology by `{ontology.identifier}`"]
    return _graph_issues(ontology, snapshot.nodes, snapshot.edges) + _storage_issues(snapshot, ontology)


def validate_snapshot(snapshot: Snapshot, ontology: Ontology) -> None:
    """Raise OntologyMismatchError for another project's snapshot, or ValidationError with all issues."""
    current = identity_of(ontology)
    if snapshot.identity != current:
        raise OntologyMismatchError(
            "This snapshot belongs to a different ontology or project. Nothing was written.",
            [f"it was exported from {describe(snapshot.identity)}", f"it was imported with {describe(current)}"],
        )
    if issues := snapshot_issues(snapshot, ontology):
        raise ValidationError("The snapshot does not fit the ontology. Nothing was written.", issues)


# ---------------------------------------------------------------- import


def _content(snapshot: Snapshot) -> dict[str, list[str]]:
    """Node id -> its line and the lines of its outgoing edges: what decides whether a node changed."""
    lines = {n.id: [_node_line(n, snapshot.identifier)] for n in snapshot.nodes}
    for edge in snapshot.edges:
        lines[edge.src].append(_edge_line(edge))
    return lines


def import_snapshot(db: GraphDriver, ontology: Ontology, snapshot: Snapshot, merge: bool = False) -> dict[str, Any]:
    """Validate the whole snapshot, then store it in one step. Values are stored as given, timestamps included.

    A graph that already has nodes is refused unless `merge` is set. With `merge`, a snapshot node replaces the
    stored node with the same id, including its properties and all its outgoing edges, even if the stored one is
    newer. Stored nodes that the snapshot does not have are kept. The merged graph is validated before the write
    and refused if it has a violation that was not there before."""
    validate_snapshot(snapshot, ontology)
    stored = db.read_meta(ontology.name)
    if stored is not None:
        check_identity(stored, identity_of(ontology))
    current = create_snapshot(db, ontology)
    if current.nodes and not merge:
        raise ValidationError(
            f"The graph already has {len(current.nodes)} nodes. Nothing was written. Import into an empty graph, "
            "or merge (--merge): nodes with the same id are replaced, all others are kept"
        )
    ids = {n.id for n in snapshot.nodes}
    existing = db.get_nodes(ids)  # not `current`: a Neo4j server may hold the id for another ontology
    clashes = [
        f"`{n.id}` is a {existing[n.id].cls} in the graph and a {n.cls} in the snapshot"
        for n in snapshot.nodes
        if n.id in existing and existing[n.id].cls != n.cls
    ]
    if clashes:
        raise ValidationError("The snapshot clashes with the graph. Nothing was written.", clashes)
    if current.nodes:
        nodes = [n for n in current.nodes if n.id not in ids] + list(snapshot.nodes)
        edges = [e for e in current.edges if e.src not in ids] + list(snapshot.edges)
        merged = _snapshot(snapshot.identity, snapshot.identifier, nodes, edges)
        known = set(_graph_issues(ontology, current.nodes, current.edges))
        if issues := [i for i in _graph_issues(ontology, merged.nodes, merged.edges) if i not in known]:
            raise ValidationError("The merged graph would not fit the ontology. Nothing was written.", issues)

    before, after = _content(current), _content(snapshot)
    changed = {i for i in ids if before.get(i) != after[i]}
    db.load_graph([n for n in snapshot.nodes if n.id in changed], [e for e in snapshot.edges if e.src in changed])
    replaced = sorted(changed & set(before))
    return {
        "imported": snapshot.counts,
        "created": len(changed) - len(replaced),
        "replaced": replaced,
        "unchanged": len(ids) - len(changed),
    }
