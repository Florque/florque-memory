"""JSON (embedded, git-friendly) implementation of GraphDriver.

The graph is a folder that can be committed with the source code:

    <name>.graph/
      memory.json        format, version and the identity stamp
      nodes/<id>.json    one file per node: class, properties and outgoing edges
      .gitignore         ignores every dotfile here: the lock, temp files and staging folders
      .lock              held while a process has the graph open

One file per node, because git merges files independently: branches that add or edit different nodes never
touch the same file. Keys and edges are sorted and every property and edge is on its own line, so a change
shows up as the lines it changed. Branches that edit the same node conflict (at least on `updated_at`).

A normal write replaces exactly one file, atomically. The graph is loaded into memory on open. A file that
cannot be read (merge conflict, bad JSON, duplicate key) fails the open with an error naming the file:
nothing is skipped, because a skipped node would look deleted. An edge whose target file is gone does load;
`mem validate` reports it.

Locking matches Ladybug: one read-write process at a time, retried for `lock_timeout` seconds, then
DatabaseBusyError. Read-only opens share the lock, and only while loading.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import IO, Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from ..core.errors import (
    DatabaseBusyError,
    DatabaseError,
    DatabaseUnavailableError,
    MemoryEngineError,
    NotFoundError,
    QueryError,
    ValidationError,
)
from ..core.jsonio import decode_props, dumps, encode, loads, utc, write_atomic
from .base import Column, Edge, EdgeTargets, GraphSchema, Node

MEMORY = ":memory:"
FORMAT = "memory-engine-json"
FORMAT_VERSION = 1
META_FILE = "memory.json"
NODES_DIR = "nodes"

_SAFE_ID = re.compile(r"^[a-z0-9_][a-z0-9._-]{0,99}$")
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)")  # Windows device names
_CONFLICT = re.compile(r"^(<<<<<<< |>>>>>>> )", re.MULTILINE)


@dataclass
class _Record:
    cls: str
    props: dict[str, Any] = field(default_factory=dict)  # without the identifier
    edges: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)  # (rel, target id) -> props

    def copy(self) -> _Record:
        return _Record(self.cls, dict(self.props), {k: dict(v) for k, v in self.edges.items()})


def file_name(node_id: str) -> str:
    """A plain lowercase id is its own file name. Any other id gets a hash, so that ids differing only in
    case or in unsafe characters keep separate files on every file system."""
    if _SAFE_ID.match(node_id) and not _RESERVED.match(node_id):
        return f"{node_id}.json"
    readable = re.sub(r"[^a-z0-9]+", "-", node_id.lower()).strip("-")[:60] or "node"
    return f"{readable}~{hashlib.sha256(node_id.encode('utf-8', 'surrogatepass')).hexdigest()[:12]}.json"


def _object(items: Iterable[str], indent: str, brackets: str) -> str:
    lines = [f"{indent}  {item}" for item in items]
    return f"{brackets[0]}\n" + ",\n".join(lines) + f"\n{indent}{brackets[1]}" if lines else brackets


def _render(node_id: str, record: _Record) -> bytes:
    """The canonical text of a node file."""
    props = [f"{dumps(k)}: {dumps(encode(v))}" for k, v in sorted(record.props.items())]
    edges = [
        dumps({"rel": rel, "to": dst, "props": {k: encode(v) for k, v in sorted(p.items())}})
        for (rel, dst), p in sorted(record.edges.items())
    ]
    text = _object(
        [
            f'"id": {dumps(node_id)}',
            f'"class": {dumps(record.cls)}',
            f'"props": {_object(props, "  ", "{}")}',
            f'"edges": {_object(edges, "  ", "[]")}',
        ],
        "", "{}",
    )
    return (text + "\n").encode("utf-8")


def _read_json(path: Path) -> tuple[Any, bytes]:
    """Parsed content and raw bytes. Raises ValueError with a reason that fits after the file name."""
    data = path.read_bytes()
    text = data.decode("utf-8")
    try:
        return loads(text), data
    except ValueError as exc:
        if _CONFLICT.search(text):
            raise ValueError("has unresolved git merge conflicts; resolve them and try again") from None
        raise ValueError(f"is not valid JSON: {exc}") from None


def _parse_node(raw: Any, id_key: str) -> tuple[str, _Record]:
    if not isinstance(raw, dict) or set(raw) != {"id", "class", "props", "edges"}:
        raise ValueError("must be an object with exactly `id`, `class`, `props` and `edges`")
    node_id, cls, edges = raw["id"], raw["class"], raw["edges"]
    if not isinstance(node_id, str) or not node_id or not isinstance(cls, str) or not isinstance(edges, list):
        raise ValueError("needs text `id` and `class`, and a list of `edges`")
    record = _Record(cls, decode_props(raw["props"]))
    if id_key in record.props:
        raise ValueError(f"must not repeat `{id_key}` in `props`")
    for edge in edges:
        if (
            not isinstance(edge, dict)
            or set(edge) != {"rel", "to", "props"}
            or not isinstance(edge["rel"], str)
            or not isinstance(edge["to"], str)
        ):
            raise ValueError("has an edge that is not an object with exactly `rel`, `to` and `props`")
        key = (edge["rel"], edge["to"])
        if key in record.edges:
            raise ValueError(f"has the edge {key[0]} -> `{key[1]}` twice")
        record.edges[key] = decode_props(edge["props"])
    return node_id, record


def _text(value: Any) -> str:
    """How Ladybug writes a non-text value into a text column."""
    if isinstance(value, datetime):
        return str(utc(value).replace(tzinfo=None))
    return f"{value:f}" if isinstance(value, float) else str(value)


def _normal(value: Any, column: Column | None) -> Any:
    """The value as Ladybug would return it: UTC datetimes, lists, and the column's type where it can widen."""
    if isinstance(value, (list, tuple)):
        return [_normal(v, column) for v in value]
    if column is not None and column.type == "string" and isinstance(value, (bool, int, float, date)):
        return _text(value)
    if column is not None and column.type == "float" and type(value) is int:
        return float(value)
    return utc(value) if isinstance(value, datetime) else value


