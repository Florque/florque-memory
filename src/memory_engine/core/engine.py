"""OntologyEngine: validates agent requests against the ontology and applies them to the graph."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..database.base import META_ID, Edge, EdgeTargets, GraphDriver, Node
from .casting import (
    CastError,
    cast_count,
    cast_filter,
    cast_flag,
    cast_id,
    cast_object,
    cast_slot,
    cast_value,
    is_text_slot,
    show,
)
from .errors import MemoryEngineError, NotFoundError, ValidationError, did_you_mean
from .parser import ClassDef, Ontology, ParentRef, Slot

SYSTEM_PROPERTIES = frozenset({"created_at", "updated_at", "created_by", "updated_by"})
STATUS_SLOT = "status"
DEFAULT_STATUS = "proposed"
ARCHIVED_STATUS = "archived"
MAX_DEPTH = 3
MAX_ROWS = 1000
DEFAULT_ROWS = 200
MAX_CHAIN = 100
SUGGEST_FROM = 2000  # most recent nodes searched for a similar id when one is not found

# string literals and comments, then `$name`: a `$x` inside the former is not a parameter
_CYPHER_PARAMS = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`[^`]*`|//[^\n]*|/\*.*?\*/|\$(\w+)""", re.DOTALL
)

EdgeMap = dict[str, EdgeTargets]  # slot name -> [(target id, edge props)]


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


@dataclass(frozen=True)
class Link:
    """An outgoing edge as validation sees it. `target` is None when the target node is missing."""

    dst: str
    target: Node | None
    props: Mapping[str, Any]


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == []


def _user_props(props: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in props.items() if k not in SYSTEM_PROPERTIES}


def _argument(name: str, cast: Callable[..., Any], value: Any, *args: Any) -> Any:
    """Cast one request argument; a bad one is reported under the name the caller used."""
    try:
        return cast(value, *args)
    except CastError as exc:
        raise ValidationError(f"Invalid `{name}`: {exc}") from None


def _settable(cls: ClassDef) -> list[str]:
    return [name for name in cls.slots if name not in SYSTEM_PROPERTIES]


def _missing_target(slot: str, dst: str) -> str:
    return f"`{slot}` target `{dst}` does not exist"


def _label(ontology: Ontology, node: Node) -> str:
    cls = ontology.classes.get(node.cls)
    if cls and cls.discriminator and node.props.get(cls.discriminator):
        return f"{node.cls}:{node.props[cls.discriminator]}"
    return node.cls


def _check_link(ontology: Ontology, slot: Slot, link: Link, allowed: list[ParentRef]) -> list[str]:
    if link.target is None:
        return [_missing_target(slot.name, link.dst)]
    issues = []
    if not any(ontology.matches(link.target.cls, link.target.props, ref) for ref in allowed):
        issues.append(
            f"`{slot.name}` cannot point to `{link.dst}` ({_label(ontology, link.target)}); "
            f"allowed: {', '.join(map(str, allowed))}"
        )
    for key, prop in slot.edge_properties.items():
        value = link.props.get(key)
        if _empty(value):
            if prop.required:
                issues.append(f"`{slot.name}` -> `{link.dst}` needs edge property `{key}`")
            continue
        try:
            cast_value(value, prop.range, ontology.enums)
        except CastError as exc:
            issues.append(f"`{slot.name}` -> `{link.dst}` `{key}`: {exc}")
    for key in _user_props(link.props):
        if key not in slot.edge_properties:
            issues.append(f"`{slot.name}` has no edge property `{key}`")
    return issues


