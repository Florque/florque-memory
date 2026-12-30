"""`mem push` against tests/reference_server.py: the real contract over real sockets, on loopback only."""

import json
import os
import socket
import subprocess
import sys
import time

import pytest
import yaml
from click.testing import CliRunner
from conftest import build_project
from fakes import InMemoryDriver
from reference_server import ReferenceServer

from memory_engine.cli import main
from memory_engine.config import default_ontology_path
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.identity import identity_of
from memory_engine.core.parser import parse_ontology
from memory_engine.core.schema import schema_for
from memory_engine.core.transfer import create_snapshot, dump_snapshot
from memory_engine.database.json_driver import JsonDriver
from memory_engine.database.ladybug_driver import LadybugDriver
from memory_engine.remote import MAX_RESPONSE, Remote

TOKEN = "tok-3cret-VALUE"
DRIVERS = {"ladybug": LadybugDriver, "json": JsonDriver}


def fill(path, backend, ontology):
    db = DRIVERS[backend](path, ontology.identifier)
    db.ensure_schema(schema_for(ontology))
    db.write_meta(ontology.name, identity_of(ontology))
    engine = OntologyEngine(ontology, db, actor="Alex Ю")
    ids = build_project(engine)
    engine.remember("Goal", {"id": ids["objective"], "due": "2027-03-31"})
    engine.remember("WorkItem", {"id": ids["task"], "status": "archived", "summary": "line\u2028sep\nnew ю"})
    text = dump_snapshot(create_snapshot(db, ontology))
    db.close()
    return text


@pytest.fixture
def local(tmp_path, ontology):
    """(CLI options, exported text) of a filled local JSON graph."""
    path = tmp_path / "local.graph"
    text = fill(path, "json", ontology)
    return ["--backend", "json", "--db", str(path)], text


@pytest.fixture
def server(ontology):
    with ReferenceServer(InMemoryDriver(ontology.identifier), ontology, TOKEN) as running:
        yield running


@pytest.fixture
def push(local, server, monkeypatch):
    """push(*args) -> (exit code, envelope). Every output is searched for the token."""
    monkeypatch.setenv("MEMORY_REMOTE_TOKEN", TOKEN)

    def run(*args, url=None):
        result = CliRunner().invoke(main, [*local[0], "push", "--remote", url or server.url, *args])
        assert TOKEN not in result.output and TOKEN not in result.stderr
        return result.exit_code, json.loads(result.stdout)

    return run


def stored(server):
    return dump_snapshot(create_snapshot(server.db, server.ontology))


def changed_ontology(change):
    raw = yaml.safe_load(default_ontology_path().read_text(encoding="utf-8"))
    change(raw)
    return parse_ontology(raw)


# ------------------------------------------------------------ success


def test_push(push, server, local):
    code, out = push()
    assert code == 0 and out["status"] == "success" and out["outcome"] == "pushed", out
    assert out["created"] == 6 and out["ontology"]["match"] == "identical" and out["remote_nodes_before"] == 0
    assert stored(server) == local[1]


def test_only_the_snapshot_is_sent(push, server, local):
    push()
    [(_, get_path, get_headers, get_body), (_, path, headers, body)] = server.requests
    assert body == local[1].encode() and get_body == b""
    assert (get_path, path) == ("/projects/demo/v1/project", "/projects/demo/v1/snapshots?merge=false")
    assert set(get_headers) == {"Host", "Accept-Encoding", "Authorization", "Accept", "User-Agent"}
    assert set(headers) == {*get_headers, "Content-Length", "Content-Type", "Idempotency-Key", "Florque-Ontology"}
    assert headers["User-Agent"].split("/")[0] == "florque-memory"


def test_dry_run_checks_and_sends_nothing(push, server):
    code, out = push("--dry-run")
    assert code == 0 and out["dry_run"] and out["outcome"] == "would_push" and out["remote"] == server.url
    sent = out["would_send"]
    assert (sent["nodes"], sent["edges"], sent["archived_nodes"]) == (6, 6, 1) and sent["actors"] == ["Alex Ю"]
    assert "archived nodes" in sent["includes"] and sent["bytes"] > 1000
    assert not server.uploads and not server.db.nodes and all(not body for *_, body in server.requests)


def test_url_from_the_environment(local, server, monkeypatch):
    monkeypatch.setenv("MEMORY_REMOTE_TOKEN", TOKEN)
    monkeypatch.setenv("MEMORY_REMOTE_URL", server.url + "/")
    assert CliRunner().invoke(main, [*local[0], "push"]).exit_code == 0
    assert len(server.db.nodes) == 6


# ------------------------------------------------------------ repeat and merge


