"""Read-only queries on real backends: rows come back, and the database refuses writes.

Ladybug runs always (embedded). Neo4j is skipped unless a server is reachable (`docker compose up -d`).
"""

import uuid

import pytest
from conftest import build_project

from memory_engine.config import Settings
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.errors import DatabaseUnavailableError, QueryError
from memory_engine.database import open_driver

pytestmark = pytest.mark.ladybug


def _populate(ontology, settings):
    driver = open_driver(settings, ontology)
    try:
        build_project(OntologyEngine(ontology, driver))
    finally:
        driver.close()


def test_ladybug_read_only_query_returns_rows_and_refuses_writes(ontology, tmp_path):
    settings = Settings.from_env(db_path=str(tmp_path / "graph.lbdb"))
    _populate(ontology, settings)

    driver = open_driver(settings, ontology, read_only=True)
    try:
        engine = OntologyEngine(ontology, driver)
        result = engine.query("MATCH (w:WorkItem) RETURN w.kind AS kind, count(*) AS n ORDER BY kind")
        assert result["backend"] == "ladybug"
        assert result["columns"] == ["kind", "n"]
        assert ["task", 1] in result["rows"] and result["truncated"] is False

        with pytest.raises(QueryError):
            engine.query("CREATE (x:WorkItem {id: 'sneaky'}) RETURN x")  # the database refuses; nothing written
        after = engine.query("MATCH (w:WorkItem {id: 'sneaky'}) RETURN w.id AS id")
        assert after["rows"] == []
    finally:
        driver.close()


def test_ladybug_read_only_open_needs_an_existing_graph(ontology, tmp_path):
    settings = Settings.from_env(db_path=str(tmp_path / "missing.lbdb"))
    with pytest.raises(DatabaseUnavailableError):
        open_driver(settings, ontology, read_only=True)
    assert not (tmp_path / "missing.lbdb").exists()  # a read-only open never creates a database


def test_ladybug_read_write_driver_cannot_run_read_queries(ontology, tmp_path):
    settings = Settings.from_env(db_path=str(tmp_path / "rw.lbdb"))
    _populate(ontology, settings)
    driver = open_driver(settings, ontology)
    try:
        with pytest.raises(QueryError):
            OntologyEngine(ontology, driver).query("MATCH (w:WorkItem) RETURN w.id")
    finally:
        driver.close()


@pytest.fixture
def neo4j_driver(ontology):
    from memory_engine.database.neo4j_driver import Neo4jDynamicDriver

    s = Settings.from_env()
    driver = Neo4jDynamicDriver(
        s.neo4j_uri, (s.neo4j_user, s.neo4j_password), s.neo4j_database, ontology.identifier, read_only=True
    )
    try:
        driver.verify()
    except Exception as exc:  # noqa: BLE001 - any connection failure means "no server here"
        driver.close()
        pytest.skip(f"Neo4j not reachable at {s.neo4j_uri}: {exc}")
    yield driver
    driver.close()


@pytest.mark.integration
def test_neo4j_read_only_session_refuses_writes(ontology, neo4j_driver):
    marker = f"ro-{uuid.uuid4().hex[:8]}"
    engine = OntologyEngine(ontology, neo4j_driver)
    assert engine.query("MATCH (n:Node) RETURN count(n) AS n")["backend"] == "neo4j"
    with pytest.raises(QueryError):
        engine.query(f"CREATE (x:Node {{id: '{marker}'}}) RETURN x")
    assert engine.query(f"MATCH (n:Node {{id: '{marker}'}}) RETURN n.id AS id")["rows"] == []
