"""Project mode: merge a work ontology and a domain ontology into one graph.

Bridges come from their own file (core/bridges.py). Each bridge adds one optional edge to a work
class that points at domain classes. Neither ontology names the other, so the work ontology is
complete on its own.

Namespacing: everything that comes from the domain ontology is prefixed (default `dom`):
classes, enums and edge slots, so `Component` becomes `dom_Component`, `part_of` becomes
`dom_part_of` (relationship `DOM_PART_OF`). Property (column) names stay unchanged: they live inside
their own node table and cannot clash. The work ontology is never prefixed.

Bridges are optional, so cross-module links never make a class uncreatable. Cycle checks stay per
module, and the merged containment slot is the work ontology's.
"""

from __future__ import annotations

import re
from dataclasses import replace

from ..config import load_manifest
from .bridges import Bridge, BridgeSet, load_bridges
from .errors import OntologyError
from .parser import ClassDef, EdgeProperty, EnumDef, Ontology, PermissibleValue, Rule, Slot, load_ontology, split_list

DEFAULT_DOMAIN_PREFIX = "dom"
_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def prefix_ontology(domain: Ontology, prefix: str) -> Ontology:
    """Rename every class, enum and edge slot of `domain` to `<prefix>_<name>`.

    Every reference follows: `is_a`, class and enum ranges, `any_of`, edge property ranges, rule
    `require`, `requires` and `allowed_parent` annotations, the containment slot and the root.
    """
    if not _PREFIX.match(prefix):
        raise OntologyError(f"domain prefix `{prefix}` must start with a letter and use only letters and digits")

    classes_map = {n: f"{prefix}_{n}" for n in domain.classes}
    enums_map = {n: f"{prefix}_{n}" for n in domain.enums}
    edge_names = {s.name for c in domain.classes.values() for s in c.slots.values() if s.is_edge}

    def rclass_or_enum(name: str) -> str:
        return classes_map.get(name) or enums_map.get(name) or name

    def redge(name: str) -> str:
        return f"{prefix}_{name}" if name in edge_names else name

    def rref(ref: str) -> str:
        """`Class` or `Class:value` from an allowed_parent annotation."""
        cls, sep, value = ref.strip().partition(":")
        return classes_map.get(cls, cls) + (f"{sep}{value}" if sep else "")

    def rannotations(annotations: dict) -> dict:
        out = dict(annotations)
        if "allowed_parent" in out:
            out["allowed_parent"] = ",".join(rref(r) for r in split_list(out["allowed_parent"]))
        if "requires" in out:
            out["requires"] = ",".join(redge(n) for n in split_list(out["requires"]))
        return out

    def rslot(slot: Slot) -> Slot:
        return replace(
            slot,
            name=redge(slot.name),
            range=rclass_or_enum(slot.range) if slot.range else None,
            any_of=tuple(rclass_or_enum(r) for r in slot.any_of),
            edge_properties={
                k: EdgeProperty(p.name, rclass_or_enum(p.range), p.required)
                for k, p in slot.edge_properties.items()
            },
        )

    classes: dict[str, ClassDef] = {}
    for cls in domain.classes.values():
        slots = {}
        for slot in cls.slots.values():
            renamed = rslot(slot)
            slots[renamed.name] = renamed
        rules = [
            Rule(r.description, dict(r.when), tuple(redge(n) for n in r.require)) for r in cls.rules
        ]
        new_name = classes_map[cls.name]
        classes[new_name] = replace(
            cls,
            name=new_name,
            is_a=classes_map.get(cls.is_a, cls.is_a) if cls.is_a else None,
            slots=slots,
            rules=rules,
        )

    enums: dict[str, EnumDef] = {}
    for enum in domain.enums.values():
        values = {
            v: PermissibleValue(pv.name, pv.description, rannotations(pv.annotations))
            for v, pv in enum.values.items()
        }
        enums[enums_map[enum.name]] = EnumDef(enums_map[enum.name], enum.description, values)

    return replace(
        domain,
        classes=classes,
        enums=enums,
        containment=redge(domain.containment) if domain.containment else None,
        root=classes_map.get(domain.root, domain.root) if domain.root else None,
    )


