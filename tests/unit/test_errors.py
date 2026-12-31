"""Requests an agent plausibly gets wrong: each must come back as an envelope that says what to fix."""

import json

import pytest
from click.testing import CliRunner
from conftest import build_project
from fakes import InMemoryDriver

from memory_engine.cli import main
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.errors import DatabaseError, close_match
from memory_engine.core.skill import render_skill_md
from memory_engine.database.ladybug_driver import LadybugDriver, _is_lock_error
from memory_engine.tools import handle_agent_call

INTERNALS = ("exception:", "STRUCT", "pybind", "PYBIND", "Traceback", "object has no attribute")


@pytest.fixture(params=["memory", "ladybug"])
def engine(request, ontology):
    db = InMemoryDriver() if request.param == "memory" else LadybugDriver()
    engine = OntologyEngine(ontology, db, actor="tester")
    engine.init()
    build_project(engine)
    engine.remember("WorkItem", {"id": "task-2", "title": "Second", "summary": "s", "kind": "task", "part_of": "epic",
                                 "depends_on": ["task"]})
    yield engine
    db.close()


def refused(engine, tool, args, *expected, code="validation_error"):
    result = handle_agent_call(engine, tool, args)
    assert result["status"] == "error" and result["error"] == code, result
    text = "\n".join([result["message"], *result.get("issues", [])])
    for part in expected:
        assert part in text
    assert not [word for word in INTERNALS if word in text]
    return result


STRUCT = {"offset": 0, "table": 1}


@pytest.mark.parametrize("bad", [STRUCT, ["task"], None, True, "", 1.5, "\ud800"])
@pytest.mark.parametrize("tool, args, name", [
    ("unlink_entities", {"from_id": "task-2", "relation_type": "depends_on", "to_id": "task"}, "from_id"),
    ("unlink_entities", {"from_id": "task-2", "relation_type": "depends_on", "to_id": "task"}, "to_id"),
    ("link_entities", {"from_id": "task-2", "relation_type": "depends_on", "to_id": "task"}, "from_id"),
    ("link_entities", {"from_id": "task-2", "relation_type": "depends_on", "to_id": "task"}, "to_id"),
    ("get_entity", {}, "id"),
    ("get_context", {}, "id"),
    ("update_field", {"field": "title", "value": "x"}, "id"),
])
def test_ids_must_be_strings(engine, tool, args, name, bad):
    refused(engine, tool, {**args, name: bad}, f"Invalid `{name}`")


def test_unlink_takes_plain_ids(engine):
    result = handle_agent_call(engine, "unlink_entities", {
        "from_id": " task-2 ", "relation_type": "depends_on", "to_id": "task",
    })
    assert result == {"status": "success", "removed": {"from": "task-2", "slot": "depends_on", "to": "task"}}


def test_unlink_explains_what_is_there(engine):
    args = {"from_id": "task", "relation_type": "depends_on", "to_id": "task-2"}
    refused(engine, "unlink_entities", args, "swap the ids", code="not_found")
    args = {"from_id": "task-2", "relation_type": "depends_on", "to_id": "epic"}
    refused(engine, "unlink_entities", args, "points to: task", code="not_found")
    args = {"from_id": "task", "relation_type": "part_of", "to_id": "epic"}
    refused(engine, "unlink_entities", args, "link `task` to the new target instead", "`part_of` is required")


def test_partial_update_keeps_everything_else(engine):
    before = engine.get("task-2")
    result = engine.remember("WorkItem", {"id": "task-2", "title": "Renamed"})
    assert result["created"] is False
    after = engine.get("task-2")
    changed = {k for k in before["node"] if before["node"][k] != after["node"][k]}
    assert changed == {"title", "updated_at"}
    assert sorted(map(str, after["edges"])) == sorted(map(str, before["edges"]))


