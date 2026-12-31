"""`memory-engine` / `mem` command line. Every command prints one JSON envelope
(`{"status": "success" | "error", ...}`) except `describe --format md` and `export` without --out, which print
the document itself, and `mcp`, which speaks the MCP protocol.
Exit codes: 0 success, 1 rejected request (including command line mistakes), 2 the database or remote is unreachable,
busy or failing, or memory-engine itself failed: changing the request will not help."""

from __future__ import annotations

import copy
import functools
import json
import logging
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

import click

from .config import BACKENDS, DIST_NAME, Settings, data_dir, graph_exists, resolve_ontology
from .core.engine import OntologyEngine
from .core.errors import DatabaseError, MemoryEngineError, RemoteUnavailableError
from .core.guide import describe_json, render_markdown
from .core.identity import identity_of
from .core.jsonio import write_atomic
from .core.parser import Ontology, load_ontology
from .core.project import load_project
from .core.skill import build_project_skill, build_skill, skill_name
from .core.transfer import create_snapshot, dump_snapshot, import_snapshot, parse_snapshot, validate_snapshot
from .database import GraphDriver, open_driver
from .installer import main as install_command
from .remote import DEFAULT_TIMEOUT, URL_VARIABLE, Remote, push
from .project_update import find_project, update_project
from .tools import TOOLS, error_envelope, exception_envelope, unknown_tool


class Runtime:
    """Loads the ontology and opens the database only when a command needs them."""

    def __init__(
        self,
        ontology_path: str | None,
        db_path: str | None = None,
        backend: str | None = None,
        project: str | None = None,
    ):
        self.settings = Settings.from_env(ontology_path, db_path=db_path, backend=backend, project=project)
        self._ontology: Ontology | None = None
        self._driver: GraphDriver | None = None
        self.read_only = False  # set by commands that only read (query_graph); the database is opened that way

    @property
    def ontology(self) -> Ontology:
        if self._ontology is None:
            if self.settings.project_path is not None:
                self._ontology = load_project(self.settings.project_path)
            else:
                self._ontology = load_ontology(self.settings.ontology_path)
        return self._ontology

    @property
    def engine(self) -> OntologyEngine:
        if self._driver is None:
            self._driver = open_driver(self.settings, self.ontology, read_only=self.read_only)
        return OntologyEngine(self.ontology, self._driver, actor=self.settings.actor)

    def fresh(self) -> Runtime:
        """Same settings, nothing loaded or open: the MCP server uses one per tool call."""
        new = copy.copy(self)
        new._ontology = new._driver = None
        return new

    def close(self) -> None:
        if self._driver is not None:
            self._driver.close()
            self._driver = None


