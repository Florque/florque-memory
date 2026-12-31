"""`mem push`: copy a whole local graph to a project on a remote server.

The wire contract is a proposal, described in docs/components/remote.md; no released server implements it yet.
tests/reference_server.py is a small implementation for the tests. Two requests are made:

    GET  <url>/v1/project     which project this is, its ontology rules, what it holds, its limits
    POST <url>/v1/snapshots   the snapshot (core/transfer.py); applied completely or not at all

Constraints kept here: the token goes only into the Authorization header of the configured origin (redirects are not
followed, plain http is for loopback only); everything the remote says is untrusted: capped, checked, stripped of
control characters and of the token before it is shown; and nothing but the snapshot is sent.
"""

from __future__ import annotations

import functools
import hashlib
import http.client
import ipaddress
import os
import re
import socket
import ssl
import threading
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from urllib.parse import urlencode, urlsplit

from .config import DIST_NAME
from .core.compat import differences, fingerprint, ontology_document, ontology_from_document
from .core.engine import ARCHIVED_STATUS, STATUS_SLOT
from .core.errors import (
    MemoryEngineError,
    OntologyError,
    RemoteOntologyError,
    RemoteRejectedError,
    RemoteUnavailableError,
    ValidationError,
)
from .core.identity import describe, identity_of
from .core.jsonio import loads
from .core.parser import Ontology
from .core.transfer import Snapshot, dump_snapshot, snapshot_issues

CONTRACT = "florque-memory-remote/1"
URL_VARIABLE = "MEMORY_REMOTE_URL"
TOKEN_VARIABLE = "MEMORY_REMOTE_TOKEN"
DEFAULT_TIMEOUT = 120.0
CONNECT_TIMEOUT = 15.0
MAX_RESPONSE = 8 * 1024 * 1024
MAX_LISTED = 50  # issues or differences shown; a different ontology can produce one per node
_SAFE_TO_REPEAT = "It is safe to run the same command again: a push that was already applied is recognised"


# ---------------------------------------------------------------- transport


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.lower() == "localhost"