def check_node(
    ontology: Ontology, cls: ClassDef, props: Mapping[str, Any], links: Mapping[str, list[Link]]
) -> list[str]:
    """Every way a node with these properties and outgoing edges violates the ontology."""
    issues: list[str] = []
    value = props.get(cls.discriminator) if cls.discriminator else None

    for key in props:
        if key not in cls.slots and key not in SYSTEM_PROPERTIES:
            issues.append(f"`{key}` is not a property of {cls.name}")
    for slot in cls.properties:
        if slot.identifier or slot.name in SYSTEM_PROPERTIES:
            continue
        current = props.get(slot.name)
        if _empty(current):
            if slot.required:
                issues.append(f"`{slot.name}` is required")
            continue
        try:
            cast_slot(slot, current, ontology.enums)
        except CastError as exc:
            issues.append(f"`{slot.name}`: {exc}")

    # edge slot -> why it is required
    required = {name: f"required for {cls.discriminator}={value}" for name in ontology.required_edges(cls.name, value)}
    for name in required:
        if cls.slots[name].required:
            required[name] = ""
    for rule in cls.rules:
        if not all(props.get(k) is not None and str(props.get(k)) == v for k, v in rule.when.items()):
            continue
        reason = f"required when {rule.condition()}: {rule.description}" if rule.when else rule.description
        for name in rule.require:
            if cls.slots[name].is_edge:
                required.setdefault(name, reason)
            elif _empty(props.get(name)):
                issues.append(f"`{name}` is {reason}")

    for slot in cls.edges:
        found = links.get(slot.name, [])
        if not found and slot.name in required:
            reason = required[slot.name]
            issues.append(f"`{slot.name}` is required" + (f" ({reason})" if reason else ""))
        if len(found) > 1 and not slot.multivalued:
            issues.append(f"`{slot.name}` takes one target, got {len(found)}")
        allowed = ontology.allowed_targets(cls.name, slot.name, value)
        for link in found:
            issues += _check_link(ontology, slot, link, allowed)
    return issues


