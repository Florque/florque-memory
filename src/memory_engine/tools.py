"""Tool surface for agents. Each tool takes a JSON object of arguments and returns JSON-able data.

The CLI exposes these as subcommands; `handle_agent_call` is the generic entry point
for agent frameworks that call tools by name with JSON arguments.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .core.engine import OntologyEngine
from .core.errors import MemoryEngineError, ValidationError, did_you_mean
from .core.guide import render_markdown


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: dict[str, str]  # name -> description; a trailing "?" in the name marks it optional
    run: Callable[[OntologyEngine, Mapping[str, Any]], dict[str, Any]]
    read_only: bool = False  # runs on a read-only connection; the CLI opens the database that way
    reads_only: bool = False  # changes no item, but opens read-write so that a new database can be created
    needs_db: bool = True  # False: answered from the ontology alone, `engine.db` may be None


def _checked(tool: Tool) -> Tool:
    """The tool with its argument names checked first. An unknown argument is refused, not ignored: a
    dropped `filter` would return everything and look like a success."""
    required = [p for p in tool.params if not p.endswith("?")]
    known = [p.rstrip("?") for p in tool.params]
    inner = tool.run

    def run(engine: OntologyEngine, args: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(args, Mapping):
            raise ValidationError(f"The arguments of {tool.name} must be a JSON object with: {', '.join(known) or 'nothing'}")
        missing = [name for name in required if name not in args]
        unknown = [str(name) for name in args if name not in known]
        issues = [f"`{name}` is missing: {tool.params[name]}" for name in missing]
        issues += [
            f"`{name}` is not an argument of {tool.name}{did_you_mean(name, known)}; "
            f"arguments: {', '.join(tool.params) or 'none'}"
            for name in unknown
        ]
        if issues:
            headline = f"Missing argument `{missing[0]}`" if missing else f"Unknown argument `{unknown[0]}`"
            raise ValidationError(headline, issues)
        return inner(engine, args)

    return replace(tool, run=run)


TOOLS: dict[str, Tool] = {
    tool.name: _checked(tool)
    for tool in [
        Tool(
            "describe_ontology",
            "The guide to this memory: its classes, properties, edges, allowed values and rules. Read it before "
            "using the other tools.",
            {"entity_type?": "Describe only this class"},
            lambda e, a: {"ontology": e.ontology.name, "guide": render_markdown(e.ontology, a.get("entity_type"))},
            read_only=True,
            needs_db=False,
        ),
        Tool(
            "remember_entity",
            "Create or update a node, with its properties and outgoing edges, in one validated write. "
            "To update, pass `id` and only the slots that change; the others keep their values.",
            {
                "entity_type": "Ontology class",
                "properties": "Object of slot values, including `id` and edge slots as target ids",
            },
            lambda e, a: e.remember(a["entity_type"], a["properties"]),
        ),
        Tool(
            "update_field",
            "Change one property of an existing node, leaving everything else as it is. The class is not needed. "
            "Edges are changed with link_entities and unlink_entities instead.",
            {"id": "Node id", "field": "Property name, e.g. status", "value": "New value; null clears an optional property"},
            lambda e, a: e.update_field(a["id"], a["field"], a["value"]),
        ),
        Tool(
            "link_entities",
            "Add an edge between two existing nodes.",
            {
                "from_id": "Source node id",
                "relation_type": "Edge slot, e.g. depends_on",
                "to_id": "Target node id",
                "properties?": "Edge properties, e.g. {\"role\": \"admin\"}",
            },
            lambda e, a: e.link(a["from_id"], a["relation_type"], a["to_id"], a.get("properties")),
        ),
        Tool(
            "unlink_entities",
            "Remove an edge, unless the source node requires it.",
            {"from_id": "Source node id", "relation_type": "Edge slot", "to_id": "Target node id"},
            lambda e, a: e.unlink(a["from_id"], a["relation_type"], a["to_id"]),
        ),
        Tool(
            "recall_context",
            "List nodes of a class matching exact filters (property values, or edge slot -> target id).",
            {"entity_type": "Ontology class", "filters?": "{slot: value}", "limit?": "Default 25", "include_archived?": "bool"},
            lambda e, a: {
                "data": e.recall(
                    a["entity_type"], a.get("filters"), a.get("limit", 25), a.get("include_archived")
                )
            },
            reads_only=True,
        ),
        Tool(
            "search_memory",
            "Case-insensitive text search over ids and free-text properties.",
            {"text": "Search text", "entity_type?": "Restrict to a class", "limit?": "Default 25", "include_archived?": "bool"},
            lambda e, a: {
                "data": e.search(
                    a["text"], a.get("entity_type"), a.get("limit", 25), a.get("include_archived")
                )
            },
            reads_only=True,
        ),
        Tool(
            "get_entity",
            "A node with its neighbours up to `depth` hops.",
            {"id": "Node id", "depth?": "0-3, default 1"},
            lambda e, a: e.get(a["id"], a.get("depth")),
            reads_only=True,
        ),
        Tool(
            "get_context",
            "Everything to know before working on a node: ancestors, children, goals, owners, documents, signals.",
            {"id": "Node id", "include_archived?": "bool"},
            lambda e, a: e.context(a["id"], a.get("include_archived")),
            reads_only=True,
        ),
        Tool(
            "validate_memory",
            "Check the whole graph against the ontology.",
            {},
            lambda e, a: e.validate(),
            read_only=True,  # only reads: installs and checks must not rewrite the graph file
        ),
        Tool(
            "query_graph",
            "Read-only Cypher on this graph, in the configured backend's dialect. Writes are refused by the database. "
            "Use it for free-form analytics that the other tools cannot express.",
            {
                "cypher": "Cypher query, one statement, ending in RETURN",
                "params?": "Parameters referenced as $name, e.g. {\"status\": \"done\"}",
                "limit?": "Maximum rows, 1-1000, default 200",
            },
            lambda e, a: e.query(a["cypher"], a.get("params"), a.get("limit")),
            read_only=True,
        ),
    ]
}


def handle_agent_call(engine: OntologyEngine, tool_name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Run a tool and wrap the result in the `{"status": ...}` envelope agents expect. Never raises."""
    tool = TOOLS.get(tool_name)
    if tool is None:
        return unknown_tool(tool_name)
    try:
        return {"status": "success", **tool.run(engine, {} if arguments is None else arguments)}
    except Exception as exc:  # noqa: BLE001 - a bug must reach the agent as an envelope too
        return exception_envelope(exc)


