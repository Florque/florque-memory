"""Ontology documents: a stable fingerprint, a faithful round trip, and defensive reading."""

import copy

import pytest
import yaml
from conftest import build_project
from fakes import InMemoryDriver

from memory_engine.config import bundled_ontologies, default_ontology_path, ontologies_dir
from memory_engine.core.compat import differences, fingerprint, ontology_document, ontology_from_document
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.errors import OntologyError
from memory_engine.core.parser import load_ontology, parse_ontology
from memory_engine.core.project import load_project
from memory_engine.core.transfer import create_snapshot, snapshot_issues


@pytest.fixture
def raw():
    return yaml.safe_load(default_ontology_path().read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(bundled_ontologies()))
def test_round_trip_of_bundled_ontologies(name):
    document = ontology_document(load_ontology(bundled_ontologies()[name]))
    again = ontology_document(ontology_from_document(document, name))
    assert again == document and fingerprint(again) == fingerprint(document)


def test_round_trip_of_a_merged_project():
    ontology = load_project(ontologies_dir().parent / "projects" / "florque" / "project.yaml")
    document = ontology_document(ontology)
    assert ontology_document(ontology_from_document(document, "x")) == document


def test_wording_and_order_do_not_change_the_fingerprint(raw, ontology):
    before = fingerprint(ontology_document(ontology))
    raw["description"] = "other words"
    for section in ("classes", "enums"):
        raw[section] = dict(reversed(raw[section].items()))
        for spec in raw[section].values():
            spec["description"] = "other words"
    assert fingerprint(ontology_document(parse_ontology(raw))) == before


def test_a_rule_changes_the_fingerprint_and_is_named(raw, ontology):
    raw["slots"]["title"]["required"] = not raw["slots"]["title"].get("required", False)
    raw["classes"]["Extra"] = {"slots": ["id", "title"]}
    changed = ontology_document(parse_ontology(raw))
    local = ontology_document(ontology)
    assert fingerprint(changed) != fingerprint(local)
    found = differences(local, changed)
    assert "class `Extra` is only in the remote ontology" in found
    assert "class `Project`: slot `title` differs in required" in found
    assert differences(local, local) == []


def test_the_rebuilt_ontology_judges_a_graph_like_the_original(ontology):
    db = InMemoryDriver(ontology.identifier)
    build_project(OntologyEngine(ontology, db))
    rebuilt = ontology_from_document(ontology_document(ontology), ontology.name)
    assert snapshot_issues(create_snapshot(db, ontology), rebuilt) == []
    db.nodes["task"].props["kind"] = "epik"
    db.nodes["epic"].props["due"] = "soon"
    db.nodes["initiative"].props["kind"] = "task"
    snapshot = create_snapshot(db, ontology)
    issues = snapshot_issues(snapshot, ontology)
    # only the explanation of a rule is lost with the descriptions
    assert issues and [i.split(":")[0] for i in snapshot_issues(snapshot, rebuilt)] == [i.split(":")[0] for i in issues]


def _set(document, path, value):
    *parents, last = path
    for key in parents:
        document = document[key]
    document[last] = value


@pytest.mark.parametrize("path, value", [
    (["version"], 2),
    (["classes"], []),
    (["classes"], {}),
    (["identifier"], "title"),
    (["containment"], 7),
    (["classes", "Project", "is_a"], "Project"),  # a cycle must not hang
    (["classes", "Project", "is_a"], "Nowhere"),
    (["classes", "Project", "extra"], 1),
    (["classes", "WorkItem", "discriminator"], "title"),
    (["classes", "WorkItem", "slots", "title", "ranges"], []),
    (["classes", "WorkItem", "slots", "title", "ranges"], [{}]),
    (["classes", "WorkItem", "slots", "title", "ranges"], ["nothing"]),
    (["classes", "WorkItem", "slots", "title"], None),
    (["classes", "WorkItem", "rules"], [{"when": {"kind": 1}, "require": []}]),
    (["classes", "WorkItem", "rules"], [{"when": {}, "require": ["nothing"]}]),
    (["enums", "Bad"], ["x"]),
    (["enums", "Bad"], {"x": {"allowed_parent": "a", "requires": []}}),
])
def test_a_bad_document_is_refused(ontology, path, value):
    document = copy.deepcopy(ontology_document(ontology))
    _set(document, path, value)
    with pytest.raises(OntologyError):
        ontology_from_document(document, "x")


@pytest.mark.parametrize("document", [None, [], "x", {}])
def test_something_else_is_refused(document):
    with pytest.raises(OntologyError):
        ontology_from_document(document, "x")