def _searchable(value: Any) -> str:
    return f"[{','.join(map(str, value))}]" if isinstance(value, list) else str(value)


def _try_lock(handle: IO[bytes], shared: bool) -> bool:
    try:
        if fcntl is not None:
            fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        else:  # no shared locks here: a reader briefly excludes others while it loads
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _unlock(handle: IO[bytes]) -> None:
    if fcntl is None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    handle.close()  # closing releases a flock


class JsonDriver:
    backend = "json"

    def __init__(
        self,
        path: str | Path = MEMORY,
        id_key: str = "id",
        lock_timeout: float = 5.0,
        read_only: bool = False,
        schema: GraphSchema | None = None,
    ):
        """`schema` is only needed for `read_query` on a read-only driver; writers get it from `ensure_schema`."""
        self.path = str(path) if str(path) == MEMORY else str(Path(path).expanduser())
        self.root = None if self.path == MEMORY else Path(self.path)
        self.id_key = id_key
        self.read_only = read_only
        self._schema = schema
        self._lock = threading.RLock()
        self._lock_file: IO[bytes] | None = None
        self._records: dict[str, _Record] = {}
        self._seen: dict[str, bytes] = {}  # node id -> hash of its file as last read or written here
        self._identity: dict[str, Any] | None = None
        self._view: tuple[Any, Any] | None = None  # (temp folder, read-only Ladybug copy) behind read_query
        if self.root is not None:
            self._open(self.root, lock_timeout)

    # ---------------------------------------------------------------- open and close

    def _open(self, root: Path, lock_timeout: float) -> None:
        self._check_root(root)
        try:
            if not self.read_only:
                root.mkdir(parents=True, exist_ok=True)
            self._acquire(root, lock_timeout)
            if not self.read_only:
                self._prepare(root)
            self._load(root)
        except OSError as exc:
            self.close()
            raise DatabaseUnavailableError(f"Cannot open the JSON graph at {root}: {exc}") from exc
        except BaseException:
            self.close()
            raise
        if self.read_only:
            self._release()  # everything is in memory now, so a reader does not hold up writers

    def _check_root(self, root: Path) -> None:
        """Refuse a path that holds something else, before creating anything in it."""
        if root.exists() and not root.is_dir():
            raise DatabaseUnavailableError(
                f"{root} is a file, but a JSON graph is a folder. If it is a Ladybug database, use the ladybug backend"
            )
        if (root / META_FILE).is_file():
            return
        if root.is_dir() and any(not p.name.startswith(".") for p in root.iterdir()):
            raise DatabaseUnavailableError(
                f"{root} has files but no {META_FILE}, so it is not a JSON graph. Restore {META_FILE} from version "
                "control, or choose another folder"
            )
        if self.read_only:
            raise DatabaseUnavailableError(f"No graph exists at {root} yet; create items first")

    def _acquire(self, root: Path, lock_timeout: float) -> None:
        try:
            handle = open(root / ".lock", "ab")
        except OSError:
            if self.read_only:
                return  # read-only checkout: nobody can write here either
            raise
        deadline = time.monotonic() + max(0.0, lock_timeout)
        delay = 0.05
        while not _try_lock(handle, shared=self.read_only):
            if time.monotonic() >= deadline:
                handle.close()
                raise DatabaseBusyError(
                    f"JSON graph {root} is locked by another process. Only one process can open it read-write: "
                    "retry shortly, stop the other process, or point MEMORY_DB_PATH elsewhere. For many "
                    "concurrent writers use the Neo4j backend."
                )
            time.sleep(delay)
            delay = min(delay * 2, 0.5)
        self._lock_file = handle

    def _release(self) -> None:
        if self._lock_file is not None:
            _unlock(self._lock_file)
            self._lock_file = None

    def _prepare(self, root: Path) -> None:
        """First-open files, and cleanup after a process that died. Caller holds the exclusive lock."""
        nodes, old = root / NODES_DIR, root / ".nodes-old"
        if old.exists():  # load_graph died while swapping folders
            if nodes.exists():
                shutil.rmtree(old)
            else:
                old.rename(nodes)
        shutil.rmtree(root / ".staging", ignore_errors=True)
        for folder in (root, nodes):
            for leftover in folder.glob(".*.tmp-*"):
                leftover.unlink(missing_ok=True)
        if not (root / ".gitignore").exists():
            write_atomic(root / ".gitignore", b"# lock and temporary files\n.*\n!.gitignore\n")
        if not (root / META_FILE).exists():
            self._write_meta_file(root, None)

    def _load(self, root: Path) -> None:
        problems: list[tuple[Path, str]] = []
        try:
            self._identity = self._read_meta_file(root / META_FILE)
        except ValueError as exc:
            problems.append((root / META_FILE, str(exc)))
        nodes = root / NODES_DIR
        if not nodes.exists() and (root / ".nodes-old").exists():
            nodes = root / ".nodes-old"  # an interrupted import; the next read-write open restores it
        for path in sorted(nodes.iterdir()) if nodes.is_dir() else ():
            if path.name.startswith(".") or path.suffix != ".json":
                continue  # editor and merge tool leftovers, such as task.json.orig
            try:
                raw, data = _read_json(path)
                node_id, record = _parse_node(raw, self.id_key)
                if path.name != file_name(node_id):
                    raise ValueError(f"holds node `{node_id}`, whose file must be named {file_name(node_id)}")
            except ValueError as exc:
                problems.append((path, str(exc)))
                continue
            self._records[node_id] = record
            self._seen[node_id] = hashlib.sha256(data).digest()
        if problems:
            path, reason = problems[0]
            more = f" ({len(problems) - 1} more files have problems)" if len(problems) > 1 else ""
            raise DatabaseError(
                f"{path} {reason}{more}. The graph was not opened and nothing was changed.",
                [f"{p} {r}" for p, r in problems],
            )

    def close(self) -> None:
        with self._lock:
            if self._view is not None:
                folder, view = self._view
                self._view = None
                view.close()
                folder.cleanup()
            self._release()

    # ---------------------------------------------------------------- schema and identity

    def ensure_schema(self, schema: GraphSchema) -> None:
        """Nothing to create: like Neo4j, stored values keep their type when the ontology changes, and
        `mem validate` reports the ones that no longer fit."""
        if schema.id_key != self.id_key:
            raise ValueError(f"Schema identifier `{schema.id_key}` does not match driver id_key `{self.id_key}`")
        self._schema = schema

    def _read_meta_file(self, path: Path) -> dict[str, Any] | None:
        raw, _ = _read_json(path)
        if not isinstance(raw, dict) or raw.get("format") != FORMAT:
            raise ValueError(f"is not a {FORMAT} file")
        if raw.get("version") != FORMAT_VERSION:
            raise ValueError(f"has format version {raw.get('version')!r}; this memory-engine reads {FORMAT_VERSION}")
        identity = raw.get("identity")
        if "identity" not in raw or not (identity is None or isinstance(identity, dict)):
            raise ValueError("has no valid `identity`")
        return identity

    def _write_meta_file(self, root: Path, identity: Mapping[str, Any] | None) -> None:
        stamp = "null" if identity is None else _object(
            [f"{dumps(k)}: {dumps(v)}" for k, v in sorted(identity.items())], "  ", "{}"
        )
        text = _object(
            [f'"format": {dumps(FORMAT)}', f'"version": {FORMAT_VERSION}', f'"identity": {stamp}'], "", "{}"
        )
        write_atomic(root / META_FILE, (text + "\n").encode("utf-8"))

    def read_meta(self, name: str) -> dict[str, Any] | None:
        # one folder holds one ontology or project, so the stamp is not keyed by `name`
        return dict(self._identity) if self._identity is not None else None

    def write_meta(self, name: str, value: Mapping[str, Any]) -> None:
        with self._lock:
            self._require_writable()
            if self.root is not None:
                try:
                    self._write_meta_file(self.root, value)
                except OSError as exc:
                    raise DatabaseError(f"Cannot write {self.root / META_FILE}: {exc}") from exc
            self._identity = dict(value)

    # ---------------------------------------------------------------- reads

    def _node(self, node_id: str) -> Node:
        record = self._records[node_id]
        return Node(node_id, record.cls, {self.id_key: node_id, **record.props})

    def get_nodes(self, ids: Iterable[str]) -> dict[str, Node]:
        with self._lock:
            return {i: self._node(i) for i in ids if i in self._records}

    def find_nodes(
        self,
        labels: Iterable[str] | None = None,
        filters: Mapping[str, Any] | None = None,
        edge_filters: Mapping[str, str] | None = None,
        text: str | None = None,
        text_keys: Iterable[str] = (),
        exclude: Mapping[str, Any] | None = None,
        limit: int | None = None,
    ) -> list[Node]:
        wanted = set(labels) if labels is not None else None
        text_keys = list(text_keys)
        needle = text.lower() if text else None
        found = []
        with self._lock:
            for node_id, record in self._records.items():
                if wanted is not None and record.cls not in wanted:
                    continue
                if any(edge not in record.edges for edge in (edge_filters or {}).items()):
                    continue
                node = self._node(node_id)
                props = node.props
                if any(props.get(k) != v for k, v in (filters or {}).items()):
                    continue
                if any(v is not None and props.get(k) == v for k, v in (exclude or {}).items()):
                    continue
                if needle and not any(
                    props.get(k) is not None and needle in _searchable(props[k]).lower() for k in text_keys
                ):
                    continue
                found.append(node)
        found.sort(key=lambda n: n.id)  # equal timestamps (an import, a hand edit) still list in a fixed order
        found.sort(key=self._changed_at, reverse=True)
        return found[: max(0, int(limit))] if limit is not None else found

    @staticmethod
    def _changed_at(node: Node) -> datetime:
        value = node.props.get("updated_at") or node.props.get("created_at")
        return value if isinstance(value, datetime) else datetime.min.replace(tzinfo=UTC)

    def edges(
        self,
        from_ids: Iterable[str] | None = None,
        to_ids: Iterable[str] | None = None,
        rel: str | None = None,
    ) -> list[Edge]:
        targets = set(to_ids) if to_ids is not None else None
        with self._lock:
            sources = self._records if from_ids is None else dict.fromkeys(i for i in from_ids if i in self._records)
            return [
                Edge(src, r, dst, dict(props))
                for src in sources
                for (r, dst), props in self._records[src].edges.items()
                if (rel is None or r == rel) and (targets is None or dst in targets)
            ]

    def read_query(self, cypher: str, params: Mapping[str, Any]) -> tuple[list[str], list[list[Any]]]:
        """Cypher runs on a temporary Ladybug copy of the graph, opened read-only: Ladybug refuses writes, and
        the JSON files are out of its reach either way. The dialect is Ladybug's."""
        if not self.read_only:
            raise QueryError("read-only queries need a read-only connection")
        with self._lock:
            if self._view is None:
                self._view = self._build_view()
            return self._view[1].read_query(cypher, params)

    def _build_view(self) -> tuple[Any, Any]:
        from .ladybug_driver import LadybugDriver

        if self._schema is None:
            raise QueryError("Cypher on a JSON graph needs the ontology's schema")
        dangling = [
            f"`{e.src}` -[{e.rel}]-> `{e.dst}`: the target does not exist"
            for e in self.edges() if e.dst not in self._records
        ]
        if dangling:  # leaving these edges out would give wrong answers without saying so
            raise QueryError("Cypher cannot run on a graph with broken edges. `mem validate` lists them", dangling)
        folder = tempfile.TemporaryDirectory(prefix="memory-engine-")
        try:
            path = Path(folder.name) / "view.lbdb"  # a file: Ladybug has no read-only mode for :memory:
            copy = LadybugDriver(path, self.id_key)
            try:
                copy.ensure_schema(self._schema)
                copy.load_graph([self._node(i) for i in self._records], self.edges())
            finally:
                copy.close()
            return folder, LadybugDriver(path, self.id_key, read_only=True)
        except MemoryEngineError as exc:
            folder.cleanup()
            raise QueryError(
                f"Cypher cannot run on this graph: {exc.message}. `mem validate` lists what does not fit the ontology",
                exc.issues,
            ) from exc
        except BaseException:
            folder.cleanup()
            raise

    # ---------------------------------------------------------------- writes

    def _require_writable(self) -> None:
        if self.read_only:
            raise DatabaseError("The JSON graph was opened read-only")

    def _checked_path(self, root: Path, node_id: str) -> Path:
        """The node's file, unless something else (git, an editor) changed it since this driver read it:
        writing then would silently drop that change."""
        path = root / NODES_DIR / file_name(node_id)
        now = hashlib.sha256(path.read_bytes()).digest() if path.exists() else None
        if now != self._seen.get(node_id):
            raise DatabaseError(f"{path} changed on disk while the graph was open; nothing was written. Try again")
        return path

    def _save(self, node_id: str, record: _Record) -> None:
        if self.root is not None:
            try:
                data = _render(node_id, record)
                path = self._checked_path(self.root, node_id)
                path.parent.mkdir(exist_ok=True)
                write_atomic(path, data)
            except (OSError, ValueError) as exc:
                raise DatabaseError(f"Cannot write node `{node_id}`: {exc}") from exc
            self._seen[node_id] = hashlib.sha256(data).digest()
        self._records[node_id] = record

    def _node_columns(self, label: str) -> Mapping[str, Column]:
        return self._schema.node_tables.get(label, {}) if self._schema else {}

    def _edge_columns(self, rel: str) -> Mapping[str, Column]:
        table = self._schema.rel_tables.get(rel) if self._schema else None
        return table.props if table else {}

    @staticmethod
    def _assign(target: dict[str, Any], values: Mapping[str, Any], columns: Mapping[str, Column]) -> None:
        for key, value in values.items():
            if value is None:
                target.pop(key, None)
            else:
                target[key] = _normal(value, columns.get(key))

    def _merge_edge(
        self, src: str, record: _Record, rel: str, dst: str, props: Mapping[str, Any], now: datetime
    ) -> None:
        if dst != src and dst not in self._records:
            raise NotFoundError(f"Cannot link `{src}` -[{rel}]-> `{dst}`: a node is missing")
        edge = record.edges.setdefault((rel, dst), {"created_at": now})
        self._assign(edge, props, self._edge_columns(rel))
        edge["updated_at"] = now

    @staticmethod
    def _drop_other_edges(record: _Record, rel: str, keep: Iterable[str]) -> None:
        keep = set(keep)
        for key in [k for k in record.edges if k[0] == rel and k[1] not in keep]:
            del record.edges[key]

    def write_node(
        self,
        node_id: str,
        label: str,
        props: Mapping[str, Any],
        create_props: Mapping[str, Any],
        replace_edges: Mapping[str, EdgeTargets],
    ) -> None:
        with self._lock:
            self._require_writable()
            now = datetime.now(UTC)
            columns = self._node_columns(label)
            current = self._records.get(node_id)
            if current is None:
                record = _Record(label)
                self._assign(record.props, create_props, columns)
                record.props["created_at"] = now
            elif current.cls != label:
                raise ValidationError(f"`{node_id}` is a {current.cls}, not a {label}")
            else:
                record = current.copy()  # a failure below leaves the stored record as it was
            self._assign(record.props, {k: v for k, v in props.items() if k != self.id_key}, columns)
            record.props["updated_at"] = now
            for rel, targets in replace_edges.items():
                self._drop_other_edges(record, rel, [dst for dst, _ in targets])
                for dst, edge_props in targets:
                    self._merge_edge(node_id, record, rel, dst, edge_props, now)
            self._save(node_id, record)

    def add_edge(self, src: str, rel: str, dst: str, props: Mapping[str, Any], single: bool) -> None:
        with self._lock:
            self._require_writable()
            if src not in self._records:
                raise NotFoundError(f"Cannot link `{src}` -[{rel}]-> `{dst}`: a node is missing")
            record = self._records[src].copy()
            if single:
                self._drop_other_edges(record, rel, [dst])
            self._merge_edge(src, record, rel, dst, props, datetime.now(UTC))
            self._save(src, record)

    def remove_edge(self, src: str, rel: str, dst: str) -> bool:
        with self._lock:
            self._require_writable()
            if src not in self._records or (rel, dst) not in self._records[src].edges:
                return False
            record = self._records[src].copy()
            del record.edges[(rel, dst)]
            self._save(src, record)
            return True

    def load_graph(self, nodes: Iterable[Node], edges: Iterable[Edge]) -> None:
        with self._lock:
            self._require_writable()
            loaded: dict[str, _Record] = {}
            for node in nodes:
                current = self._records.get(node.id)
                if current is not None and current.cls != node.cls:
                    raise ValidationError(f"`{node.id}` is a {current.cls}, not a {node.cls}")
                record = loaded[node.id] = _Record(node.cls)
                props = {k: v for k, v in node.props.items() if k != self.id_key}
                self._assign(record.props, props, self._node_columns(node.cls))
            for edge in edges:
                if edge.src not in loaded or not (edge.dst in loaded or edge.dst in self._records):
                    raise NotFoundError(f"Cannot link `{edge.src}` -[{edge.rel}]-> `{edge.dst}`: a node is missing")
                target = loaded[edge.src].edges.setdefault((edge.rel, edge.dst), {})
                self._assign(target, edge.props, self._edge_columns(edge.rel))
            if loaded and self.root is not None:
                try:
                    self._swap_in(self.root, loaded)
                except (OSError, ValueError) as exc:
                    raise DatabaseError(f"Cannot write the graph at {self.root}: {exc}") from exc
            self._records.update(loaded)

    def _swap_in(self, root: Path, loaded: Mapping[str, _Record]) -> None:
        """Write many files as one step: build a complete `nodes` folder aside, then rename it into place.
        `_prepare` finishes or undoes the renames if the process dies between them."""
        files = {node_id: _render(node_id, record) for node_id, record in loaded.items()}
        nodes, staging, old = root / NODES_DIR, root / ".staging", root / ".nodes-old"
        for node_id in files:
            self._checked_path(root, node_id)
        try:
            if nodes.exists():
                shutil.copytree(nodes, staging)
            else:
                staging.mkdir()
            for node_id, data in files.items():
                with open(staging / file_name(node_id), "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
            if nodes.exists():
                nodes.rename(old)
            try:
                staging.rename(nodes)
            except OSError:
                if old.exists():
                    old.rename(nodes)
                raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        self._seen.update({node_id: hashlib.sha256(data).digest() for node_id, data in files.items()})
        shutil.rmtree(old, ignore_errors=True)