def test_repeat_after_a_lost_response(push, server, local):
    server.drop_next_response = True
    code, out = push()
    assert code == 2 and out["error"] == "remote_unavailable"
    assert "may or may not have been applied" in out["message"] and "safe to run the same command again" in out["message"]
    assert stored(server) == local[1]
    code, out = push()
    assert code == 0 and out["outcome"] == "already_pushed" and "sent" not in out
    assert len(server.uploads) == 1


def test_the_server_recognises_a_repeated_upload_too(push, server):
    push()
    _, path, headers, body = server.uploads[0]
    before = stored(server)
    status, result = server.answer("POST", path, headers, body)
    assert status == 200 and result["created"] == 6 and stored(server) == before


def test_non_empty_remote_is_refused_without_merge(push, server):
    OntologyEngine(server.ontology, server.db).remember("Project", {"id": "theirs", "title": "T", "summary": "s"})
    for args in ([], ["--dry-run"]):
        code, out = push(*args)
        assert code == 1 and out["error"] == "remote_rejected" and "--merge" in out["message"]
    assert not server.uploads and set(server.db.nodes) == {"theirs"}


def test_merge_replaces_same_ids_and_keeps_others(push, server):
    engine = OntologyEngine(server.ontology, server.db)
    engine.remember("Project", {"id": "theirs", "title": "T", "summary": "s"})
    engine.remember("Project", {"id": "project", "title": "Old", "summary": "s"})
    code, out = push("--merge", "--dry-run")
    assert code == 0 and out["outcome"] == "would_merge" and not server.uploads
    code, out = push("--merge")
    assert code == 0 and out["replaced"] == ["project"] and out["created"] == 5
    assert server.db.nodes["project"].props["title"] == "Florque" and "theirs" in server.db.nodes
    code, out = push("--merge")  # a repeated merge changes nothing
    assert code == 0 and out["unchanged"] == 6 and out["replaced"] == []


def test_a_refused_merge_changes_nothing(push, server):
    OntologyEngine(server.ontology, server.db).remember("Project", {"id": "task", "title": "T", "summary": "s"})
    before = stored(server)
    code, out = push("--merge")
    assert code == 1 and any("`task` is a Project" in i and i.startswith("the remote says") for i in out["issues"])
    assert stored(server) == before


def test_a_graph_filled_between_check_and_upload_is_refused(push, server):
    def race(handler, method):
        if method == "POST":
            OntologyEngine(server.ontology, server.db).remember("Project", {"id": "x", "title": "T", "summary": "s"})
        return False

    server.fault = race
    code, out = push()
    assert code == 1 and "--merge" in out["message"] and set(server.db.nodes) == {"x"}


# ------------------------------------------------------------ ontology


def test_different_rules_that_accept_the_graph_are_reported(push, server, local):
    server.ontology = changed_ontology(lambda raw: raw["classes"].update(Extra={"slots": ["id", "title"]}))
    code, out = push()
    assert code == 0 and out["ontology"]["match"] == "compatible"
    assert out["ontology"]["differences"] == ["class `Extra` is only in the remote ontology"]
    assert stored(server) == local[1]


def test_rules_that_do_not_accept_the_graph_are_refused(push, server):
    server.ontology = changed_ontology(lambda raw: raw["slots"].pop("due") and [
        spec["slots"].remove("due") for spec in raw["classes"].values() if "due" in spec.get("slots", [])])
    for args in ([], ["--dry-run"]):
        code, out = push(*args)
        assert code == 1 and out["error"] == "remote_ontology_mismatch"
        assert any("`objective`" in i and "`due`" in i for i in out["issues"])
        assert any(i.startswith("ontology difference: ") for i in out["issues"])
    assert not server.uploads


def test_another_project_is_refused(push, server):
    server.ontology = changed_ontology(lambda raw: raw.update(name="other"))
    code, out = push()
    assert code == 1 and out["error"] == "remote_ontology_mismatch" and "ontology `other`" in out["issues"][1]
    assert not server.uploads


def test_an_ontology_changed_between_check_and_upload_is_refused(push, server):
    def race(handler, method):
        if method == "POST":
            server.ontology = changed_ontology(lambda raw: raw["classes"].update(Extra={"slots": ["id"]}))
        return False

    server.fault = race
    code, out = push()
    assert code == 1 and "ontology changed" in out["message"] and not server.db.nodes


# ------------------------------------------------------------ failures


