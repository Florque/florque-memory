"""`mem mcp`: the agent tools as a local MCP server (JSON-RPC 2.0 over stdio, one message per line).

Only the part of the protocol that a tools-only server needs, so there is no runtime dependency. Both
protocol eras are served (https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning):

- 2026-07-28: stateless, every request carries its protocol version and client capabilities in `_meta`;
- 2025-11-25 and earlier: an `initialize` handshake first.

A Ladybug file can be open in one process at a time, so the database is opened for each tool call and
closed right after it: an idle server never blocks `mem` in a shell or another agent.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from collections.abc import Callable, Mapping
from typing import Any, BinaryIO, Protocol

from . import __version__
from .core.engine import OntologyEngine
from .core.errors import MemoryEngineError
from .core.guide import supports_archiving
from .core.parser import Ontology
from .core.skill import skill_name
from .tools import TOOLS, Tool, error_envelope, handle_agent_call

MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # newest first

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNSUPPORTED_VERSION = -32022

_META = "io.modelcontextprotocol/"
LIST_TTL_MS = 300_000  # the tool list only changes with an upgrade, which restarts the server

# JSON type by argument name. The registry describes arguments in words only; an argument missing here is
# listed without a type, so a new tool works (and accepts any JSON value) before it is added.
PARAM_TYPES = {
    **dict.fromkeys(("id", "from_id", "to_id", "entity_type", "relation_type", "text", "cypher"), "string"),
    **dict.fromkeys(("properties", "filters", "params"), "object"),
    **dict.fromkeys(("limit", "depth"), "integer"),
    "include_archived": "boolean",
}
_PYTHON_TYPES = {"string": str, "object": dict, "integer": int, "boolean": bool}


class Session(Protocol):
    """What one tool call needs; `cli.Runtime` provides it."""

    read_only: bool

    @property
    def ontology(self) -> Ontology: ...

    @property
    def engine(self) -> OntologyEngine: ...

    def close(self) -> None: ...


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


# ---------------------------------------------------------------- tools


def _params(tool: Tool) -> dict[str, tuple[str, bool]]:
    """argument name -> (description, required)"""
    return {name.removesuffix("?"): (text, not name.endswith("?")) for name, text in tool.params.items()}


def input_schema(tool: Tool) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    for name, (text, _) in _params(tool).items():
        properties[name] = {"description": text}
        if name in PARAM_TYPES:
            properties[name] = {"type": PARAM_TYPES[name], **properties[name]}
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    required = [name for name, (_, needed) in _params(tool).items() if needed]
    if required:
        schema["required"] = required
    return schema


def list_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": input_schema(tool),
            "annotations": {"readOnlyHint": tool.read_only or tool.reads_only, "openWorldHint": False},
        }
        for tool in TOOLS.values()
    ]


def _check_arguments(tool: Tool, arguments: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The arguments to run with, and every way they break the schema."""
    params = _params(tool)
    clean: dict[str, Any] = {}
    issues = [f"`{name}` is required" for name, (_, needed) in params.items() if needed and name not in arguments]
    for name, value in arguments.items():
        if name not in params:
            issues.append(f"unknown argument `{name}`; allowed: {', '.join(params) or 'none'}")
            continue
        kind = PARAM_TYPES.get(name)
        if kind and value is None and not params[name][1]:
            continue  # some clients send null for every optional argument they leave out
        if kind and (not isinstance(value, _PYTHON_TYPES[kind]) or (kind == "integer" and isinstance(value, bool))):
            issues.append(f"`{name}` must be of type {kind}")
            continue
        clean[name] = value
    return clean, issues


