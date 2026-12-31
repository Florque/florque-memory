"""The rules of an ontology as plain JSON data, so that two sides can compare them and check a graph against
the other side's rules (see remote.py).

    ontology_document(ontology) -> dict -> fingerprint -> "sha256:..."
    dict -> ontology_from_document -> Ontology, usable with core/transfer.py:snapshot_issues

Only what decides whether a graph is valid is included. Titles, descriptions, the root and unknown annotations are
not, and neither is the order of declarations: rewording an ontology does not change its fingerprint. The name and
the modules are the identity's part (core/identity.py).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from .errors import OntologyError
from .parser import (
    TYPE_KINDS,
    ClassDef,
    EdgeProperty,
    EnumDef,
    Ontology,
    PermissibleValue,
    Rule,
    Slot,
    parse_parent_refs,
    split_list,
    _validate,
)

DOCUMENT_VERSION = 1


# ---------------------------------------------------------------- write


def _range(ontology: Ontology, name: str) -> str:
    """`uri` and `string` are stored and checked alike, so they are the same type here."""
    return TYPE_KINDS[name] if ontology.range_kind(name) == "type" else name


def _slot_document(ontology: Ontology, slot: Slot) -> dict[str, Any]:
    ranges = list(dict.fromkeys(_range(ontology, r) for r in slot.ranges))
    return {
        "ranges": sorted(ranges) if slot.is_edge else ranges,  # a value is cast to the first type that takes it
        "required": slot.required,
        "multivalued": slot.multivalued,
        "identifier": slot.identifier,
        "edge": slot.is_edge,
        "edge_properties": {
            p.name: {"range": _range(ontology, p.range), "required": p.required} for p in slot.edge_properties.values()
        },
    }


def _class_document(ontology: Ontology, cls: ClassDef) -> dict[str, Any]:
    rules = [{"when": dict(r.when), "require": sorted(set(r.require))} for r in cls.rules]
    return {
        "is_a": cls.is_a,
        "abstract": cls.abstract,
        "discriminator": cls.discriminator,
        "slots": {s.name: _slot_document(ontology, s) for s in cls.slots.values()},
        "rules": sorted(rules, key=_canonical),
    }


def _value_document(value: PermissibleValue) -> dict[str, Any]:
    return {
        "allowed_parent": sorted({str(r) for r in parse_parent_refs(value.annotations.get("allowed_parent"))}),
        "requires": sorted(set(split_list(value.annotations.get("requires")))),
    }


def ontology_document(ontology: Ontology) -> dict[str, Any]:
    return {
        "version": DOCUMENT_VERSION,
        "identifier": ontology.identifier,
        "containment": ontology.containment,
        "classes": {c.name: _class_document(ontology, c) for c in ontology.classes.values()},
        "enums": {e.name: {v.name: _value_document(v) for v in e.values.values()} for e in ontology.enums.values()},
    }


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def fingerprint(document: Mapping[str, Any]) -> str:
    """SHA-256 of the document as JSON with sorted keys, no spaces and \\u escapes."""
    return "sha256:" + hashlib.sha256(_canonical(document).encode("ascii")).hexdigest()


# ---------------------------------------------------------------- read


def _fields(where: str, raw: Any, kinds: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) != set(kinds):
        raise OntologyError(f"{where} must be an object with exactly {', '.join(kinds)}")
    for name, kind in kinds.items():
        if not isinstance(raw[name], kind):
            raise OntologyError(f"{where} has an invalid `{name}`")
    return raw


def _texts(where: str, raw: list[Any]) -> tuple[str, ...]:
    if not all(isinstance(item, str) and item for item in raw):
        raise OntologyError(f"{where} must list names")
    return tuple(raw)


_TEXT_OR_NONE = (str, type(None))
_SLOT = {"ranges": list, "required": bool, "multivalued": bool, "identifier": bool, "edge": bool, "edge_properties": dict}
_CLASS = {"is_a": _TEXT_OR_NONE, "abstract": bool, "discriminator": _TEXT_OR_NONE, "slots": dict, "rules": list}


def _read_slot(where: str, name: str, raw: Any) -> Slot:
    spec = _fields(where, raw, _SLOT)
    ranges = _texts(f"{where} ranges", spec["ranges"])
    if not ranges and not spec["edge"]:
        raise OntologyError(f"{where} has no range")
    props = {}
    for key, value in spec["edge_properties"].items():
        prop = _fields(f"{where} edge property `{key}`", value, {"range": str, "required": bool})
        props[key] = EdgeProperty(key, prop["range"], prop["required"])
    return Slot(
        name,
        range=ranges[0] if len(ranges) == 1 else None,
        any_of=ranges if len(ranges) > 1 else (),
        required=spec["required"],
        multivalued=spec["multivalued"],
        identifier=spec["identifier"],
        is_edge=spec["edge"],
        edge_properties=props,
    )


def _read_class(name: str, raw: Any, enums: Mapping[str, EnumDef]) -> ClassDef:
    where = f"class `{name}`"
    spec = _fields(where, raw, _CLASS)
    slots = {s: _read_slot(f"{where} slot `{s}`", s, v) for s, v in spec["slots"].items()}
    kind = spec["discriminator"]
    if kind is not None and (kind not in slots or slots[kind].range not in enums):
        raise OntologyError(f"{where} has a discriminator that is not an enum slot")
    rules = []
    for item in spec["rules"]:
        rule = _fields(f"{where} rule", item, {"when": dict, "require": list})
        _texts(f"{where} rule", list(rule["when"].values()))
        rules.append(Rule("", dict(rule["when"]), _texts(f"{where} rule", rule["require"])))
    return ClassDef(name, "", spec["is_a"], spec["abstract"], {}, slots, rules, kind)


def _check_ancestry(classes: Mapping[str, ClassDef]) -> None:
    """`Ontology.is_subclass` walks up `is_a` and would never return on a cycle."""
    for name in classes:
        seen: set[str] = set()
        current: str | None = name
        while current is not None:
            if current in seen or current not in classes:
                raise OntologyError(f"class `{name}` has an undefined or circular `is_a`")
            seen.add(current)
            current = classes[current].is_a


def ontology_from_document(document: Any, name: str) -> Ontology:
    """The Ontology a document describes. The document may come from an untrusted source: whatever is wrong with
    it raises OntologyError. Texts such as descriptions are empty, so use it for checks, not for display."""
    if isinstance(document, dict) and document.get("version") != DOCUMENT_VERSION:
        raise OntologyError(f"the ontology document does not have version {DOCUMENT_VERSION}")
    spec = _fields(
        "the ontology document", document,
        {"version": int, "identifier": str, "containment": _TEXT_OR_NONE, "classes": dict, "enums": dict},
    )
    enums = {}
    for enum, raw_values in spec["enums"].items():
        if not isinstance(raw_values, dict):
            raise OntologyError(f"enum `{enum}` must be an object")
        values = {}
        for value, raw in raw_values.items():
            where = f"enum `{enum}` value `{value}`"
            lists = _fields(where, raw, {"allowed_parent": list, "requires": list})
            values[value] = PermissibleValue(value, "", {k: ",".join(_texts(where, v)) for k, v in lists.items() if v})
        enums[enum] = EnumDef(enum, "", values)
    classes = {c: _read_class(c, raw, enums) for c, raw in spec["classes"].items()}
    _check_ancestry(classes)
    ontology = Ontology(name, name, "", classes, enums, spec["containment"], root=None)
    ontology.identifier = _validate(ontology)
    if ontology.identifier != spec["identifier"]:
        raise OntologyError("the ontology document names another identifier than its classes use")
    return ontology


# ---------------------------------------------------------------- compare


def differences(local: Mapping[str, Any], remote: Mapping[str, Any]) -> list[str]:
    """What differs between two documents, by class, slot, enum and value. Empty means the same rules."""
    found = [
        f"`{key}` is `{local[key]}` locally and `{remote[key]}` remotely"
        for key in ("identifier", "containment")
        if local[key] != remote[key]
    ]

    def compare(kind: str, a: Mapping[str, Any], b: Mapping[str, Any]) -> list[str]:
        """Entries on one side only are listed; the names of those on both sides that differ are returned."""
        for key in sorted(set(a) ^ set(b)):
            found.append(f"{kind} `{key}` is only in the {'local' if key in a else 'remote'} ontology")
        return [key for key in sorted(set(a) & set(b)) if a[key] != b[key]]

    for name in compare("class", local["classes"], remote["classes"]):
        a, b = local["classes"][name], remote["classes"][name]
        for slot in compare(f"class `{name}`: slot", a["slots"], b["slots"]):
            keys = [k for k in a["slots"][slot] if a["slots"][slot][k] != b["slots"][slot][k]]
            found.append(f"class `{name}`: slot `{slot}` differs in {', '.join(keys)}")
        if keys := [k for k in a if k != "slots" and a[k] != b[k]]:
            found.append(f"class `{name}` differs in {', '.join(keys)}")
    for name in compare("enum", local["enums"], remote["enums"]):
        for value in compare(f"enum `{name}`: value", local["enums"][name], remote["enums"][name]):
            found.append(f"enum `{name}`: value `{value}` differs in its allowed parents or required edges")
    return found