def test_partial_update_mistakes(engine):
    result = refused(engine, "remember_entity", {"entity_type": "WorkItem", "properties": {"id": "tsk", "title": "x"}},
                     "no node has this id yet (did you mean `task`?)")
    assert "`summary` is required" in result["issues"]
    refused(engine, "remember_entity", {"entity_type": "Goal", "properties": {"id": "task", "title": "x"}},
            "`task` is a WorkItem, not a Goal", "use the class WorkItem")


@pytest.mark.parametrize("payload", ["title=x", ["a"], [["id", "task"], ["title", "x"]], None, 5])
def test_properties_must_be_an_object(engine, payload):
    refused(engine, "remember_entity", {"entity_type": "WorkItem", "properties": payload}, "must be a JSON object")
    assert engine.get("task")["node"]["title"] == "Build step 1"


def test_update_field(engine):
    edges = engine.get("task-2")["edges"]
    result = handle_agent_call(engine, "update_field", {"id": "task-2", "field": "due", "value": "2027-01-31"})
    assert result["status"] == "success"
    assert result["updated"]["previous"] is None and str(result["updated"]["value"]) == "2027-01-31"
    assert result["node"]["title"] == "Second" and result["node"]["updated_by"] == "tester"
    assert len(engine.get("task-2")["edges"]) == len(edges)
    cleared = engine.update_field("task-2", "due", None)
    assert "due" not in cleared["node"]


@pytest.mark.parametrize("field, value, expected", [
    ("titel", "x", "did you mean `title`?"),
    ("due", "tomorrow", "expected an ISO date"),
    ("status", "finishd", "allowed: proposed, active, in-progress, done"),
    ("status", "done", "at least one deliverable"),  # rules apply as in remember
    ("title", None, "`title` is required"),
    ("title", ["x"], "expected a single value"),
    ("id", "other", "cannot be changed"),
    ("updated_at", "2027-01-01", "cannot be changed"),
    ("part_of", "initiative", "replaces the current target"),
    ("depends_on", "epic", "mem link task depends_on"),
    (3, "x", "expected a property name"),
])
def test_update_field_refusals(engine, field, value, expected):
    before = engine.get("task")
    refused(engine, "update_field", {"id": "task", "field": field, "value": value}, expected)
    assert engine.get("task") == before


def test_unknown_names_get_a_suggestion(engine):
    refused(engine, "recall_context", {"entity_type": "WorkItm"}, "did you mean `WorkItem`?")
    refused(engine, "get_entity", {"id": "tsak"}, "did you mean `task`?", code="not_found")
    link = {"from_id": "task-2", "relation_type": "dependson", "to_id": "task"}
    refused(engine, "link_entities", link, "did you mean `depends_on`?")
    refused(engine, "link_entities", {**link, "relation_type": "depends_on", "to_id": "tsk"}, "did you mean `task`?")
    refused(engine, "link_entities", {**link, "relation_type": "title"}, "is a property of WorkItem, not an edge")
    refused(engine, "recall_context", {"entity_type": "WorkItem", "filters": {"statuss": "done"}}, "`status`?")
    assert "remember_entity" in handle_agent_call(engine, "remember", {})["message"]
    assert close_match("due_date", ["title", "due"]) == "due" and close_match("zzz", ["title"]) is None


@pytest.mark.parametrize("tool, args, name", [
    ("recall_context", {"entity_type": "WorkItem", "limit": "abc"}, "limit"),
    ("recall_context", {"entity_type": "WorkItem", "limit": -1}, "limit"),
    ("recall_context", {"entity_type": "WorkItem", "limit": {}}, "limit"),
    ("recall_context", {"entity_type": "WorkItem", "filters": "kind=task"}, "filters"),
    ("recall_context", {"entity_type": "WorkItem", "include_archived": "maybe"}, "include_archived"),
    ("search_memory", {"text": ["a"]}, "text"),
    ("get_entity", {"id": "task", "depth": "x"}, "depth"),
    ("get_entity", {"id": "task", "depth": 9}, "depth"),
    ("query_graph", {"cypher": "RETURN 1", "limit": "abc"}, "limit"),
    ("query_graph", {"cypher": 5}, "cypher"),
    ("query_graph", {"cypher": "RETURN 1", "params": [1]}, "params"),
    ("link_entities", {"from_id": "task", "relation_type": 4, "to_id": "epic"}, "relation_type"),
    ("link_entities", {"from_id": "task", "relation_type": "depends_on", "to_id": "epic", "properties": "a=b"}, "properties"),
])
def test_argument_types(engine, tool, args, name):
    refused(engine, tool, args, f"Invalid `{name}`")


