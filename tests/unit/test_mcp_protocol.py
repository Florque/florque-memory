"""The MCP server's message handling, without a process or a database."""

import json

import pytest
from fakes import InMemoryDriver

from memory_engine import mcp_server
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.errors import DatabaseBusyError
from memory_engine.mcp_server import LEGACY_VERSIONS, McpServer, input_schema, list_tools
from memory_engine.tools import TOOLS, Tool

MODERN = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


class FakeSession:
    """Shares one in-memory graph between calls and records how the database was opened."""

    def __init__(self, ontology, driver, log):
        self.ontology, self._driver, self._log = ontology, driver, log
        self.read_only = False

    @property
    def engine(self):
        self._log.append(("open", self.read_only))
        return OntologyEngine(self.ontology, self._driver)

    def close(self):
        self._log.append(("close", self.read_only))


@pytest.fixture
def log():
    return []


@pytest.fixture
def server(ontology, log):
    driver = InMemoryDriver()
    return McpServer(lambda: FakeSession(ontology, driver, log))


def send(server, message):
    raw = message if isinstance(message, bytes) else json.dumps(message).encode()
    reply = server.handle_line(raw)
    if reply is None:
        return None
    assert reply.endswith(b"\n") and reply.count(b"\n") == 1  # one message per line
    return json.loads(reply)


def request(method, params=None, id=1):
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}}


def modern(method, params=None):
    return request(method, {**(params or {}), "_meta": MODERN})


def call(server, tool, arguments=None):
    result = send(server, modern("tools/call", {"name": tool, "arguments": arguments or {}}))["result"]
    return result["isError"], json.loads(result["content"][0]["text"])


# ---------------------------------------------------------------- versions


@pytest.mark.parametrize("asked, answered", [
    *((v, v) for v in LEGACY_VERSIONS), ("1999-01-01", LEGACY_VERSIONS[0]), ("2026-07-28", LEGACY_VERSIONS[0]),
])
def test_initialize_negotiates_the_version(server, asked, answered):
    result = send(server, request("initialize", {"protocolVersion": asked, "capabilities": {}}))["result"]
    assert result["protocolVersion"] == answered
    assert result["capabilities"] == {"tools": {}}
    assert result["serverInfo"]["name"] == "workgraph-memory"
    assert "describe_ontology" in result["instructions"] and "WorkItem" in result["instructions"]
    assert send(server, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert send(server, request("ping"))["result"] == {}
    listed = send(server, request("tools/list"))["result"]
    assert [t["name"] for t in listed["tools"]] == list(TOOLS)
    assert "resultType" not in listed
    assert send(server, request("server/discover"))["error"]["code"] == -32601


def test_modern_requests_need_no_handshake(server):
    found = send(server, modern("server/discover"))["result"]
    assert found["resultType"] == "complete" and "2026-07-28" in found["supportedVersions"]
    assert found["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "workgraph-memory"
    assert "describe_ontology" in found["instructions"]
    listed = send(server, modern("tools/list"))["result"]
    assert listed["ttlMs"] >= 0 and listed["cacheScope"] == "private" and listed["resultType"] == "complete"
    assert send(server, modern("ping"))["error"]["code"] == -32601  # removed from this revision


def test_modern_metadata_is_checked(server):
    unknown = {**MODERN, "io.modelcontextprotocol/protocolVersion": "1900-01-01"}
    error = send(server, request("tools/list", {"_meta": unknown}))["error"]
    assert error["code"] == -32022 and error["data"]["requested"] == "1900-01-01"
    assert "2026-07-28" in error["data"]["supported"]
    partial = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    assert send(server, request("tools/list", {"_meta": partial}))["error"]["code"] == -32602
    assert send(server, request("tools/list"))["error"]["code"] == -32602  # neither metadata nor a handshake


# ---------------------------------------------------------------- bad input


@pytest.mark.parametrize("raw, code, has_id", [
    (b"{not json", -32700, False),
    (b"\xff\xfe", -32700, False),
    (b"[" * 100_000, -32700, False),
    (b"[]", -32600, False),
    (b"42", -32600, False),
    (b'{"id": 1, "method": "ping"}', -32600, True),
    (b'{"jsonrpc": "2.0", "id": 1}', -32600, True),
    (b'{"jsonrpc": "2.0", "id": null, "method": "ping"}', -32600, False),
    (b'{"jsonrpc": "2.0", "id": true, "method": "ping"}', -32600, False),
    (b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]}', -32602, True),
    (b'{"jsonrpc": "2.0", "id": 1, "method": "nope"}', -32601, True),
    (b'{"jsonrpc": "2.0", "id": 1, "method": "initialize"}', -32602, True),
])
def test_bad_requests_get_an_error_and_the_server_goes_on(server, raw, code, has_id):
    reply = send(server, raw)
    assert reply["error"]["code"] == code and ("id" in reply) == has_id
    assert send(server, request("ping", id="next")) == {"jsonrpc": "2.0", "id": "next", "result": {}}


@pytest.mark.parametrize("message", [
    {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}},
    {"jsonrpc": "2.0", "method": "tools/call", "params": {"name": "nope"}},
    {"jsonrpc": "2.0", "id": 5, "result": {}},
])
def test_notifications_and_responses_are_never_answered(server, message):
    assert send(server, message) is None