def _json_default(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def _print(payload: dict[str, Any], err: bool = False) -> None:
    text = json.dumps(payload, indent=2, ensure_ascii=False, default=_json_default)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:  # an error message quoting text that is not valid Unicode
        text = json.dumps(payload, indent=2, default=_json_default)
    click.echo(text, err=err)


def _emit(payload: dict[str, Any], code: int = 0) -> None:
    _print(payload)
    if code:
        click.get_current_context().exit(code)


def _command(fn):
    """Run a command body and turn its result or error into the JSON envelope."""

    @functools.wraps(fn)
    @click.pass_obj
    def wrapper(rt: Runtime, *args: Any, **kwargs: Any) -> None:
        try:
            result = fn(rt, *args, **kwargs)
        except (DatabaseError, RemoteUnavailableError) as exc:  # unavailable, busy (locked file) or failing
            _emit(exception_envelope(exc), 2)
        except MemoryEngineError as exc:
            _emit(exception_envelope(exc), 1)
        else:
            if result is not None:
                _emit({"status": "success", **result})

    return wrapper


class EnvelopeGroup(click.Group):
    """Top-level group that reports command line mistakes and unexpected failures as the JSON envelope.
    `install` talks to a person, so its errors stay plain text."""

    running: str | None = None

    def resolve_command(self, ctx: click.Context, args: list[str]):
        resolved = super().resolve_command(ctx, args)
        self.running = resolved[0]
        return resolved

    def main(self, *args: Any, standalone_mode: bool = True, **kwargs: Any) -> Any:
        if not standalone_mode:
            return super().main(*args, standalone_mode=False, **kwargs)
        self.running = None
        try:
            code = super().main(*args, standalone_mode=False, **kwargs)
        except click.ClickException as exc:
            if self.running == "install" or type(exc).__name__ == "NoArgsIsHelpError":  # bare `mem`: show the help
                exc.show()
                sys.exit(exc.exit_code)
            envelope = error_envelope("usage_error", exc.format_message())
            if (ctx := getattr(exc, "ctx", None)) is not None:
                envelope["usage"] = " ".join(ctx.get_usage().split()).removeprefix("Usage: ")
                envelope["help"] = f"{ctx.command_path} --help"
            _print(envelope, err=self.running == "mcp")  # its stdout carries protocol messages only
            code = 1
        except click.Abort:
            click.echo("Aborted!", err=True)
            code = 1
        except Exception as exc:  # noqa: BLE001 - a bug is reported as one, never as a traceback
            _print(exception_envelope(exc), err=self.running == "mcp")
            code = 2
        sys.exit(code if isinstance(code, int) else 0)


def _parse_value(key: str, raw: str) -> Any:
    """JSON for a value that starts with `[` or `{` or is `null`; anything else is text, cast by the engine."""
    if raw.strip().startswith(("[", "{")) or raw.strip() == "null":
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise click.UsageError(
                f"{key}: a value starting with [ or {{ is read as JSON, and this is not valid JSON ({exc}). "
                "For plain text use -j with a JSON object, or `mem set --text`"
            ) from None
    return raw


def _parse_pairs(pairs: tuple[str, ...]) -> dict[str, Any]:
    """`key=value` pairs; JSON values for `[`/`{`/`null`, repeated keys collect into a list."""
    result: dict[str, Any] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key.strip():
            raise click.UsageError(f"expected key=value, got {pair!r}")
        key = key.strip()
        value = _parse_value(key, raw)
        if key in result:
            existing = result[key]
            result[key] = (existing if isinstance(existing, list) else [existing]) + [value]
        else:
            result[key] = value
    return result


def _parse_json(raw: str | None) -> dict[str, Any]:
    if raw is None:
        return {}
    if raw == "-":
        raw = sys.stdin.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise click.UsageError(f"the payload is not valid JSON: {exc}. Put it in single quotes, or pass - to read stdin") from None
    if not isinstance(data, dict):
        raise click.UsageError('the payload must be a JSON object such as {"title": "..."}')
    return data


def _run(rt: Runtime, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return TOOLS[tool].run(rt.engine, args)


@click.group(cls=EnvelopeGroup, context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--ontology",
    help="LinkML ontology file or bundled ontology name (default: $MEMORY_ONTOLOGY or `workgraph`).",
)
@click.option(
    "--project",
    help="Project manifest (work + domain ontologies in one graph); default: $MEMORY_PROJECT. Excludes --ontology.",
)
@click.option(
    "--db",
    "db_path",
    type=click.Path(),
    help="Ladybug file or JSON graph folder (default: $MEMORY_DB_PATH, else <data dir>/<name>.lbdb or .graph).",
)
@click.option(
    "--backend",
    type=click.Choice(BACKENDS),
    help="Graph backend (default: $MEMORY_BACKEND, the manifest's `backend`, or ladybug).",
)
@click.version_option(package_name=DIST_NAME)
@click.pass_context
def main(
    ctx: click.Context, ontology: str | None, project: str | None, db_path: str | None, backend: str | None
) -> None:
    """Ontology-governed graph memory for coding agents."""
    if ctx.invoked_subcommand == "install":  # sets a memory up, so it must not need a working one
        return
    if ctx.invoked_subcommand == "project":  # works on an installed project, not on the pinned copy in its skill
        if ontology or project or db_path or backend:
            raise click.UsageError("`project` commands take --dir FOLDER instead of the global options")
        return
    logging.getLogger("neo4j").setLevel(logging.ERROR)  # keep stderr clean; errors go in the envelope
    try:
        rt = Runtime(ontology, db_path, backend, project)
    except ValueError as exc:  # e.g. an unknown MEMORY_BACKEND or --ontology with --project
        _print(error_envelope("configuration_error", str(exc)), err=ctx.invoked_subcommand == "mcp")
        ctx.exit(2)
    except MemoryEngineError as exc:  # e.g. an unknown ontology name
        _print(exception_envelope(exc), err=ctx.invoked_subcommand == "mcp")
        ctx.exit(1)
    ctx.obj = rt
    ctx.call_on_close(rt.close)


@main.command()
@_command
def init(rt: Runtime) -> dict[str, Any]:
    """Create this ontology's database: tables (Ladybug), a folder (JSON) or constraints and indexes
    (Neo4j), and the identity stamp. Idempotent; writes no items and keeps existing ones."""
    location: dict[str, Any] = {}
    if rt.settings.backend != "neo4j":  # a server has no file to report
        path = rt.settings.graph_path(rt.ontology.name)
        location = {"path": path, "created": path != ":memory:" and not graph_exists(path, rt.settings.backend)}
    return {"backend": rt.settings.backend, **location, **rt.engine.init()}


@main.command()
@click.option("--class", "class_name", help="Describe a single class.")
@click.option("--format", "fmt", type=click.Choice(["md", "json"]), default="md", show_default=True)
@_command
def describe(rt: Runtime, class_name: str | None, fmt: str) -> dict[str, Any] | None:
    """Explain the ontology: classes, slots, edges, allowed values and rules."""
    if fmt == "json":
        return describe_json(rt.ontology, class_name)
    click.echo(render_markdown(rt.ontology, class_name), nl=False)
    return None


@main.command()
@click.argument("class_name", metavar="CLASS")
@click.option("--json", "-j", "raw_json", help="Payload as a JSON object, or - to read stdin.")
@click.option("--prop", "-p", "pairs", multiple=True, help="key=value; repeat a key for a list. Overrides --json.")
@_command
def remember(rt: Runtime, class_name: str, raw_json: str | None, pairs: tuple[str, ...]) -> dict[str, Any]:
    """Create or update a node (upsert by id) with its properties and edges.

    An update needs only the id and what changes: remember WorkItem -p id=task-login -p title="New title".
    To change one property without naming the class, use `set`."""
    payload = {**_parse_json(raw_json), **_parse_pairs(pairs)}
    return _run(rt, "remember_entity", {"entity_type": class_name, "properties": payload})


# unknown options are ignored so that a value like -5 is a value
@main.command("set", context_settings={"ignore_unknown_options": True})
@click.argument("node_id", metavar="ID")
@click.argument("field")
@click.argument("value")
@click.option("--text", "literal", is_flag=True, help="Take VALUE as plain text, even if it looks like JSON or null.")
@_command
def set_cmd(rt: Runtime, node_id: str, field: str, value: str, literal: bool) -> dict[str, Any]:
    """Change one property of a node: set ID FIELD VALUE. The rest of the node is kept.

    VALUE null clears an optional property; a list is JSON. Edges are changed with `link` and `unlink`."""
    parsed = value if literal else _parse_value(field, value)
    return _run(rt, "update_field", {"id": node_id, "field": field, "value": parsed})


@main.command()
@click.argument("from_id")
@click.argument("slot")
@click.argument("to_id")
@click.option("--prop", "-p", "pairs", multiple=True, help="Edge property key=value, e.g. role=admin.")
@_command
def link(rt: Runtime, from_id: str, slot: str, to_id: str, pairs: tuple[str, ...]) -> dict[str, Any]:
    """Add an edge FROM_ID -[SLOT]-> TO_ID."""
    args = {"from_id": from_id, "relation_type": slot, "to_id": to_id, "properties": _parse_pairs(pairs)}
    return _run(rt, "link_entities", args)


@main.command()
@click.argument("from_id")
@click.argument("slot")
@click.argument("to_id")
@_command
def unlink(rt: Runtime, from_id: str, slot: str, to_id: str) -> dict[str, Any]:
    """Remove the edge FROM_ID -[SLOT]-> TO_ID."""
    return _run(rt, "unlink_entities", {"from_id": from_id, "relation_type": slot, "to_id": to_id})


@main.command()
@click.argument("class_name", metavar="CLASS")
@click.option("--where", "-w", "pairs", multiple=True, help="Filter slot=value (edge slots match a target id).")
@click.option("--limit", default=25, show_default=True)
@click.option("--include-archived", is_flag=True)
@_command
def recall(rt: Runtime, class_name: str, pairs: tuple[str, ...], limit: int, include_archived: bool) -> dict[str, Any]:
    """List nodes of a class."""
    args = {"entity_type": class_name, "filters": _parse_pairs(pairs), "limit": limit, "include_archived": include_archived}
    return _run(rt, "recall_context", args)


@main.command()
@click.argument("text")
@click.option("--class", "class_name", help="Restrict to a class.")
@click.option("--limit", default=25, show_default=True)
@click.option("--include-archived", is_flag=True)
@_command
def search(rt: Runtime, text: str, class_name: str | None, limit: int, include_archived: bool) -> dict[str, Any]:
    """Find nodes whose id or text properties contain TEXT."""
    args = {"text": text, "entity_type": class_name, "limit": limit, "include_archived": include_archived}
    return _run(rt, "search_memory", args)


@main.command()
@click.argument("node_id", metavar="ID")
@click.option("--depth", default=1, show_default=True, type=click.IntRange(0, 3))
@_command
def get(rt: Runtime, node_id: str, depth: int) -> dict[str, Any]:
    """Show a node and its neighbourhood."""
    return _run(rt, "get_entity", {"id": node_id, "depth": depth})


@main.command()
@click.argument("node_id", metavar="ID")
@click.option("--include-archived", is_flag=True)
@_command
def context(rt: Runtime, node_id: str, include_archived: bool) -> dict[str, Any]:
    """Everything to know before working on a node."""
    return _run(rt, "get_context", {"id": node_id, "include_archived": include_archived})


@main.command()
@_command
def validate(rt: Runtime) -> dict[str, Any]:
    """Check the whole graph against the ontology."""
    return _run(rt, "validate_memory", {})


@main.command()
@click.argument("tool")
@click.argument("arguments", required=False)
@_command
def call(rt: Runtime, tool: str, arguments: str | None) -> dict[str, Any] | None:
    """Invoke a tool by name (see `tools`) with a JSON ARGUMENTS object (or - for stdin)."""
    if tool not in TOOLS:
        return _emit(unknown_tool(tool), 1)
    rt.read_only = TOOLS[tool].read_only
    if not TOOLS[tool].needs_db:
        return TOOLS[tool].run(OntologyEngine(rt.ontology, None), _parse_json(arguments))
    return _run(rt, tool, _parse_json(arguments))


@main.command("query")
@click.argument("cypher")
@click.option("--param", "params", multiple=True, help="name=value, referenced as $name (JSON values allowed).")
@click.option("--limit", default=200, show_default=True, type=int, help="Maximum rows, 1-1000.")
@_command
def query_cmd(rt: Runtime, cypher: str, params: tuple[str, ...], limit: int) -> dict[str, Any]:
    """Run a read-only Cypher query on the configured backend. Writes are refused by the database."""
    rt.read_only = True
    return rt.engine.query(cypher, _parse_pairs(params), limit)


@main.command("db-path")
@_command
def db_path_cmd(rt: Runtime) -> dict[str, Any]:
    """Show the database file or folder this ontology uses (and the Ladybug version), without opening it."""
    from importlib.metadata import PackageNotFoundError, version

    path = rt.settings.graph_path(rt.ontology.name)
    try:
        ladybug_version = version("ladybug")
    except PackageNotFoundError:
        ladybug_version = None
    return {
        "ontology": rt.ontology.name,
        "backend": rt.settings.backend,
        "path": path,
        "exists": graph_exists(path, rt.settings.backend),
        "ladybug_version": ladybug_version,
        "identity": identity_of(rt.ontology),  # what this ontology stamps; the stored stamp is checked on open
    }


@main.command("export")
@click.option("--format", "fmt", type=click.Choice(["jsonl"]), default="jsonl", show_default=True)
@click.option("--out", type=click.Path(dir_okay=False), help="Write to this file instead of stdout.")
@_command
def export_cmd(rt: Runtime, fmt: str, out: str | None) -> dict[str, Any] | None:
    """Export the whole graph as a portable snapshot. Without --out the snapshot itself goes to stdout."""
    rt.read_only = True
    snapshot = create_snapshot(rt.engine.db, rt.ontology)
    data = dump_snapshot(snapshot).encode("utf-8")
    if out is None:
        sys.stdout.buffer.write(data)  # exact bytes: no newline translation, no envelope
        return None
    try:
        write_atomic(Path(out).absolute(), data)
    except OSError as exc:
        raise MemoryEngineError(f"Cannot write {out}: {exc}") from exc
    return {"path": str(Path(out).absolute()), "format": fmt, "identity": snapshot.identity, **snapshot.counts}


@main.command("import")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, allow_dash=True), metavar="FILE")
@click.option("--merge", is_flag=True, help="Allow a graph that has nodes: same ids are replaced, others are kept.")
@_command
def import_cmd(rt: Runtime, file: str, merge: bool) -> dict[str, Any]:
    """Import a snapshot made by `export` (- reads stdin). It is checked completely before anything is written."""
    try:
        data = sys.stdin.buffer.read() if file == "-" else Path(file).read_bytes()
    except OSError as exc:
        raise MemoryEngineError(f"Cannot read {file}: {exc}") from exc
    snapshot = parse_snapshot(data)
    validate_snapshot(snapshot, rt.ontology)  # before rt.engine, which creates a missing database
    return import_snapshot(rt.engine.db, rt.ontology, snapshot, merge=merge)