def test_bad_token(push, server, monkeypatch):
    server.token = "another"
    code, out = push()
    assert code == 1 and "MEMORY_REMOTE_TOKEN" in out["message"] and not server.uploads


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(push, server, ontology, status):
    with ReferenceServer(InMemoryDriver(ontology.identifier), ontology, TOKEN) as other:
        location = f"{other.url}?t={TOKEN}"
        server.fault = lambda h, m: h.reply(status, b"", [("Location", location)]) or True
        code, out = push()
        assert code == 1 and "not followed" in out["message"] and "http://127.0.0.1" in out["message"]
        assert other.requests == []


@pytest.mark.parametrize("status, exit_code", [(403, 1), (404, 1), (413, 1), (418, 1), (429, 2), (500, 2), (503, 2), (204, 2)])
def test_statuses(push, server, status, exit_code):
    server.fault = lambda h, m: h.reply(status, b"") or True
    assert push()[0] == exit_code


def _project(server, **changes):
    return {**server.project(), **changes}


@pytest.mark.parametrize("body", [
    b"", b"<html>login</html>", b"[]", b"null", b"\xff\xfe", b"[" * 200_000, b'{"a": 1, "a": 2}', b'{"contract": "x"}',
    b" " * (MAX_RESPONSE + 5),
], ids=["empty", "html", "list", "null", "binary", "deep", "twice", "contract", "oversized"])
def test_unusable_answers(push, server, body):
    server.fault = lambda h, m: h.reply(200, body) or True
    code, out = push()
    assert code == 2 and out["error"] == "remote_unavailable" and "Nothing was uploaded" in out["message"]


@pytest.mark.parametrize("changes", [
    {"graph": None}, {"graph": {"nodes": -1}}, {"graph": {"nodes": True}}, {"graph": {"nodes": 0, "seed_key": 5}},
    {"limits": {}}, {"ontology": {"document": []}}, {"ontology": {"document": {}, "fingerprint": "sha256:0"}},
])
def test_incomplete_project_answers(push, server, changes):
    server.fault = lambda h, m: h.reply(200, _project(server, **changes)) or True
    code, out = push()
    assert code == 2 and out["error"] == "remote_unavailable" and not server.uploads


@pytest.mark.parametrize("answer", [
    {}, {"imported": {"nodes": 6, "edges": 6}, "created": 5, "replaced": [], "unchanged": 0},
    {"imported": {"nodes": 6, "edges": 6}, "created": 5, "replaced": ["elsewhere"], "unchanged": 0},
])
def test_an_upload_answer_that_does_not_add_up(push, server, answer):
    server.fault = lambda h, m: m == "POST" and (h.reply(200, answer) or True)
    code, out = push()
    assert code == 2 and "may or may not have been applied" in out["message"]


def test_remote_text_is_cleaned_and_capped(push, server):
    payload = {"error": "x", "message": f"\x1b[31m{TOKEN}\u202e" + "a" * 5000, "issues": [TOKEN, 5, *["i"] * 500]}
    server.fault = lambda h, m: h.reply(422, payload) or True
    code, out = push()
    assert code == 1 and "[token]" in out["issues"][0] and len(out["issues"]) == 51
    assert not any(c in out["issues"][0] for c in "\x1b\u202e") and len(out["issues"][0]) < 400


def test_a_protocol_error_that_echoes_the_token(push, server):
    def fault(handler, method):
        handler.wfile.write(f"NONSENSE {TOKEN}\r\n\r\n".encode())
        return True

    server.fault = fault
    code, out = push()
    assert code == 2 and "[token]" in out["detail"]


def test_size_limit_is_checked_before_the_upload(push, server):
    server.limit = 100
    for args in ([], ["--dry-run"]):
        code, out = push(*args)
        assert code == 1 and "too large" in out["message"]
    assert not server.uploads


def test_timeout(push, server):
    server.fault = lambda h, m: time.sleep(1.5) or True
    code, out = push("--timeout", "0.3")
    assert code == 2 and "within 0.3 seconds" in out["message"] and "Nothing was uploaded" in out["message"]


def test_a_trickling_remote_times_out(push, server):
    def trickle(handler, method):
        handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
        for _ in range(40):
            handler.wfile.write(b"X-A: b\r\n")
            time.sleep(0.05)
        return True

    server.fault = trickle
    started = time.monotonic()
    code, out = push("--timeout", "0.4")
    assert code == 2 and "within 0.4 seconds" in out["message"] and time.monotonic() - started < 1.5


def test_timeout_during_the_upload_leaves_the_outcome_open(push, server):
    server.fault = lambda h, m: m == "POST" and (time.sleep(1.5) or True)
    code, out = push("--timeout", "0.5")
    assert code == 2 and "may or may not have been applied" in out["message"]


def test_connection_refused(push):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    code, out = push(url=f"http://127.0.0.1:{port}/p")
    assert code == 2 and out["error"] == "remote_unavailable" and "Nothing was sent" in out["message"]


