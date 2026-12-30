"""JSONL snapshots: exact round trips across backends, damage detection, and imports that write all or nothing."""

import json
from datetime import UTC, datetime

import pytest
from click.testing import CliRunner
from conftest import build_project
from fakes import InMemoryDriver

from memory_engine.cli import main
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.errors import OntologyMismatchError, ValidationError
from memory_engine.core.identity import identity_of
from memory_engine.core.schema import schema_for
from memory_engine.core.transfer import (
    create_snapshot,
    dump_snapshot,
    import_snapshot,
    parse_snapshot,
    snapshot_issues,
)
from memory_engine.database.json_driver import JsonDriver
from memory_engine.database.ladybug_driver import LadybugDriver


def make(kind, ontology, path):
    driver = {
        "memory": lambda: InMemoryDriver(ontology.identifier),
        "ladybug": lambda: LadybugDriver(path / "g.lbdb", ontology.identifier),
        "json": lambda: JsonDriver(path / "g.graph", ontology.identifier),
    }[kind]()
    driver.ensure_schema(schema_for(ontology))
    driver.write_meta(ontology.name, identity_of(ontology))
    return driver


def fill(engine):
    ids = build_project(engine)
    engine.remember("Goal", {"id": ids["objective"], "due": "2027-03-31"})
    engine.remember("WorkItem", {"id": ids["task"], "status": "archived", "summary": "line\u2028sep\nnew \"q\" ю"})
    engine.remember("Actor", {"id": "Alex Ю", "title": "Alex", "summary": "s", "kind": "person",
                              "member_of": [{"id": ids["project"], "role": "admin"}]})
    return ids


@pytest.fixture
def text(ontology):
    db = InMemoryDriver(ontology.identifier)
    fill(OntologyEngine(ontology, db, actor="agent"))
    return dump_snapshot(create_snapshot(db, ontology))


def lines(text):
    return [json.loads(line) for line in text.split("\n") if line]


@pytest.mark.parametrize("source", ["ladybug", "json"])
@pytest.mark.parametrize("target", ["ladybug", "json", "memory"])
def test_export_import_export_gives_the_same_bytes(ontology, tmp_path, source, target):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, b = make(source, ontology, tmp_path / "a"), make(target, ontology, tmp_path / "b")
    try:
        fill(OntologyEngine(ontology, a, actor="agent"))
        text = dump_snapshot(create_snapshot(a, ontology))
        result = import_snapshot(b, ontology, parse_snapshot(text))
        assert result == {"imported": {"nodes": 7, "edges": 7}, "created": 7, "replaced": [], "unchanged": 0}
        assert dump_snapshot(create_snapshot(b, ontology)) == text
        assert OntologyEngine(ontology, b).validate()["valid"]
    finally:
        a.close()
        b.close()


def test_format(ontology, text):
    header, *items = lines(text)
    assert header == {"format": "memory-engine-graph", "version": 1, "identifier": "id",
                      "identity": identity_of(ontology), "counts": {"nodes": 7, "edges": 7}}
    assert [i["type"] for i in items] == ["node"] * 7 + ["edge"] * 7
    nodes = {i["id"]: i for i in items if i["type"] == "node"}
    assert list(nodes) == sorted(nodes)
    assert nodes["task"]["props"]["status"] == "archived" and nodes["task"]["props"]["created_by"] == "agent"
    assert nodes["objective"]["props"]["due"] == {"$date": "2027-03-31"}
    [member] = [i for i in items if i.get("rel") == "MEMBER_OF"]
    assert member["props"]["role"] == "admin" and "$datetime" in member["props"]["created_at"]


def test_line_order_and_crlf_do_not_matter(text):
    header, *rest = text.rstrip("\n").split("\n")
    assert dump_snapshot(parse_snapshot("\r\n".join([header, *reversed(rest)]))) == text


