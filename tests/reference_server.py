"""A small server for the contract in docs/components/remote.md, for tests only: loopback, one project, one token.

It stores the graph with a real driver and applies uploads with core/transfer.py, so the contract is exercised by
the same code a real server would need. `fault` lets a test break the next matching request.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from memory_engine.core.compat import fingerprint, ontology_document
from memory_engine.core.errors import MemoryEngineError
from memory_engine.core.identity import identity_of
from memory_engine.core.transfer import import_snapshot, parse_snapshot

CONTRACT = "florque-memory-remote/1"


class ReferenceServer:
    """Use as a context manager. `url` is the project's URL; `requests` records what clients sent."""

    def __init__(self, db, ontology, token, max_snapshot_bytes=10_000_000):
        self.db, self.ontology, self.token, self.limit = db, ontology, token, max_snapshot_bytes
        self.seed = None  # (key, result) of the push that filled the empty graph
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.fault = None  # fault(handler, method) -> True when it dealt with the request itself
        self.drop_next_response = False
        self.lock = threading.Lock()
        reference = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, payload, headers=()):
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_request(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                reference.requests.append((self.command, self.path, dict(self.headers), body))
                if reference.fault is not None and reference.fault(self, self.command):
                    return
                status, payload = reference.answer(self.command, self.path, self.headers, body)
                if self.command == "POST" and reference.drop_next_response:
                    reference.drop_next_response = False
                    self.close_connection = True
                    return
                self.reply(status, payload)

            do_GET = do_POST = handle_request

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            block_on_close = False

            def handle_error(self, request, client_address):
                pass  # clients hang up on purpose here

        self.http = Server(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/projects/demo"

    def __enter__(self):
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.http.shutdown()
        self.http.server_close()

    @property
    def uploads(self):
        return [r for r in self.requests if r[0] == "POST"]

    def answer(self, method, target, headers, body):
        if not hmac.compare_digest(headers.get("Authorization", "").encode(), f"Bearer {self.token}".encode()):
            return 401, {"error": "unauthorized", "message": "unknown token"}
        parts = urlsplit(target)
        with self.lock:  # one push at a time: the checks and the write belong together
            if (method, parts.path) == ("GET", "/projects/demo/v1/project"):
                return 200, self.project()
            if (method, parts.path) == ("POST", "/projects/demo/v1/snapshots"):
                return self.store(parse_qs(parts.query).get("merge") == ["true"], headers, body)
        return 404, {"error": "not_found", "message": "no such project"}

    def project(self):
        document = ontology_document(self.ontology)
        nodes = len(self.db.find_nodes())
        return {
            "contract": CONTRACT,
            "identity": identity_of(self.ontology),
            "ontology": {"fingerprint": fingerprint(document), "document": document},
            "graph": {"nodes": nodes, "seed_key": self.seed[0] if self.seed and nodes else None},
            "limits": {"max_snapshot_bytes": self.limit},
        }

    def store(self, merge, headers, body):
        if len(body) > self.limit:
            return 413, {"error": "too_large", "message": f"at most {self.limit} bytes"}
        key = headers.get("Idempotency-Key")
        if key != hashlib.sha256(body).hexdigest():
            return 400, {"error": "bad_request", "message": "Idempotency-Key is not the SHA-256 of the body"}
        if headers.get("Florque-Ontology") != fingerprint(ontology_document(self.ontology)):
            return 409, {"error": "ontology_changed", "message": "the ontology is not the one you checked against"}
        filled = bool(self.db.find_nodes())
        if filled and not merge:
            if self.seed and self.seed[0] == key:
                return 200, self.seed[1]
            return 409, {"error": "graph_not_empty", "message": "the project has nodes"}
        try:
            result = import_snapshot(self.db, self.ontology, parse_snapshot(body), merge=merge)
        except MemoryEngineError as exc:
            return 422, {"error": "invalid_snapshot", "message": exc.message, "issues": exc.issues}
        if not filled:
            self.seed = (key, result)
        return 200, result
