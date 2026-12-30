"""Read-only query path: engine.query, the query_graph tool, and the refusal on read-write connections."""

from typing import Any

import pytest
from fakes import InMemoryDriver

from memory_engine.core.engine import MAX_ROWS, OntologyEngine
from memory_engine.core.errors import QueryError, ValidationError
from memory_engine.tools import TOOLS, handle_agent_call


class ReadOnlyFake(InMemoryDriver):
    """Records what the engine sends; returns `total` rows of ["id-<n>", "ts"]."""

    read_only = True

    def __init__(self, total: int = 3):
        super().__init__()
        self.total = total
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def read_query(self, cypher, params):
        self.sent.append((cypher, dict(params)))
        rows = [[f"id-{i}", None] for i in range(self.total)]
        return ["id", "when"], rows


def test_query_adds_a_limit_on_its_own_line_and_reports_truncation(ontology):
    db = ReadOnlyFake(total=3)
    result = OntologyEngine(ontology, db).query("MATCH (w:WorkItem) RETURN w.id AS id // all of them", limit=2)
    sent, _ = db.sent[0]
    assert sent.endswith("\nLIMIT 3")  # one more than the limit; on its own line after the comment
    assert result["backend"] == "memory"
    assert result["columns"] == ["id", "when"]
    assert len(result["rows"]) == 2 and result["truncated"] is True


def test_query_keeps_an_explicit_limit(ontology):
    db = ReadOnlyFake(total=1)
    result = OntologyEngine(ontology, db).query("MATCH (w:WorkItem) RETURN w.id AS id LIMIT 5")
    assert db.sent[0][0].count("LIMIT") == 1
    assert result["truncated"] is False


def test_query_passes_params_through(ontology):
    db = ReadOnlyFake()
    OntologyEngine(ontology, db).query("MATCH (w:WorkItem) WHERE w.status = $s RETURN w.id AS id", {"s": "done"})
    assert db.sent[0][1] == {"s": "done"}


def test_read_write_connection_refuses_queries(ontology):
    with pytest.raises(QueryError):
        OntologyEngine(ontology, InMemoryDriver()).query("MATCH (w:WorkItem) RETURN w.id")


@pytest.mark.parametrize("limit", [0, MAX_ROWS + 1])
def test_limit_bounds(ontology, limit):
    with pytest.raises(ValidationError):
        OntologyEngine(ontology, ReadOnlyFake()).query("MATCH (w:WorkItem) RETURN w.id", limit=limit)


def test_empty_query_is_rejected(ontology):
    with pytest.raises(ValidationError):
        OntologyEngine(ontology, ReadOnlyFake()).query("   ;")


def test_query_graph_is_a_read_only_tool(ontology):
    assert TOOLS["query_graph"].read_only is True
    assert {name for name, t in TOOLS.items() if t.read_only} == {"describe_ontology", "query_graph", "validate_memory"}
    envelope = handle_agent_call(
        OntologyEngine(ontology, ReadOnlyFake(total=1)),
        "query_graph",
        {"cypher": "MATCH (w:WorkItem) RETURN w.id AS id", "limit": 5},
    )
    assert envelope["status"] == "success" and envelope["rows"] == [["id-0", None]]


def test_query_graph_on_read_write_connection_returns_an_error_envelope(ontology):
    envelope = handle_agent_call(
        OntologyEngine(ontology, InMemoryDriver()), "query_graph", {"cypher": "MATCH (w) RETURN w"}
    )
    assert envelope["status"] == "error" and envelope["error"] == "query_failed"