def test_damage_is_detected_and_all_of_it_is_listed(text):
    with pytest.raises(ValidationError) as exc:
        parse_snapshot(text[: len(text) - 30])  # cut in the middle of the last line
    assert len(exc.value.issues) == 2 and "line 15" in exc.value.issues[0] and "7 edges, but 6" in exc.value.issues[1]
    with pytest.raises(ValidationError) as exc:
        parse_snapshot("\n".join(text.split("\n")[:4]))  # cut between lines
    assert exc.value.issues == ["the header promises 7 nodes, but 3 could be read",
                                "the header promises 7 edges, but 0 could be read"]
    all_lines = text.split("\n")
    with pytest.raises(ValidationError) as exc:
        parse_snapshot("\n".join([*all_lines[:3], all_lines[2], "nonsense", '{"type": "x"}', *all_lines[3:]]))
    assert [i.split(":")[0] for i in exc.value.issues] == ["line 4", "line 5", "line 6"]
    for bad in ("", "{}", "[1]", '{"status": "error"}', b"\xff\xfe"):
        with pytest.raises(ValidationError):
            parse_snapshot(bad)
    with pytest.raises(ValidationError, match="version 9"):
        parse_snapshot(text.replace('"version": 1', '"version": 9', 1))


def test_every_ontology_issue_is_reported_and_nothing_is_written(ontology, text):
    header, *items = lines(text)
    by_id = {i["id"]: i for i in items if i["type"] == "node"}
    by_id["task"]["props"]["kind"] = "epik"
    by_id["epic"]["props"]["due"] = "2027-01-01"  # text where the ontology has a date
    by_id["kr"]["props"]["created_at"] = "yesterday"
    by_id["project"]["props"]["color"] = "red"
    items.append({"type": "edge", "from": "task", "rel": "DEPENDS_ON", "to": "gone", "props": {}})
    items.append({"type": "edge", "from": "ghost", "rel": "PART_OF", "to": "project", "props": {}})
    header["counts"]["edges"] += 2
    snapshot = parse_snapshot("\n".join(json.dumps(i) for i in [header, *items]))
    issues = "\n".join(snapshot_issues(snapshot, ontology))
    for expected in ("epik", "`gone` does not exist", "`color` is not a property", "source node does not exist",
                     "`created_at` must be datetime"):
        assert expected in issues, issues
    db = InMemoryDriver(ontology.identifier)
    with pytest.raises(ValidationError) as exc:
        import_snapshot(db, ontology, snapshot)
    assert "\n".join(exc.value.issues) == issues and not db.nodes


def test_values_are_never_converted(ontology, text):
    header, *items = lines(text)
    goal = next(i for i in items if i.get("id") == "objective")
    goal["props"]["due"] = "2027-03-31"
    issues = snapshot_issues(parse_snapshot("\n".join(json.dumps(i) for i in [header, *items])), ontology)
    assert issues == ['`objective` (Goal): `due` must be date, got "2027-03-31"']


def test_another_projects_snapshot_is_refused(ontology, text):
    db = InMemoryDriver(ontology.identifier)
    other = text.replace('"name": "%s"' % ontology.name, '"name": "someone-else"', 1)
    with pytest.raises(OntologyMismatchError, match="Nothing was written"):
        import_snapshot(db, ontology, parse_snapshot(other), merge=True)
    assert not db.nodes


@pytest.mark.parametrize("kind", ["ladybug", "json"])
def test_merge(ontology, tmp_path, text, kind):
    db = make(kind, ontology, tmp_path)
    try:
        engine = OntologyEngine(ontology, db)
        snapshot = parse_snapshot(text)
        engine.remember("Project", {"id": "mine", "title": "Mine", "summary": "s"})
        with pytest.raises(ValidationError, match="already has 1 nodes"):
            import_snapshot(db, ontology, snapshot)
        assert import_snapshot(db, ontology, snapshot, merge=True)["created"] == 7
        engine.remember("WorkItem", {"id": "epic", "title": "Changed here"})
        engine.link("task", "serves", "kr")
        again = import_snapshot(db, ontology, snapshot, merge=True)
        assert again == {"imported": {"nodes": 7, "edges": 7}, "created": 0, "replaced": ["epic", "task"], "unchanged": 5}
        assert db.get_nodes(["epic"])["epic"].props["title"] == "Setup wizard UI"
        assert [e.rel for e in db.edges(from_ids=["task"])] == ["PART_OF"]
        assert "mine" in db.get_nodes(["mine"])
    finally:
        db.close()