def merge_ontologies(
    name: str,
    work: Ontology,
    domain: Ontology,
    prefix: str = DEFAULT_DOMAIN_PREFIX,
    bridges: BridgeSet | None = None,
) -> Ontology:
    """One ontology for a project. Both inputs must already be valid on their own; the bridges are
    checked against them here, because only the merge sees both."""
    if work.identifier != domain.identifier:
        raise OntologyError(
            f"work and domain ontologies use different identifier slots "
            f"(`{work.identifier}` vs `{domain.identifier}`); they must match"
        )

    unprefixed = domain
    domain = prefix_ontology(domain, prefix)

    clashes = sorted(set(work.classes) & set(domain.classes))
    if clashes:
        raise OntologyError("class names clash between the work and domain ontologies: " + ", ".join(clashes))
    enum_clashes = sorted(set(work.enums) & set(domain.enums))
    if enum_clashes:
        raise OntologyError("enum names clash between the work and domain ontologies: " + ", ".join(enum_clashes))

    classes = dict(work.classes)
    bridge_info = []
    for bridge in bridges.bridges if bridges else ():
        classes = _add_bridge(classes, unprefixed, bridge, prefix)
        bridge_info.append({"name": bridge.name, "from": bridge.source, "to": [f"{prefix}_{t}" for t in bridge.targets],
                            "description": bridge.description})
    classes.update(domain.classes)

    return Ontology(
        name=name,
        title=name,
        description=work.description,
        classes=classes,
        enums={**work.enums, **domain.enums},
        containment=work.containment,
        root=work.root,
        identifier=work.identifier,
        source=work.source,
        annotations={
            "modules": {"work": work.name, "domain": domain.name, "domain_prefix": prefix},
            "bridges": bridge_info,
        },
    )


def _add_bridge(classes: dict[str, ClassDef], domain: Ontology, bridge: Bridge, prefix: str) -> dict[str, ClassDef]:
    """Add one bridge edge to its work class, checking both ends. Returns the new class map."""
    source = classes.get(bridge.source)  # the current map: earlier bridges on this class are kept
    if source is None:
        raise OntologyError(f"bridge `{bridge.name}`: work ontology has no class `{bridge.source}`")
    if source.abstract:
        raise OntologyError(f"bridge `{bridge.name}`: `{bridge.source}` is abstract; bridge from a concrete class")
    for target in bridge.targets:
        found = domain.classes.get(target)
        if found is None:
            raise OntologyError(f"bridge `{bridge.name}`: domain ontology has no class `{target}`")
        if found.abstract:
            raise OntologyError(f"bridge `{bridge.name}`: domain class `{target}` is abstract")
    if bridge.name in source.slots:
        raise OntologyError(
            f"bridge `{bridge.name}`: `{bridge.source}` already has a slot named `{bridge.name}`"
        )
    description = bridge.description or f"Bridge from {bridge.source} to {', '.join(bridge.targets)}."
    slot = Slot(
        name=bridge.name,
        description=description,
        any_of=tuple(f"{prefix}_{t}" for t in bridge.targets),
        multivalued=True,
        is_edge=True,
        annotations={"edge": True, "bridge": True},
    )
    return {**classes, source.name: replace(source, slots={**source.slots, bridge.name: slot})}


def work_only_project(name: str, work: Ontology) -> Ontology:
    """A project without a domain: the work ontology under the project's name. It records the same
    module stamp as a merged project, so a domain can be added to it later (project_update.py)."""
    return replace(
        work,
        name=name,
        title=name,
        annotations={**work.annotations, "modules": {"work": work.name, "domain": None, "domain_prefix": None},
                     "bridges": []},
    )


def load_project(manifest_path) -> Ontology:
    """Read a project manifest, load its ontologies and bridges, and merge them (or keep it work-only)."""
    manifest = load_manifest(manifest_path)
    if manifest.domain is None:
        return work_only_project(manifest.name, load_ontology(manifest.work))
    return merge_ontologies(
        manifest.name,
        load_ontology(manifest.work),
        load_ontology(manifest.domain),
        prefix=manifest.domain_prefix,
        bridges=load_bridges(manifest.bridges) if manifest.bridges else None,
    )