def test_loose_but_clear_arguments_are_accepted(engine):
    assert len(handle_agent_call(engine, "recall_context", {"entity_type": "WorkItem", "limit": "2"})["data"]) == 2
    engine.update_field("task-2", "status", "archived")
    found = handle_agent_call(engine, "recall_context", {"entity_type": "WorkItem", "include_archived": "false"})
    assert "task-2" not in [n["id"] for n in found["data"]]  # the text "false" is not true


def test_unknown_arguments_are_refused(engine):
    refused(engine, "recall_context", {"entity_type": "WorkItem", "filter": {"kind": "task"}}, "did you mean `filters`?")
    refused(engine, "get_entity", {"entity_id": "task"}, "Missing argument `id`", "`entity_id` is not an argument")
    refused(engine, "get_entity", ["task"], "must be a JSON object")


def test_link_properties_cannot_redirect_the_edge(engine):
    args = {"from_id": "task", "relation_type": "depends_on", "to_id": "epic", "properties": {"id": "initiative"}}
    refused(engine, "link_entities", args, "the target goes in `to_id`")


def test_query_without_a_parameter_value(engine):
    refused(engine, "query_graph", {"cypher": "MATCH (n) WHERE n.id = $x RETURN n"}, "$x")
    # `$` in text and comments is not a parameter: this gets as far as the read-only check
    cypher = "MATCH (n) WHERE n.id = 'it\\'s $5' // costs $x\n RETURN n"
    refused(engine, "query_graph", {"cypher": cypher}, "read-only", code="query_failed")


def test_bugs_and_driver_failures_are_not_blamed_on_the_request(ontology):
    class Broken(InMemoryDriver):
        def get_nodes(self, ids):
            raise KeyError("boom")

    result = handle_agent_call(OntologyEngine(ontology, Broken()), "get_entity", {"id": "x"})
    assert result["error"] == "internal_error" and "bug in memory-engine" in result["message"]
    assert "KeyError" in result["detail"] and "test_errors.py" in result["detail"]

    db = LadybugDriver()
    with pytest.raises(DatabaseError) as info:
        db._rows("MATCH (n:Nope) RETURN n")
    assert "Nope" not in info.value.message and "Nope" in info.value.detail
    with pytest.raises(DatabaseError):  # the client raises ValueError, not RuntimeError, for this one
        db._rows("RETURN $a", {"a": [1, "x"]})
    db.close()


def test_lock_detection_ignores_the_path():
    assert not _is_lock_error(RuntimeError("bad file /data/blocks/x.lbdb"), "/data/blocks/x.lbdb")
    assert _is_lock_error(RuntimeError("Could not set lock on file : /data/x.lbdb"), "/data/x.lbdb")


# ---------------------------------------------------------------- command line


@pytest.fixture
def mem(tmp_path):
    def run(*args, code=0):
        result = CliRunner().invoke(main, ["--db", str(tmp_path / "g.lbdb"), *args])
        assert result.exit_code == code, result.output
        return json.loads(result.output)

    run("remember", "Project", "-p", "id=p", "-p", "title=P", "-p", "summary=s")
    return run