def test_https_to_a_server_without_tls_fails(push, server):
    code, out = push(url=server.url.replace("http:", "https:"))
    assert code == 2 and out["error"] == "remote_unavailable" and server.requests == []


# ------------------------------------------------------------ local side and configuration


def test_a_broken_local_graph_is_not_sent(tmp_path, ontology, server, monkeypatch):
    monkeypatch.setenv("MEMORY_REMOTE_TOKEN", TOKEN)
    db = JsonDriver(tmp_path / "bad.graph", ontology.identifier)
    db.ensure_schema(schema_for(ontology))
    db.write_meta(ontology.name, identity_of(ontology))
    options = ["--backend", "json", "--db", str(tmp_path / "bad.graph"), "push", "--remote", server.url]
    db.close()
    empty = CliRunner().invoke(main, options)
    assert empty.exit_code == 1 and "nothing to push" in json.loads(empty.stdout)["message"]
    db = JsonDriver(tmp_path / "bad.graph", ontology.identifier)
    db.write_node("Project", "p", {"title": "no summary"}, {}, replace_edges={})
    db.close()
    bad = CliRunner().invoke(main, options)
    assert bad.exit_code == 1 and json.loads(bad.stdout)["error"] == "validation_error"
    assert server.requests == []


@pytest.mark.parametrize("url", [
    "http://example.com/p", "http://127.0.0.1.example.com/p", "http://[::2]/p", "ftp://localhost/p", "localhost/p", "https://",
    "https://u:hunter2@example.com/p", "http://127.0.0.1@example.com/p", "https://example.com/p?t=hunter2",
    "https://example.com/#hunter2", "https://example.com/a b", "https://example.com:99999/p", "https://exämple.com/p",
    "https://example.com\\@localhost/p", "https://[bad/p",
])
def test_urls_that_are_refused(push, server, url):
    code, out = push(url=url)
    assert code == 1 and out["error"] == "usage_error" and "hunter2" not in json.dumps(out)


@pytest.mark.parametrize("url", ["http://localhost:1/p", "http://127.0.0.1/p", "http://[::1]:80/p", "https://example.com"])
def test_urls_that_are_accepted(url):
    Remote(url, TOKEN)


def test_missing_configuration(local, server, monkeypatch):
    def run(*args):
        result = CliRunner().invoke(main, [*local[0], "push", *args])
        assert result.exit_code == 1
        return json.loads(result.stdout)["message"]

    assert "MEMORY_REMOTE_TOKEN" in run("--remote", server.url)
    monkeypatch.setenv("MEMORY_REMOTE_TOKEN", "se cret\r\nX: y")
    message = run("--remote", server.url)
    assert "MEMORY_REMOTE_TOKEN" in message and "cret" not in message
    monkeypatch.setenv("MEMORY_REMOTE_TOKEN", TOKEN)
    assert "MEMORY_REMOTE_URL" in run()


# ------------------------------------------------------------ end to end


@pytest.mark.parametrize("backend, remote_backend", [("ladybug", "json"), ("json", "ladybug")])
def test_end_to_end_with_the_real_command(tmp_path, ontology, backend, remote_backend):
    here, there = tmp_path / "here", tmp_path / "there"
    text = fill(here, backend, ontology)
    env = {**os.environ, "MEMORY_REMOTE_TOKEN": TOKEN, "PYTHONIOENCODING": "utf-8"}

    def mem(kind, path, *args):
        done = subprocess.run([sys.executable, "-m", "memory_engine.cli", "--backend", kind, "--db", str(path), *args],
                              capture_output=True, env=env, timeout=60)
        assert TOKEN.encode() not in done.stdout + done.stderr
        return done

    db = DRIVERS[remote_backend](there, ontology.identifier)
    db.ensure_schema(schema_for(ontology))
    db.write_meta(ontology.name, identity_of(ontology))
    with ReferenceServer(db, ontology, TOKEN) as server:
        before = mem(backend, here, "export").stdout
        checked = mem(backend, here, "push", "--remote", server.url, "--dry-run")
        assert checked.returncode == 0 and not server.uploads, checked.stdout
        server.drop_next_response = True
        assert mem(backend, here, "push", "--remote", server.url).returncode == 2
        repeated = mem(backend, here, "push", "--remote", server.url)
        assert repeated.returncode == 0 and json.loads(repeated.stdout)["outcome"] == "already_pushed"
    db.close()
    assert mem(remote_backend, there, "export").stdout == before == text.encode()
    assert mem(backend, here, "export").stdout == before
    assert mem(backend, here, "set", "task", "title", "Still local").returncode == 0  # the local graph stays in use