def _json_default(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def instructions(ontology: Ontology) -> str:
    classes = ", ".join(c.name for c in ontology.concrete_classes())
    text = (
        f"Persistent memory for this project: a graph governed by the `{ontology.name}` ontology "
        f"({ontology.title}). It keeps what earlier sessions and other agents recorded. Classes: {classes}.\n"
        "1. Call `describe_ontology` once before anything else, and use only the classes, slots and values it "
        "lists. Writes that break the ontology are rejected with the reasons in `issues`, and nothing is saved.\n"
        "2. Before starting work, look up what is known: `search_memory` or `recall_context`, then `get_context` "
        "on the item you work on.\n"
        "3. Record results with `remember_entity`. Pass the `id` of an existing node to update it instead of "
        "creating a duplicate.\n"
        "If a call returns `database_busy`, another process is using the database: retry after a few seconds."
    )
    if supports_archiving(ontology):
        text += " Archived nodes are hidden unless `include_archived` is true."
    return text


# ---------------------------------------------------------------- protocol


class McpServer:
    def __init__(self, new_session: Callable[[], Session]):
        self._new_session = new_session  # a fresh one per call: also picks up an edited ontology
        self._name: str | None = None
        self._handshake = False  # an `initialize` request selects the legacy protocol for this process

    def handle_line(self, line: bytes) -> bytes | None:
        """The reply to one line of input, or None when nothing may be sent. Never raises."""
        try:
            message = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            return _encode(_error(None, RpcError(PARSE_ERROR, f"Parse error: {exc}")))
        if isinstance(message, list) and message:  # batches exist in protocol 2025-03-26 only
            replies = [r for r in map(self._handle, message) if r is not None]
            return _encode(replies) if replies else None
        reply = self._handle(message)
        return None if reply is None else _encode(reply)

    def _handle(self, message: Any) -> dict[str, Any] | None:
        request_id = message.get("id") if isinstance(message, dict) else None
        if isinstance(request_id, bool) or not isinstance(request_id, (str, int)):
            request_id = None
        try:
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise RpcError(INVALID_REQUEST, "Invalid request: expected a JSON-RPC 2.0 object")
            if "method" not in message and ("result" in message or "error" in message):
                return None  # a response; this server sends no requests, so there is nothing to match it to
            if not isinstance(message.get("method"), str):
                raise RpcError(INVALID_REQUEST, "Invalid request: `method` must be a string")
            if "id" not in message:
                return None  # a notification: never answered, not even with an error
            if request_id is None:
                raise RpcError(INVALID_REQUEST, "Invalid request: `id` must be a string or an integer")
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(INVALID_PARAMS, "`params` must be an object")
            return {"jsonrpc": "2.0", "id": request_id, "result": self._dispatch(message["method"], params)}
        except RpcError as exc:
            return _error(request_id, exc)
        except Exception:  # noqa: BLE001 - one bad request must not end the server
            traceback.print_exc(file=sys.stderr)
            return _error(request_id, RpcError(INTERNAL_ERROR, "Internal error; see the server's stderr"))

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        meta = params.get("_meta")
        version = meta.get(_META + "protocolVersion") if isinstance(meta, dict) else None
        if version is None or (self._handshake and version in LEGACY_VERSIONS):
            return self._legacy(method, params)
        if version not in MODERN_VERSIONS:
            raise RpcError(
                UNSUPPORTED_VERSION,
                "Unsupported protocol version",
                {"supported": [*MODERN_VERSIONS, *LEGACY_VERSIONS], "requested": version},
            )
        if not isinstance(meta.get(_META + "clientCapabilities"), dict):
            raise RpcError(INVALID_PARAMS, f"`_meta` must contain `{_META}clientCapabilities`")
        return {"resultType": "complete", "_meta": {_META + "serverInfo": self._info()}, **self._modern(method, params)}

    def _modern(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        cache = {"ttlMs": LIST_TTL_MS, "cacheScope": "private"}
        if method == "server/discover":
            return {
                "supportedVersions": [*MODERN_VERSIONS, *LEGACY_VERSIONS],
                "capabilities": {"tools": {}},
                "instructions": self._instructions(),
                **cache,
            }
        if method == "tools/list":
            return {"tools": list_tools(), **cache}
        if method == "tools/call":
            return self._call(params)
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _legacy(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            requested = params.get("protocolVersion")
            if not isinstance(requested, str):
                raise RpcError(INVALID_PARAMS, "`protocolVersion` must be a string")
            self._handshake = True
            return {
                "protocolVersion": requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": self._info(),
                "instructions": self._instructions(),
            }
        if method == "ping":
            return {}
        if method not in ("tools/list", "tools/call", "server/discover"):
            raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")
        if not self._handshake:
            raise RpcError(
                INVALID_PARAMS, f"`_meta` must contain `{_META}protocolVersion`, or send `initialize` first"
            )
        if method == "tools/list":
            return {"tools": list_tools()}
        if method == "tools/call":
            return self._call(params)
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        name, arguments = params.get("name"), params.get("arguments")
        tool = TOOLS.get(name) if isinstance(name, str) else None
        if tool is None:
            raise RpcError(INVALID_PARAMS, f"Unknown tool: {name}", {"tools": list(TOOLS)})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "`arguments` must be an object")
        envelope = self._run(tool, arguments)
        text = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), default=_json_default)
        return {"content": [{"type": "text", "text": text}], "isError": envelope["status"] != "success"}

    def _run(self, tool: Tool, arguments: dict[str, Any]) -> dict[str, Any]:
        """The tool's JSON envelope. Every failure becomes one, so the model can read it and correct itself."""
        arguments, issues = _check_arguments(tool, arguments)
        if issues:
            return error_envelope("validation_error", f"Invalid arguments for `{tool.name}`", issues)
        session: Session | None = None
        try:
            session = self._new_session()
            session.read_only = tool.read_only
            engine = session.engine if tool.needs_db else OntologyEngine(session.ontology, None)
            return handle_agent_call(engine, tool.name, arguments)
        except MemoryEngineError as exc:  # the ontology is broken, or the database is busy or unusable
            return error_envelope(exc.code, exc.message, exc.issues)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc(file=sys.stderr)
            return error_envelope("internal_error", f"{type(exc).__name__}: {exc}")
        finally:
            if session is not None:
                session.close()

    def _ontology(self) -> Ontology | None:
        try:
            return self._new_session().ontology
        except Exception as exc:  # noqa: BLE001 - stay up: tool calls will report the same problem to the agent
            print(f"mem mcp: cannot load the ontology: {exc}", file=sys.stderr)
            return None

    def _info(self) -> dict[str, str]:
        if self._name is None and (ontology := self._ontology()):
            self._name = skill_name(ontology)
        return {"name": self._name or "memory-engine", "version": __version__}

    def _instructions(self) -> str:
        ontology = self._ontology()
        return instructions(ontology) if ontology else "Project memory. Its ontology does not load; ask the user to fix it."


def _error(request_id: str | int | None, exc: RpcError) -> dict[str, Any]:
    error: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.data is not None:
        error["data"] = exc.data
    # MCP does not allow a null id: it is left out when the request's id could not be read
    return {"jsonrpc": "2.0", **({} if request_id is None else {"id": request_id}), "error": error}


def _encode(message: Any) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n"  # ASCII: no raw newlines


def serve(server: McpServer, stdin: BinaryIO, stdout: BinaryIO) -> None:
    """Answer requests in order until the client closes stdin."""
    for line in iter(stdin.readline, b""):
        if not line.strip():
            continue
        reply = server.handle_line(line)
        if reply is not None:
            stdout.write(reply)
            stdout.flush()


def run(new_session: Callable[[], Session]) -> None:
    """Serve on this process's stdio. Anything else written to stdout, native code included, goes to stderr."""
    sys.stdout.flush()
    protocol = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    try:
        serve(McpServer(new_session), sys.stdin.buffer, protocol)
    except (KeyboardInterrupt, BrokenPipeError):
        pass  # the client is gone
    finally:
        try:
            protocol.close()
        except BrokenPipeError:
            pass