@main.command("push")
@click.option("--remote", "url", metavar="URL", help=f"URL of the remote project (default: ${URL_VARIABLE}).")
@click.option("--merge", is_flag=True, help="Allow a remote that has nodes: same ids are replaced, others are kept.")
@click.option("--dry-run", is_flag=True, help="Check everything and show what would be sent; upload nothing.")
@click.option("--timeout", default=DEFAULT_TIMEOUT, show_default=True, type=click.FloatRange(0.1, 3600),
              help="Seconds to wait for each answer.")
@_command
def push_cmd(rt: Runtime, url: str | None, merge: bool, dry_run: bool, timeout: float) -> dict[str, Any]:
    """Copy the whole graph to a remote project. The local graph is only read and stays in use.

    Archived nodes and created_by/updated_by are sent too. The access token is read from $MEMORY_REMOTE_TOKEN."""
    try:
        remote = Remote.from_env(url, timeout)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from None
    rt.read_only = True
    snapshot = create_snapshot(rt.engine.db, rt.ontology)
    rt.close()  # do not hold the file lock while talking to the network
    return push(snapshot, rt.ontology, remote, merge=merge, dry_run=dry_run)


@main.group()
def skill() -> None:
    """Generate Agent Skills from ontologies."""


@skill.command("build")
@click.argument("ontology_ref", metavar="ONTOLOGY")
@click.option("--out", type=click.Path(file_okay=False), help="Skill directory (default: <data dir>/skills/<name>-memory).")
@_command
def skill_build(rt: Runtime, ontology_ref: str, out: str | None) -> dict[str, Any]:
    """Generate the skill (SKILL.md, references, scripts/mem) for ONTOLOGY, a file or bundled name."""
    source = resolve_ontology(ontology_ref)
    ontology = load_ontology(source)
    name = skill_name(ontology)
    path = build_skill(source, Path(out) if out else data_dir() / "skills" / name)
    return {"skill": name, "path": str(path), "ontology": ontology.name, "source": str(source.resolve())}