def test_batch_of_the_2025_03_26_protocol(server):
    batch = [request("ping", id=1), {"jsonrpc": "2.0", "method": "notifications/initialized"}, request("ping", id=2)]
    assert [r["id"] for r in send(server, batch)] == [1, 2]


def test_unexpected_failures_are_contained(server, monkeypatch, capsys):
    monkeypatch.setattr(mcp_server, "list_tools", lambda: 1 / 0)
    assert send(server, modern("tools/list"))["error"]["code"] == -32603
    captured = capsys.readouterr()
    assert captured.out == "" and "ZeroDivisionError" in captured.err


# ---------------------------------------------------------------- tools


def test_schemas_follow_the_registry():
    listed = {t["name"]: t for t in list_tools()}
    assert list(listed) == list(TOOLS)
    schema = listed["link_entities"]["inputSchema"]
    assert schema["required"] == ["from_id", "relation_type", "to_id"]
    assert schema["properties"]["from_id"]["type"] == "string"
    assert schema["properties"]["properties"]["type"] == "object"
    recall = listed["recall_context"]["inputSchema"]
    assert recall["properties"]["limit"]["type"] == "integer"
    assert recall["properties"]["include_archived"]["type"] == "boolean"
    assert "required" not in listed["validate_memory"]["inputSchema"]


def test_read_only_hints():
    hints = {t["name"]: t["annotations"]["readOnlyHint"] for t in list_tools()}
    assert all(hints[n] for n in ("describe_ontology", "query_graph", "validate_memory", "recall_context", "get_context"))
    assert not any(hints[n] for n in ("remember_entity", "link_entities", "unlink_entities"))


def test_an_argument_of_unknown_type_accepts_any_value(server, monkeypatch):
    tool = Tool("later", "Added later", {"id": "Node id", "value": "New value"}, lambda e, a: {"got": a["value"]})
    monkeypatch.setitem(TOOLS, "later", tool)
    assert "type" not in input_schema(tool)["properties"]["value"]
    for value in (None, 3, "x", ["a"]):
        assert call(server, "later", {"id": "n", "value": value}) == (False, {"status": "success", "got": value})


def test_tool_calls_return_the_envelope(server):
    failed, ok = call(server, "remember_entity", {
        "entity_type": "Project", "properties": {"id": "p", "title": "Café\nbar", "summary": "S"},
    })
    assert not failed and ok["status"] == "success" and ok["node"]["title"] == "Café\nbar"
    failed, bad = call(server, "remember_entity", {"entity_type": "Project", "properties": {"id": "q"}})
    assert failed and bad["error"] == "validation_error" and "`title` is required" in bad["issues"]


@pytest.mark.parametrize("arguments, issue", [
    ({}, "`id` is required"),
    ({"id": 7}, "`id` must be of type string"),
    ({"id": "p", "depth": "two"}, "`depth` must be of type integer"),
    ({"id": "p", "depth": True}, "`depth` must be of type integer"),
    ({"id": "p", "deep": 1}, "unknown argument `deep`; allowed: id, depth"),
])
def test_wrong_arguments_are_a_tool_error(server, log, arguments, issue):
    failed, envelope = call(server, "get_entity", arguments)
    assert failed and envelope["error"] == "validation_error" and envelope["issues"] == [issue]
    assert log == []  # rejected before the database is opened


def test_null_for_an_optional_argument_means_absent(server):
    assert call(server, "recall_context", {"entity_type": "Project", "filters": None, "limit": None}) == (
        False, {"status": "success", "data": []}
    )


def test_unknown_tool_and_malformed_call_are_protocol_errors(server):
    for params in ({"name": "nope"}, {}, {"name": ["x"]}, {"name": "get_entity", "arguments": [1]}):
        assert send(server, modern("tools/call", params))["error"]["code"] == -32602


def test_database_is_closed_after_every_call(server, log, monkeypatch):
    call(server, "recall_context", {"entity_type": "Project"})
    call(server, "validate_memory")
    call(server, "get_entity", {"id": "missing"})
    assert log == [("open", False), ("close", False), ("open", True), ("close", True), ("open", False), ("close", False)]
    log.clear()
    boom = Tool("boom", "Fails", {}, lambda e, a: 1 / 0)
    monkeypatch.setitem(TOOLS, "boom", boom)
    failed, envelope = call(server, "boom")
    assert failed and envelope["error"] == "internal_error" and log[-1][0] == "close"


def test_ontology_guide_does_not_need_the_database(ontology):
    class NoDatabase(FakeSession):
        @property
        def engine(self):
            raise DatabaseBusyError("locked")

    server = McpServer(lambda: NoDatabase(ontology, None, []))
    failed, everything = call(server, "describe_ontology")
    assert not failed and everything["ontology"] == "workgraph" and "### WorkItem" in everything["guide"]
    failed, one = call(server, "describe_ontology", {"entity_type": "goal"})
    assert not failed and "### Goal" in one["guide"] and "### WorkItem" not in one["guide"]
    assert call(server, "describe_ontology", {"entity_type": "Nope"})[0] is True
    failed, busy = call(server, "validate_memory")
    assert failed and busy["error"] == "database_busy"