def unknown_tool(name: str) -> dict[str, Any]:
    message = f"Unknown memory tool: {name}{did_you_mean(str(name), TOOLS)}"
    return {"status": "error", "error": "unknown_tool", "message": message, "tools": list(TOOLS)}


def error_envelope(
    code: str, message: str, issues: list[str] | None = None, detail: str | None = None
) -> dict[str, Any]:
    envelope: dict[str, Any] = {"status": "error", "error": code, "message": message}
    if issues:
        envelope["issues"] = issues
    if detail:
        envelope["detail"] = detail  # raw underlying error, for debugging
    return envelope


def exception_envelope(exc: Exception) -> dict[str, Any]:
    """The envelope for any exception. One that is not a MemoryEngineError is a bug here, and says so."""
    if isinstance(exc, MemoryEngineError):
        return error_envelope(exc.code, exc.message, exc.issues, exc.detail)
    frame = traceback.extract_tb(exc.__traceback__)[-1:]
    where = f" (at {Path(frame[0].filename).name}:{frame[0].lineno} in {frame[0].name})" if frame else ""
    return error_envelope(
        "internal_error",
        "memory-engine failed unexpectedly. This is a bug in memory-engine, not a problem with your request; "
        "report it with `detail`.",
        detail=f"{type(exc).__name__}: {exc}{where}",
    )