def _printable(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def _quote(value: Any, limit: int = 300) -> str:
    """Remote text for display: one line, capped."""
    text = _printable(value) if isinstance(value, str) else ""
    return text if len(text) <= limit else text[:limit] + "..."


def _capped(items: list[str]) -> list[str]:
    return items if len(items) <= MAX_LISTED else [*items[:MAX_LISTED], f"... and {len(items) - MAX_LISTED} more"]


class Remote:
    """One remote project. Messages of the ValueErrors raised here never repeat the URL or the token."""

    def __init__(self, url: str, token: str, timeout: float = DEFAULT_TIMEOUT):
        if not re.fullmatch(r"[!-~]+", url) or "\\" in url:
            raise ValueError("the remote URL must be plain ASCII without spaces")
        try:
            parts = urlsplit(url)
            host, port = parts.hostname, parts.port
        except ValueError:
            raise ValueError("the remote URL is not valid") from None
        if parts.scheme not in ("https", "http") or not host:
            raise ValueError("the remote URL must look like https://host/path")
        if "@" in parts.netloc or "?" in url or "#" in url:
            raise ValueError(
                f"the remote URL must not contain credentials, a query or a fragment; put the token in ${TOKEN_VARIABLE}"
            )
        if parts.scheme == "http" and not _is_loopback(host):
            raise ValueError("the remote URL must use https: over http the token and the graph could be read on the way. "
                             "http is accepted for localhost only")
        # http.client quotes a bad header value in its error, so it must never see one
        if not re.fullmatch(r"[!-~]+", token):
            raise ValueError(f"${TOKEN_VARIABLE} must be plain ASCII without spaces or line breaks")
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._token = token
        self._secure, self._host, self._port, self._path = parts.scheme == "https", host, port, parts.path.rstrip("/")

    @classmethod
    def from_env(cls, url: str | None = None, timeout: float = DEFAULT_TIMEOUT) -> Remote:
        url = (url or os.environ.get(URL_VARIABLE) or "").strip()
        token = (os.environ.get(TOKEN_VARIABLE) or "").strip()
        if not url:
            raise ValueError(f"no remote is configured: pass --remote URL or set {URL_VARIABLE}")
        if not token:
            raise ValueError(f"set {TOKEN_VARIABLE} to an access token of the remote project; there is no option for it")
        return cls(url, token, timeout)

    def redact(self, value: Any) -> Any:
        """`value` with every text printable and without the token, which a remote could echo."""
        if isinstance(value, str):
            return _printable(value).replace(self._token, "[token]")
        if isinstance(value, list):
            return [self.redact(v) for v in value]
        if isinstance(value, dict):
            return {self.redact(k): self.redact(v) for k, v in value.items()}
        return value

    def request(
        self, method: str, path: str, headers: dict[str, str] | None = None, body: bytes | None = None
    ) -> dict[str, Any]:
        """The JSON object of a 200 answer; anything else is raised. One attempt, on a connection of its own."""
        status, location, data = self._exchange(method, self._path + path, headers or {}, body)
        try:
            answer = loads(data.decode("utf-8")) if len(data) <= MAX_RESPONSE else None
        except ValueError:
            answer = None
        if status == 200:
            if isinstance(answer, dict):
                return answer
            size = f"more than {MAX_RESPONSE} bytes" if len(data) > MAX_RESPONSE else "something else"
            raise self._unavailable(f"The remote should answer with a JSON object, but sent {size}. Check the URL", body)
        raise self._refusal(status, location, answer if isinstance(answer, dict) else {}, body)

    def _exchange(
        self, method: str, path: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, str | None, bytes]:
        connect_timeout = min(self.timeout, CONNECT_TIMEOUT)
        if self._secure:
            context = ssl.create_default_context()  # verifies the certificate and the host name
            conn = http.client.HTTPSConnection(self._host, self._port, timeout=connect_timeout, context=context)
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=connect_timeout)
        try:
            conn.connect()
        except ssl.SSLCertVerificationError as exc:
            conn.close()
            raise RemoteUnavailableError("The remote's TLS certificate could not be verified. Nothing was sent.",
                                         detail=str(exc)) from None
        except (OSError, UnicodeError) as exc:
            conn.close()
            raise RemoteUnavailableError(f"Cannot connect to {self.url}. Nothing was sent.", detail=str(exc)) from None

        sock = conn.sock
        sock.settimeout(self.timeout)
        expired = threading.Event()

        def expire() -> None:
            expired.set()
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)  # wakes a read; SSLSocket.shutdown would drop its state
            except OSError:
                pass

        # the socket timeout restarts with every byte, so a remote that trickles needs a limit on the whole exchange
        timer = threading.Timer(self.timeout, expire)
        timer.daemon = True
        timer.start()
        sent = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": _user_agent(),
            **headers,
        }
        try:
            try:
                conn.request(method, path, body=body, headers=sent)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the remote may refuse before it has read the whole body; its answer says why
            response = conn.getresponse()
            data = response.read(MAX_RESPONSE + 1)
            if expired.is_set():
                raise TimeoutError
            return response.status, response.getheader("Location"), data
        except (OSError, http.client.HTTPException) as exc:
            if expired.is_set() or isinstance(exc, TimeoutError):
                raise self._unavailable(f"The remote did not answer within {self.timeout:g} seconds (--timeout)", body) from None
            raise self._unavailable("The connection to the remote broke", body, f"{type(exc).__name__}: {exc}") from None
        finally:
            timer.cancel()
            conn.close()

    @staticmethod
    def _unavailable(
        message: str, body: bytes | None, detail: str | None = None, issues: list[str] | None = None
    ) -> RemoteUnavailableError:
        """After an upload began, the remote may have applied it even though no usable answer came back."""
        outcome = f"The push may or may not have been applied. {_SAFE_TO_REPEAT}." if body else "Nothing was uploaded."
        return RemoteUnavailableError(f"{message}. {outcome}", issues or [], detail)

    def _refusal(self, status: int, location: str | None, answer: dict[str, Any], body: bytes | None) -> MemoryEngineError:
        code, issues = answer.get("error"), answer.get("issues")
        said = [f"the remote says: {_quote(answer['message'])}"] if isinstance(answer.get("message"), str) else []
        said += [f"the remote says: {_quote(i)}" for i in issues if isinstance(i, str)] if isinstance(issues, list) else []
        said = _capped(said)
        if 300 <= status < 400:
            return RemoteRejectedError(
                f"The remote redirects{_origin(location)}. The redirect was not followed, so the token went nowhere else. "
                "If you trust the new address, use it as the remote URL.", said)
        if status in (408, 429) or not 400 <= status < 500:
            return self._unavailable(f"The remote failed with HTTP status {status}", body, issues=said)
        message = {
            400: "The remote could not read the request.",
            401: f"The remote does not accept the token in {TOKEN_VARIABLE}.",
            403: "The token is not allowed to push to this project.",
            404: "There is no Florque project at this URL.",
            413: "The remote refuses a graph of this size.",
            422: "The remote refuses the graph: it does not fit there.",
        }.get(status, f"The remote refused the request with HTTP status {status}.")
        if status == 409 and code == "graph_not_empty":
            message = _NOT_EMPTY
        elif status == 409 and code == "ontology_changed":
            message = "The remote's ontology changed during the push. Run the command again to check against the new one."
        return RemoteRejectedError(f"{message} Nothing was changed there.", said)