def test_merge_that_breaks_a_kept_node_is_refused(ontology, text):
    db = InMemoryDriver(ontology.identifier)
    engine = OntologyEngine(ontology, db)
    build_project(engine)
    engine.remember("WorkItem", {"id": "bug", "title": "b", "summary": "s", "kind": "task", "part_of": "epic"})
    header, *items = lines(text)
    # valid on its own, but here `bug` (a task) hangs under `epic`, which the snapshot turns into a task
    items = [i for i in items if i.get("id") != "task" and i.get("from") != "task"]
    for i in items:
        if i.get("id") == "epic":
            i["props"]["kind"] = "task"
    header["counts"] = {"nodes": sum(i["type"] == "node" for i in items), "edges": sum(i["type"] == "edge" for i in items)}
    snapshot = parse_snapshot("\n".join(json.dumps(i) for i in [header, *items]))
    assert snapshot_issues(snapshot, ontology) == []
    before = dump_snapshot(create_snapshot(db, ontology))
    with pytest.raises(ValidationError, match="merged graph") as exc:
        import_snapshot(db, ontology, snapshot, merge=True)
    assert any("`bug`" in i for i in exc.value.issues)
    assert dump_snapshot(create_snapshot(db, ontology)) == before


def test_naive_and_zoned_timestamps_export_as_utc(ontology):
    db = InMemoryDriver(ontology.identifier)
    OntologyEngine(ontology, db).remember("Project", {"id": "p", "title": "P", "summary": "s"})
    db.nodes["p"].props["created_at"] = datetime(2027, 1, 1, tzinfo=UTC)
    assert '"created_at": {"$datetime": "2027-01-01T00:00:00.000000Z"}' in dump_snapshot(create_snapshot(db, ontology))


# ------------------------------------------------------------ command line


def test_cli_export_and_import(tmp_path):
    runner = CliRunner()
    source, target, out = tmp_path / "a.lbdb", tmp_path / "b.graph", tmp_path / "dump.jsonl"
    a, b = ["--db", str(source)], ["--backend", "json", "--db", str(target)]
    missing = runner.invoke(main, [*a, "export"])
    assert missing.exit_code == 2 and json.loads(missing.output)["error"] == "database_unavailable"
    assert not source.exists()
    runner.invoke(main, [*a, "remember", "Project", "-p", "id=p", "-p", "title=Ю", "-p", "summary=s"])

    raw = runner.invoke(main, [*a, "export"])
    saved = json.loads(runner.invoke(main, [*a, "export", "--format", "jsonl", "--out", str(out)]).output)
    assert saved["status"] == "success" and (saved["nodes"], saved["edges"]) == (1, 0)
    assert raw.exit_code == 0 and raw.stdout_bytes == out.read_bytes()

    broken = tmp_path / "broken.jsonl"
    broken.write_bytes(out.read_bytes().replace(b'"title"', b'"titel"'))
    refused = runner.invoke(main, [*b, "import", str(broken)])
    assert refused.exit_code == 1 and len(json.loads(refused.output)["issues"]) == 2
    assert not target.exists()  # refused before the database is even created

    done = runner.invoke(main, [*b, "import", "-"], input=out.read_bytes())
    assert done.exit_code == 0 and json.loads(done.output)["created"] == 1
    assert runner.invoke(main, [*b, "export"]).stdout_bytes == out.read_bytes()
    assert runner.invoke(main, [*b, "import", str(out)]).exit_code == 1
    assert json.loads(runner.invoke(main, [*b, "import", str(out), "--merge"]).output)["unchanged"] == 1