def test_cli_set(mem):
    assert mem("set", "p", "title", "New")["node"]["summary"] == "s"
    assert mem("set", "p", "title", "-5")["updated"]["value"] == "-5"
    assert "--text" in mem("set", "p", "title", "[WIP] x", code=1)["message"]
    assert mem("set", "p", "title", "[WIP] x", "--text")["node"]["title"] == "[WIP] x"
    assert mem("set", "p", "title", "null", code=1)["issues"] == ["`title` is required"]


@pytest.mark.parametrize("args", [
    ["unlink", "p", "part_of"],
    ["get", "p", "--depth", "9"],
    ["recall", "Project", "--limit", "abc"],
    ["remember", "Project", "-p", "title"],
    ["remember", "Project", "-j", "{bad"],
    ["call", "get_entity", "[]"],
    ["nope"],
])
def test_cli_usage_mistakes_are_envelopes(mem, args):
    result = mem(*args, code=1)
    assert result["error"] == "usage_error" and result["message"] and result["usage"].startswith("main")


def test_cli_unknown_tool(mem):
    assert "did you mean `remember_entity`?" in mem("call", "remember", "{}", code=1)["message"]


def test_cli_query_errors(mem):
    syntax = mem("query", "MATCH (n RETURN n", code=1)
    assert syntax["error"] == "query_failed" and "line: 1, offset: 9" in syntax["message"]
    assert "Parser exception" in syntax["detail"] and "Parser exception" not in syntax["message"]
    assert "did you mean `Project`?" in mem("query", "MATCH (n:Projct) RETURN n", code=1)["message"]
    assert "did you mean `title`?" in mem("query", "MATCH (n:Project) RETURN n.titel", code=1)["message"]
    assert "read-only" in mem("query", "CREATE (n:Project {id: 'z'}) RETURN n", code=1)["message"]
    assert "one Cypher statement" in mem("query", "RETURN 1; RETURN 2", code=1)["message"]
    assert "The value of $a" in mem("query", "RETURN $a", "--param", 'a=[1,"x"]', code=1)["message"]


def test_cli_unexpected_failure_is_an_envelope(mem, monkeypatch):
    monkeypatch.setattr(OntologyEngine, "validate", lambda self: 1 / 0)
    result = mem("validate", code=2)
    assert result["error"] == "internal_error" and "ZeroDivisionError" in result["detail"]


def test_cli_unusable_database_file(tmp_path):
    junk = tmp_path / "blocks.lbdb"
    junk.write_text("not a database " * 500)
    result = CliRunner().invoke(main, ["--db", str(junk), "get", "x"])
    payload = json.loads(result.output)
    assert result.exit_code == 2 and payload["error"] == "database_unavailable"
    assert "not a Ladybug database" in payload["message"] and payload["detail"]


def test_neo4j_errors_are_translated(monkeypatch):
    neo4j_driver = pytest.importorskip("memory_engine.database.neo4j_driver")
    monkeypatch.setenv("NEO4J_URI", "no-scheme")
    result = CliRunner().invoke(main, ["--backend", "neo4j", "validate"])
    payload = json.loads(result.output)
    assert result.exit_code == 2 and "NEO4J_URI is `no-scheme`" in payload["message"]

    from neo4j.exceptions import ClientError

    driver = neo4j_driver.Neo4jDynamicDriver("bolt://127.0.0.1:1", ("a", "b"))

    def fail(*args, **kwargs):
        raise ClientError("raw server text")

    monkeypatch.setattr(driver, "_read", fail)
    with pytest.raises(DatabaseError) as info:
        driver.get_nodes(["x"])
    assert "raw server text" not in info.value.message and "raw server text" in info.value.detail
    driver.close()


def test_bare_command_still_shows_help():
    assert "Usage:" in CliRunner().invoke(main, []).output


def test_skill_documents_partial_updates(ontology):
    text = render_skill_md(ontology)
    assert "`mem set <id> <property> <value>`" in text and "**Updates are partial.**" in text