@skill.command("build-project")
@click.argument("manifest", type=click.Path(exists=True, dir_okay=False), metavar="MANIFEST")
@click.option("--out", type=click.Path(file_okay=False), help="Skill directory (default: <data dir>/skills/<name>-memory).")
@_command
def skill_build_project(rt: Runtime, manifest: str, out: str | None) -> dict[str, Any]:
    """Generate one skill for a project: MANIFEST names the work and domain ontologies."""
    ontology = load_project(manifest)
    name = skill_name(ontology)
    path = build_project_skill(manifest, Path(out) if out else data_dir() / "skills" / name)
    return {
        "skill": name,
        "path": str(path),
        "ontology": ontology.name,
        "project": True,
        "source": str(Path(manifest).resolve()),
    }


@main.group("project")
def project_group() -> None:
    """Manage a memory that was set up with `install`."""


@project_group.command("update")
@click.option("--dir", "folder", type=click.Path(file_okay=False), metavar="FOLDER",
              help="Project folder (default: the project of this skill, else the current folder or one above it).")
@click.option("--work", metavar="ONTOLOGY", help="Use another file or bundled name for the work ontology.")
@click.option("--domain", metavar="ONTOLOGY", help="Add a domain, or use another file for the same domain.")
@click.option("--domain-prefix", metavar="PREFIX", help="Prefix for an added domain (default: dom).")
@click.option("--bridges", metavar="BRIDGES", help="Bridges between work and domain: file, bundled name, or none.")
@click.option("--dry-run", is_flag=True, help="Check and report; change nothing.")
@_command
def project_update(_: None, folder: str | None, dry_run: bool, **refs: str | None) -> dict[str, Any]:
    """Apply changed ontologies to an installed project and regenerate its skill and agent files.

    Without options it reads the ontology files named in the project's manifest again. Entries are always
    kept: a change that existing entries do not fit is refused, and everything stays as it was."""
    return update_project(find_project(folder), dry_run=dry_run, **refs)


@main.command()
@click.pass_obj
def mcp(rt: Runtime) -> None:
    """Serve the agent tools to an MCP client over stdio, until the client disconnects."""
    from .mcp_server import run

    if rt.settings.db_path == ":memory:":
        raise click.UsageError("`mcp` opens the database for each call, so it needs a database file, not :memory:")
    run(rt.fresh)


@main.command()
def tools() -> None:
    """List tools and their arguments as JSON (for agent frameworks)."""
    _emit({
        "status": "success",
        "tools": [{"name": t.name, "description": t.description, "params": t.params} for t in TOOLS.values()],
    })


main.add_command(install_command, "install")


if __name__ == "__main__":
    main()