_NOT_EMPTY = (
    "The remote project already has nodes. Push to an empty project, or merge (--merge): nodes with the same id are "
    "replaced, even if the remote ones are newer, and all others are kept."
)


def _origin(location: str | None) -> str:
    """` to https://host`: a path or query could carry anything, and is not needed to understand the redirect."""
    try:
        parts = urlsplit(location or "")
        return f" to {_quote(f'{parts.scheme}://{parts.hostname}')}" if parts.scheme and parts.hostname else ""
    except ValueError:
        return ""


def _user_agent() -> str:
    try:
        return f"{DIST_NAME}/{version(DIST_NAME)}"
    except PackageNotFoundError:
        return DIST_NAME


# ---------------------------------------------------------------- push


def _guarded(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """Results and errors quote remote text (class names, messages, protocol errors): clean all of it in one place."""

    @functools.wraps(fn)
    def wrapper(snapshot: Snapshot, ontology: Ontology, remote: Remote, **options: Any) -> dict[str, Any]:
        try:
            return remote.redact(fn(snapshot, ontology, remote, **options))
        except MemoryEngineError as exc:
            detail = remote.redact(exc.detail)
            raise type(exc)(remote.redact(exc.message), remote.redact(exc.issues), detail) from None

    return wrapper


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _read_project(answer: dict[str, Any]) -> dict[str, Any]:
    """Check the shape of GET /v1/project."""
    if answer.get("contract") != CONTRACT:
        raise RemoteUnavailableError(
            f"The remote does not speak `{CONTRACT}`. Check the URL, or update florque-memory. Nothing was uploaded.")
    identity, ontology, graph, limits = (answer.get(k) for k in ("identity", "ontology", "graph", "limits"))
    seed = graph.get("seed_key") if isinstance(graph, dict) else None
    if not (
        isinstance(identity, dict)
        and isinstance(ontology, dict) and isinstance(ontology.get("document"), dict)
        and isinstance(graph, dict) and _count(graph.get("nodes")) and isinstance(seed, (str, type(None)))
        and isinstance(limits, dict) and _count(limits.get("max_snapshot_bytes"))
    ):
        raise RemoteUnavailableError("The remote's description of its project is incomplete. Nothing was uploaded.")
    return answer


def _check_ontology(snapshot: Snapshot, ontology: Ontology, project: dict[str, Any]) -> dict[str, Any]:
    """Same project, and rules that accept this graph. Different rules alone are no reason to refuse."""
    local, theirs = identity_of(ontology), project["identity"]
    if theirs != local:
        raise RemoteOntologyError(
            "The remote project has a different ontology or name. Nothing was uploaded.",
            [f"this graph belongs to {describe(local)}", f"the remote holds {_quote(describe(theirs))}",
             "check the remote URL, or create a remote project from the same manifest"],
        )
    ours, document = ontology_document(ontology), project["ontology"]["document"]
    try:
        mine, remote_print = fingerprint(ours), fingerprint(document)
    except RecursionError:
        raise RemoteUnavailableError("The remote's ontology is nested too deeply. Nothing was uploaded.") from None
    if project["ontology"].get("fingerprint") != remote_print:
        raise RemoteUnavailableError("The remote's ontology does not match its own fingerprint. Nothing was uploaded.")
    report = {"local": mine, "remote": remote_print}
    if mine == remote_print:
        return {"match": "identical", **report}
    try:
        accepted_by = ontology_from_document(document, ontology.name)
    except OntologyError as exc:
        raise RemoteUnavailableError("The remote's ontology cannot be read. Nothing was uploaded.",
                                     _capped([exc.message, *exc.issues])) from None
    changes = _capped(differences(ours, document))
    if issues := snapshot_issues(snapshot, accepted_by):
        raise RemoteOntologyError(
            "The remote's ontology differs from the local one and does not accept this graph. Nothing was uploaded. "
            "Bring both to the same version, or change the nodes listed here.",
            [*_capped(issues), *(f"ontology difference: {c}" for c in changes)],
        )
    return {"match": "compatible", **report, "differences": changes}


def _contents(snapshot: Snapshot, data: bytes) -> dict[str, Any]:
    """What leaves the machine, for the person who decides about it."""
    actors = {n.props.get(k) for n in snapshot.nodes for k in ("created_by", "updated_by")} - {None}
    return {
        **snapshot.counts,
        "archived_nodes": sum(n.props.get(STATUS_SLOT) == ARCHIVED_STATUS for n in snapshot.nodes),
        "bytes": len(data),
        "actors": sorted(map(str, actors)),
        "includes": "the entire graph: every node and edge with all properties and timestamps, archived nodes, "
        "the created_by/updated_by names listed in `actors`, and the project and ontology names",
    }


def _read_result(answer: dict[str, Any], snapshot: Snapshot, merge: bool) -> dict[str, Any]:
    """Check that the remote reports exactly this snapshot as stored."""
    created, replaced, unchanged = (answer.get(k) for k in ("created", "replaced", "unchanged"))
    ids = {n.id for n in snapshot.nodes}
    if not (
        answer.get("imported") == snapshot.counts
        and _count(created) and _count(unchanged)
        and isinstance(replaced, list) and all(isinstance(i, str) and i in ids for i in replaced)
        and created + len(set(replaced)) + unchanged == len(ids)
        and (merge or not replaced)
    ):
        raise Remote._unavailable("The remote's answer does not match the graph that was sent", b"sent")
    return {"created": created, "replaced": sorted(set(replaced)), "unchanged": unchanged}


@_guarded
def push(
    snapshot: Snapshot, ontology: Ontology, remote: Remote, *, merge: bool = False, dry_run: bool = False
) -> dict[str, Any]:
    """Check the snapshot here and against the remote's ontology, then upload it. `dry_run` stops before the upload."""
    if not snapshot.nodes:
        raise ValidationError("The local graph is empty: there is nothing to push.")
    if issues := snapshot_issues(snapshot, ontology):
        raise ValidationError(
            "The local graph violates its own ontology. Fix the issues first (see `mem validate`). Nothing was sent.", issues)
    data = dump_snapshot(snapshot).encode("utf-8")
    key = hashlib.sha256(data).hexdigest()

    project = _read_project(remote.request("GET", "/v1/project"))
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "remote": remote.url,
        "ontology": _check_ontology(snapshot, ontology, project),
        "would_send" if dry_run else "sent": _contents(snapshot, data),
        "remote_nodes_before": project["graph"]["nodes"],
    }
    already = {"outcome": "already_pushed", "note": "The remote already received exactly this graph. Nothing was uploaded."}
    if project["graph"]["nodes"] and not merge:
        if project["graph"].get("seed_key") == key:
            report.pop("sent", None)
            report.pop("would_send", None)
            return {**report, **already}
        raise RemoteRejectedError(f"{_NOT_EMPTY} Nothing was uploaded.", [f"it has {project['graph']['nodes']} nodes"])
    limit = project["limits"]["max_snapshot_bytes"]
    if len(data) > limit:
        raise RemoteRejectedError(
            f"The graph is too large for the remote: {len(data)} bytes, it accepts {limit}. Nothing was uploaded.")
    if dry_run:
        note = "Every check passed. Nothing was uploaded."
        if merge and project["graph"]["nodes"]:
            note += (" The remote still checks the merged graph during the push, and replaces its nodes that have the "
                     "same id as a local one.")
        return {**report, "outcome": "would_merge" if merge and project["graph"]["nodes"] else "would_push", "note": note}

    answer = remote.request(
        "POST",
        "/v1/snapshots?" + urlencode({"merge": "true" if merge else "false"}),
        {
            "Content-Type": "application/x-ndjson",
            "Idempotency-Key": key,
            "Florque-Ontology": report["ontology"]["remote"],
        },
        data,
    )
    result = _read_result(answer, snapshot, merge)
    return {**report, "outcome": "pushed", **result,
            "note": "The local graph was not changed and stays the one that `mem` uses."}