class OntologyEngine:
    def __init__(self, ontology: Ontology, db: GraphDriver, actor: str | None = None):
        self.ontology = ontology
        self.db = db
        self.actor = actor

    # ---------------------------------------------------------------- helpers

    @property
    def _containment_rel(self) -> str | None:
        return self.ontology.containment.upper() if self.ontology.containment else None

    def _find(self, node_id: str) -> Node | None:
        if node_id == META_ID:  # the identity stamp is not a node
            return None
        return self.db.get_nodes([node_id]).get(node_id)

    def _require(self, node_id: str) -> Node:
        node = self._find(node_id)
        if node is None:
            raise NotFoundError(f"No node with {self.ontology.identifier} `{node_id}`{self._similar_id(node_id)}")
        return node

    def _similar_id(self, node_id: str) -> str:
        """` (did you mean `x`?)` for an id that does not exist. Only used while reporting an error."""
        try:
            return did_you_mean(node_id, [n.id for n in self.db.find_nodes(limit=SUGGEST_FROM)])
        except MemoryEngineError:
            return ""  # the original error matters more than the suggestion

    def _class_of(self, node: Node) -> ClassDef:
        cls = self.ontology.classes.get(node.cls)
        if cls is None:
            raise ValidationError(f"`{node.id}` has label {node.cls}, which is not in the ontology")
        return cls

    def _edge_slot(self, cls: ClassDef, name: Any) -> Slot:
        edges = [s.name for s in cls.edges]
        allowed = f"its edges: {', '.join(edges)}" if edges else "it has no edges"
        if not isinstance(name, str):
            raise ValidationError(f"Invalid `relation_type`: expected an edge name, got {show(name)}; {allowed}")
        slot = cls.slots.get(name.strip().lower())
        if slot is None:
            raise ValidationError(f"{cls.name} has no edge `{name}`{did_you_mean(name, edges)}; {allowed}")
        if not slot.is_edge:
            raise ValidationError(
                f"`{slot.name}` is a property of {cls.name}, not an edge; change it with update_field "
                f"(`mem set <id> {slot.name} <value>`). {cls.name} edges: {', '.join(edges) or 'none'}"
            )
        return slot

    def _new_id(self, cls: ClassDef) -> str:
        return f"{cls.name.lower()}-{uuid.uuid4().hex[:8]}"

    def _out_edges(self, node_id: str) -> EdgeMap:
        result: EdgeMap = {}
        for edge in self.db.edges(from_ids=[node_id]):
            slot = self.ontology.slot_for_rel(edge.rel)
            if slot:
                result.setdefault(slot, []).append((edge.dst, _user_props(edge.props)))
        return result

    def _links(self, edges: EdgeMap) -> dict[str, list[Link]]:
        nodes = self.db.get_nodes({dst for targets in edges.values() for dst, _ in targets})
        return {
            slot: [Link(dst, nodes.get(dst), props) for dst, props in targets]
            for slot, targets in edges.items()
        }

    def _ancestors(self, node_id: str) -> list[Node]:
        """Containment chain above `node_id`, nearest parent first."""
        rel = self._containment_rel
        if rel is None:
            return []
        chain: list[Node] = []
        seen = {node_id}
        current = node_id
        for _ in range(MAX_CHAIN):
            parents = self.db.edges(from_ids=[current], rel=rel)
            if not parents or parents[0].dst in seen:
                break
            parent = self._find(parents[0].dst)
            if parent is None:
                break
            chain.append(parent)
            seen.add(parent.id)
            current = parent.id
        return chain

    def _cycle_issues(self, node_id: str, parents: list[str]) -> list[str]:
        return [
            f"`{self.ontology.containment}` -> `{dst}` would create a containment cycle"
            for dst in parents
            if dst == node_id or any(a.id == node_id for a in self._ancestors(dst))
        ]

    def _guard(
        self,
        cls: ClassDef,
        node_id: str,
        before: tuple[Mapping[str, Any], EdgeMap] | None,
        after: tuple[Mapping[str, Any], EdgeMap],
        new_parents: list[str],
        refusal: str | None = None,
    ) -> None:
        """Reject the change if it introduces ontology violations. Pre-existing
        violations unrelated to the change do not block it (`validate` reports them).
        `refusal` is the error message; the default speaks of saving the node."""
        links = self._links(after[1])
        issues = check_node(self.ontology, cls, after[0], links)
        if before is not None:
            existing = set(check_node(self.ontology, cls, before[0], self._links(before[1])))
            issues = [i for i in issues if i not in existing]
        issues += self._cycle_issues(node_id, new_parents)
        if issues:
            missing = {_missing_target(slot, t.dst): t.dst for slot, ts in links.items() for t in ts if t.target is None}
            issues = [i + self._similar_id(missing[i]) if i in missing else i for i in issues]
            raise ValidationError(refusal or f"{cls.name} `{node_id}` was not saved: it violates the ontology", issues)

    def _parse_targets(self, slot: Slot, value: Any) -> EdgeTargets:
        """Accept `"id"`, `["id", ...]`, `{"id": ..., <edge props>}` or a list of those."""
        if value is None:
            return []
        id_key = self.ontology.identifier
        targets: dict[str, dict[str, Any]] = {}
        for item in value if isinstance(value, (list, tuple)) else [value]:
            if isinstance(item, Mapping):
                item = dict(item)
                if item.get(id_key) is None:
                    raise CastError(f"target objects need `{id_key}`, the id string of the target node; got {show(item)}")
                dst = cast_id(item.pop(id_key))
                props = {}
                for key, raw in item.items():
                    prop = slot.edge_properties.get(key)
                    if prop is None:
                        allowed = ", ".join(slot.edge_properties) or "none"
                        raise CastError(f"`{slot.name}` has no edge property `{key}` (allowed: {allowed})")
                    props[key] = cast_value(raw, prop.range, self.ontology.enums)
                targets[dst] = props
            else:
                targets[cast_id(item)] = {}
        return list(targets.items())

    def _parse_payload(self, cls: ClassDef, data: Mapping[str, Any]) -> tuple[dict[str, Any], EdgeMap]:
        issues: list[str] = []
        patch: dict[str, Any] = {}
        edges: EdgeMap = {}
        for key, value in data.items():
            if key in SYSTEM_PROPERTIES:
                issues.append(f"`{key}` is managed by the engine and cannot be set")
                continue
            slot = cls.slots.get(key)
            if slot is None:
                allowed = _settable(cls)
                issues.append(
                    f"`{key}` is not a slot of {cls.name}{did_you_mean(key, allowed)}; allowed: {', '.join(allowed)}"
                )
                continue
            try:
                if slot.is_edge:
                    edges[key] = self._parse_targets(slot, value)
                else:
                    patch[key] = None if value is None else cast_slot(slot, value, self.ontology.enums)
            except CastError as exc:
                issues.append(f"`{key}`: {exc}")
        if issues:
            raise ValidationError(f"Invalid {cls.name} payload", issues)
        return patch, edges

    def _exclude(self, include_archived: bool) -> dict[str, Any]:
        return {} if include_archived else {STATUS_SLOT: ARCHIVED_STATUS}

    def _visible(self, node: Node | None, include_archived: bool) -> bool:
        return node is not None and (include_archived or node.props.get(STATUS_SLOT) != ARCHIVED_STATUS)

    def _dict(self, node: Node) -> dict[str, Any]:
        """Node as a dict in ontology slot order, engine-managed fields last."""
        cls = self.ontology.classes.get(node.cls)
        order = {name: i for i, name in enumerate(cls.slots if cls else ())}
        keys = sorted(node.props, key=lambda k: (k in SYSTEM_PROPERTIES, order.get(k, len(order)), k))
        return {"class": node.cls, **{k: node.props[k] for k in keys}}

    def _brief(self, node: Node) -> dict[str, Any]:
        brief = {"id": node.id, "class": _label(self.ontology, node)}
        if "title" in node.props:
            brief["title"] = node.props["title"]
        return brief

    def _edge_dict(self, edge: Edge) -> dict[str, Any]:
        slot = self.ontology.slot_for_rel(edge.rel) or edge.rel
        return {"from": edge.src, "slot": slot, "to": edge.dst, **_user_props(edge.props)}

    # ---------------------------------------------------------------- writes

    def init(self) -> dict[str, Any]:
        from .schema import schema_for  # schema.py imports this module

        schema = schema_for(self.ontology)
        self.db.ensure_schema(schema)
        labels = schema.labels
        return {"ontology": self.ontology.name, "labels": labels, "identifier": self.ontology.identifier}

    def remember(self, class_name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Create or update a node, including the edges named in the payload.

        An update needs only `id` and the slots that change; everything else keeps its value.
        Edge slots present in the payload replace that slot's outgoing edges;
        edge slots left out are kept as they are.
        """
        cls = self.ontology.get_class(class_name)
        data = _argument("properties", cast_object, payload)
        id_key = self.ontology.identifier
        given = data.pop(id_key, None)
        named = given is not None and given != ""
        node_id = _argument(id_key, cast_id, given) if named else self._new_id(cls)
        if node_id == META_ID:
            raise ValidationError(f"`{META_ID}` is reserved for the database identity stamp")
        existing = self._find(node_id)
        if existing is not None and existing.cls != cls.name:
            raise ValidationError(
                f"`{node_id}` is a {existing.cls}, not a {cls.name}. To update it, use the class {existing.cls}; "
                f"to create a new {cls.name}, use another id"
            )

        patch, edges = self._parse_payload(cls, data)
        if existing is None and patch.get(STATUS_SLOT) is None and STATUS_SLOT in cls.slots:
            try:
                patch[STATUS_SLOT] = cast_slot(cls.slots[STATUS_SLOT], DEFAULT_STATUS, self.ontology.enums)
            except CastError:
                pass  # this ontology's status has no `proposed`

        before_props = dict(existing.props) if existing else {}
        after_props = {k: v for k, v in {**before_props, **patch}.items() if v is not None}
        after_props[id_key] = node_id
        before_edges = self._out_edges(node_id) if existing else {}
        after_edges = {**before_edges, **edges}
        new_parents = [dst for dst, _ in edges.get(self.ontology.containment or "", [])]
        try:
            self._guard(
                cls,
                node_id,
                (before_props, before_edges) if existing else None,
                (after_props, after_edges),
                new_parents,
            )
        except ValidationError as exc:
            if existing is None and named and any("is required" in i for i in exc.issues):
                # often a mistyped id in what was meant as a partial update
                raise ValidationError(
                    f"{cls.name} `{node_id}` was not saved: no node has this id yet{self._similar_id(node_id)}, "
                    f"and a new {cls.name} needs all its required slots",
                    exc.issues,
                ) from None
            raise

        create_props: dict[str, Any] = {}
        if self.actor:
            patch["updated_by"] = self.actor
            if existing is None:
                create_props["created_by"] = self.actor
        self.db.write_node(
            node_id,
            cls.name,
            patch,
            create_props,
            {cls.slots[slot].rel_type: targets for slot, targets in edges.items()},
        )
        return {"created": existing is None, "node": self._dict(self._require(node_id))}

    def update_field(self, node_id: str, field: str, value: Any) -> dict[str, Any]:
        """Change one property of an existing node; None clears an optional one. The class comes from the
        stored node. Edge slots are refused: replacing a whole list of targets by accident loses links."""
        node_id = _argument(self.ontology.identifier, cast_id, node_id)
        node = self._require(node_id)
        cls = self._class_of(node)
        names = [s.name for s in cls.properties if s.name not in SYSTEM_PROPERTIES and not s.identifier]
        allowed = f"properties you can set: {', '.join(names)}"
        if not isinstance(field, str):
            raise ValidationError(f"Invalid `field`: expected a property name, got {show(field)}; {allowed}")
        name = field.strip()
        if name not in cls.slots:
            name = name.lower()
        slot = cls.slots.get(name)
        if name in SYSTEM_PROPERTIES or (slot is not None and slot.identifier):
            raise ValidationError(f"`{name}` cannot be changed; {allowed}")
        if slot is None:
            raise ValidationError(f"`{field}` is not a property of {cls.name}{did_you_mean(field, names)}; {allowed}")
        if slot.is_edge:
            effect = "adds a target" if slot.multivalued else "replaces the current target"
            raise ValidationError(
                f"`{name}` is an edge of {cls.name}, not a property. Use link_entities "
                f"(`mem link {node_id} {name} <target id>`), which {effect}, or unlink_entities (`mem unlink`) to remove one"
            )
        saved = self.remember(cls.name, {self.ontology.identifier: node_id, name: value})["node"]
        updated = {"id": node_id, "field": name, "previous": node.props.get(name), "value": saved.get(name)}
        return {"updated": updated, "node": saved}

    def link(self, src: str, slot_name: str, dst: str, props: Mapping[str, Any] | None = None) -> dict[str, Any]:
        src = _argument("from_id", cast_id, src)
        dst = _argument("to_id", cast_id, dst)
        props = {} if props is None else _argument("properties", cast_object, props)
        node = self._require(src)
        cls = self._class_of(node)
        slot = self._edge_slot(cls, slot_name)
        id_key = self.ontology.identifier
        if id_key in props:  # it would silently replace `to_id`
            raise ValidationError(f"Invalid `properties`: `{id_key}` is not an edge property; the target goes in `to_id`")
        try:
            [(dst, edge_props)] = self._parse_targets(slot, {id_key: dst, **props})
        except CastError as exc:
            raise ValidationError(f"Invalid `{slot.name}` link", [str(exc)]) from None

        before = self._out_edges(src)
        current = before.get(slot.name, [])
        kept = [t for t in current if t[0] != dst] if slot.multivalued else []
        after = {**before, slot.name: kept + [(dst, edge_props)]}
        new_parents = [dst] if slot.name == self.ontology.containment else []
        refusal = f"The `{slot.name}` edge from `{src}` to `{dst}` was not added: it violates the ontology"
        self._guard(cls, src, (node.props, before), (node.props, after), new_parents, refusal)

        self.db.add_edge(src, slot.rel_type, dst, edge_props, single=not slot.multivalued)
        replaced = [t[0] for t in current if t[0] != dst] if not slot.multivalued else []
        return {"edge": {"from": src, "slot": slot.name, "to": dst, **edge_props}, "replaced": replaced}

    def _no_edge(self, src: str, slot: Slot, dst: str, current: EdgeTargets) -> str:
        """Why there is nothing to unlink: reversed ids, or what the slot really points to."""
        message = f"No `{slot.name}` edge from `{src}` to `{dst}`"
        if self.db.edges(from_ids=[dst], to_ids=[src], rel=slot.rel_type):
            return f"{message}; it goes the other way, from `{dst}` to `{src}`: swap the ids"
        if not current:
            return f"{message}; `{src}` has no `{slot.name}` edges"
        targets = [t[0] for t in current]
        more = f" and {len(targets) - 10} more" if len(targets) > 10 else ""
        return f"{message}; `{src}` points to: {', '.join(targets[:10])}{more}"

    def unlink(self, src: str, slot_name: str, dst: str) -> dict[str, Any]:
        src = _argument("from_id", cast_id, src)
        dst = _argument("to_id", cast_id, dst)
        node = self._require(src)
        cls = self._class_of(node)
        slot = self._edge_slot(cls, slot_name)
        before = self._out_edges(src)
        current = before.get(slot.name, [])
        if not any(t[0] == dst for t in current):
            raise NotFoundError(self._no_edge(src, slot, dst, current))
        after = {**before, slot.name: [t for t in current if t[0] != dst]}
        refusal = f"The `{slot.name}` edge from `{src}` to `{dst}` was not removed: {cls.name} `{src}` needs it"
        if not slot.multivalued:
            refusal += f". To move it, link `{src}` to the new target instead; that replaces this edge"
        self._guard(cls, src, (node.props, before), (node.props, after), [], refusal)
        self.db.remove_edge(src, slot.rel_type, dst)
        return {"removed": {"from": src, "slot": slot.name, "to": dst}}

    # ---------------------------------------------------------------- reads

    def recall(
        self,
        class_name: str,
        filters: Mapping[str, Any] | None = None,
        limit: int | None = 25,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        """Nodes of a class (abstract classes include their subclasses).

        Filter keys are property slots (exact match), edge slots (has an edge to that id),
        the identifier, or created_by/updated_by.
        """
        cls = self.ontology.get_class(class_name, concrete=False)
        limit = None if limit is None else _argument("limit", cast_count, limit, 1)
        include_archived = _argument("include_archived", cast_flag, include_archived)
        id_key = self.ontology.identifier
        props: dict[str, Any] = {}
        edges: dict[str, str] = {}
        issues = []
        allowed = [*_settable(cls), "created_by", "updated_by"]
        for key, value in ({} if filters is None else _argument("filters", cast_object, filters)).items():
            slot = cls.slots.get(key)
            if key not in allowed:
                issues.append(f"cannot filter {cls.name} by `{key}`{did_you_mean(key, allowed)}; slots: {', '.join(allowed)}")
                continue
            if value is None:
                issues.append(f"`{key}`: null matches nothing; to find nodes without a value use query_graph and IS NULL")
                continue
            try:
                if key in (id_key, "created_by", "updated_by"):
                    props[key] = cast_id(value)
                elif slot.is_edge:
                    edges[slot.rel_type] = cast_id(value)
                else:
                    props[key] = cast_filter(slot, value, self.ontology.enums)
            except CastError as exc:
                issues.append(f"`{key}`: {exc}")
        if issues:
            raise ValidationError("Invalid filter", issues)
        nodes = self.db.find_nodes(
            labels=self.ontology.concrete_subclasses(cls.name),
            filters=props,
            edge_filters=edges,
            exclude=self._exclude(include_archived),
            limit=limit,
        )
        return [self._dict(n) for n in nodes]

    def search(
        self, text: str, class_name: str | None = None, limit: int | None = 25, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        """Case-insensitive substring search over the identifier and free-text properties."""
        text = "" if text is None else _argument("text", cast_value, text, "string", {})
        limit = None if limit is None else _argument("limit", cast_count, limit, 1)
        include_archived = _argument("include_archived", cast_flag, include_archived)
        if not text.strip():
            raise ValidationError("Search text is empty")
        if class_name:
            labels = self.ontology.concrete_subclasses(self.ontology.get_class(class_name, concrete=False).name)
        else:
            labels = [c.name for c in self.ontology.concrete_classes()]
        keys = {self.ontology.identifier}
        for label in labels:
            keys.update(s.name for s in self.ontology.classes[label].properties if is_text_slot(s))
        nodes = self.db.find_nodes(
            labels=labels,
            text=text.strip(),
            text_keys=sorted(keys),
            exclude=self._exclude(include_archived),
            limit=limit,
        )
        return [self._dict(n) for n in nodes]

    def get(self, node_id: str, depth: int = 1) -> dict[str, Any]:
        """A node plus everything within `depth` hops (0-3), in either direction."""
        node_id = _argument(self.ontology.identifier, cast_id, node_id)
        depth = 1 if depth is None else _argument("depth", cast_count, depth, 0, MAX_DEPTH)
        node = self._require(node_id)
        seen = {node_id}
        frontier = {node_id}
        edges: dict[tuple[str, str, str], Edge] = {}
        for _ in range(depth):
            if not frontier:
                break
            found = self.db.edges(from_ids=frontier) + self.db.edges(to_ids=frontier)
            reached = set()
            for edge in found:
                edges[(edge.src, edge.rel, edge.dst)] = edge
                reached.update({edge.src, edge.dst} - seen)
            seen |= reached
            frontier = reached
        nodes = self.db.get_nodes(seen - {node_id})
        return {
            "node": self._dict(node),
            "neighbours": [self._dict(n) for n in nodes.values()],
            "edges": [self._edge_dict(e) for e in edges.values()],
        }

    def context(self, node_id: str, include_archived: bool = False) -> dict[str, Any]:
        """What an agent should know before working on `node_id`: its containment chain
        up to the root, its children, and every non-containment link of the node and its
        ancestors (goals served, owners, dependencies, documents and signals about them)."""
        node_id = _argument(self.ontology.identifier, cast_id, node_id)
        include_archived = _argument("include_archived", cast_flag, include_archived)
        node = self._require(node_id)
        chain = self._ancestors(node_id)
        chain_ids = [node_id] + [a.id for a in chain]
        rel = self._containment_rel

        outgoing = [e for e in self.db.edges(from_ids=chain_ids) if e.rel != rel]
        incoming = self.db.edges(to_ids=chain_ids)
        children = [e for e in incoming if e.rel == rel and e.dst == node_id]
        incoming = [e for e in incoming if e.rel != rel]
        nodes = self.db.get_nodes(
            {e.dst for e in outgoing} | {e.src for e in incoming} | {e.src for e in children}
        )

        links = []
        for direction, edge, other_id, own_id in (
            [("out", e, e.dst, e.src) for e in outgoing] + [("in", e, e.src, e.dst) for e in incoming]
        ):
            other = nodes.get(other_id)
            if not self._visible(other, include_archived):
                continue
            entry = {
                "direction": direction,
                "slot": self.ontology.slot_for_rel(edge.rel) or edge.rel,
                "via": None if own_id == node_id else own_id,
                "node": self._dict(other),
            }
            if edge_props := _user_props(edge.props):
                entry["edge"] = edge_props
            if direction == "out" and (path := self._ancestors(other.id)):
                entry["path"] = [self._brief(a) for a in path]
            links.append(entry)

        return {
            "node": self._dict(node),
            "ancestors": [self._dict(a) for a in chain],
            "children": [
                self._dict(nodes[e.src]) for e in children if self._visible(nodes.get(e.src), include_archived)
            ],
            "links": links,
        }

    def query(self, cypher: str, params: Mapping[str, Any] | None = None, limit: int = DEFAULT_ROWS) -> dict[str, Any]:
        """Read-only Cypher on this graph, in the backend's own dialect. Requires a read-only driver: the
        database refuses writes, so this is not a parser-based guard. Rows are capped at `limit`;
        `truncated` says whether more existed. Values come back JSON-safe."""
        limit = DEFAULT_ROWS if limit is None else _argument("limit", cast_count, limit, 1, MAX_ROWS)
        values = {} if params is None else _argument("params", cast_object, params)
        if not isinstance(cypher, str):
            raise ValidationError(f"Invalid `cypher`: expected a query string, got {show(cypher)}")
        text = _argument("cypher", cast_value, cypher, "string", {}).strip().rstrip(";").strip()
        if not text:
            raise ValidationError("The query is empty")
        missing = sorted({m[1] for m in _CYPHER_PARAMS.finditer(text) if m[1]} - set(values))
        if missing:  # Ladybug would treat them as NULL and return no rows
            names = ", ".join(f"${name}" for name in missing)
            raise ValidationError(f"The query uses {names} but no value was given; pass it in `params` (CLI: --param name=value)")
        if not re.search(r"\bLIMIT\b", text, re.IGNORECASE):
            text = f"{text}\nLIMIT {limit + 1}"  # on its own line, so a trailing comment cannot swallow it
        columns, rows = self.db.read_query(text, values)
        return {
            "backend": self.db.backend,
            "columns": columns,
            "rows": [[_json_safe(v) for v in row] for row in rows[:limit]],
            "truncated": len(rows) > limit,
        }

    def validate(self) -> dict[str, Any]:
        """Check every stored node and edge against the ontology."""
        nodes = self.db.find_nodes()
        edges = self.db.edges()
        by_id = {n.id: n for n in nodes}
        issues: list[dict[str, Any]] = []

        out: dict[str, dict[str, list[Link]]] = {}
        for edge in edges:
            slot = self.ontology.slot_for_rel(edge.rel)
            if slot is None:
                issues.append({"id": edge.src, "issue": f"relationship {edge.rel} -> `{edge.dst}` is not in the ontology"})
                continue
            out.setdefault(edge.src, {}).setdefault(slot, []).append(Link(edge.dst, by_id.get(edge.dst), edge.props))

        for node in nodes:
            cls = self.ontology.classes.get(node.cls)
            if cls is None or cls.abstract:
                issues.append({"id": node.id, "class": node.cls, "issue": f"label {node.cls} is not a concrete class"})
                continue
            links = out.get(node.id, {})
            problems = [f"`{s}` is not an edge of {cls.name}" for s in links if s not in cls.slots]
            problems += check_node(self.ontology, cls, node.props, links)
            issues += [{"id": node.id, "class": node.cls, "issue": p} for p in problems]

        # containment cycles: follow first parent until the chain ends or repeats
        parent = {}
        if self._containment_rel:
            parent = {e.src: e.dst for e in edges if e.rel == self._containment_rel}
        reported: set[frozenset[str]] = set()
        for start in parent:
            path: list[str] = []
            current: str | None = start
            while current in parent and current not in path:
                path.append(current)
                current = parent[current]
            if current in path:
                cycle = path[path.index(current):]
                if frozenset(cycle) not in reported:
                    reported.add(frozenset(cycle))
                    issues.append({"id": current, "issue": "containment cycle: " + " -> ".join(cycle + [current])})

        return {"valid": not issues, "checked": {"nodes": len(nodes), "edges": len(edges)}, "issues": issues}
