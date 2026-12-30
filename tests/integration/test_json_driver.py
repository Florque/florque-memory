"""The JSON backend: engine behaviour, the files it writes, what git does to them, and locking."""

import json
import os
import subprocess
import sys
import textwrap
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from click.testing import CliRunner
from conftest import build_project

from memory_engine.cli import main
from memory_engine.config import Settings
from memory_engine.core.engine import OntologyEngine
from memory_engine.core.errors import (
    DatabaseBusyError,
    DatabaseError,
    DatabaseUnavailableError,
    NotFoundError,
    OntologyMismatchError,
    QueryError,
    ValidationError,
)
from memory_engine.core.parser import parse_ontology
from memory_engine.core.schema import schema_for
from memory_engine.database import open_driver
from memory_engine.database.json_driver import JsonDriver, file_name


@pytest.fixture
def root(tmp_path):
    return tmp_path / "repo" / "memory.graph"


@pytest.fixture
def use(ontology, root):
    """`with use() as engine:` opens the graph the way the CLI does, and closes it again."""
    from contextlib import contextmanager

    @contextmanager
    def opened(read_only=False, path=None):
        settings = Settings.from_env(db_path=str(path or root), backend="json")
        driver = open_driver(settings, ontology, lock_timeout=0.2, read_only=read_only)
        try:
            yield OntologyEngine(ontology, driver)
        finally:
            driver.close()

    return opened


def files(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# ------------------------------------------------------------ files


def test_reopen_keeps_types_and_bytes(use, root):
    with use() as engine:
        ids = build_project(engine)
        engine.remember("Goal", {"id": ids["objective"], "due": "2027-03-31"})
        engine.remember("Actor", {"id": "alex", "title": "Алекс \u2028 \"x\"\nnew line", "summary": "s", "kind": "person",
                                  "member_of": [{"id": ids["project"], "role": "admin"}]})
        before = (engine.db.find_nodes(), engine.db.edges())
    written = files(root)
    with use() as engine:
        assert sorted(before[0], key=lambda n: n.id) == sorted(engine.db.find_nodes(), key=lambda n: n.id)
        assert len(before[1]) == len(engine.db.edges()) and all(e in before[1] for e in engine.db.edges())
        props = engine.db.get_nodes([ids["objective"]])[ids["objective"]].props
        assert type(props["due"]) is date and props["created_at"].tzinfo == UTC
        assert engine.validate()["valid"]
    assert files(root) == written  # opening read-write changes nothing


def test_small_change_is_a_small_diff(use, root):
    with use() as engine:
        ids = build_project(engine)
    before = files(root)
    with use() as engine:
        engine.remember("WorkItem", {"id": ids["task"], "title": "Renamed"})
    after = files(root)
    changed = [name for name in after if after[name] != before.get(name)]
    assert changed == [f"nodes/{ids['task']}.json"]
    old, new = (set(f[changed[0]].decode().splitlines()) for f in (before, after))
    assert {line.split('"')[1] for line in new - old} == {"title", "updated_at"}


def test_every_kind_of_id_gets_its_own_file(use, root):
    ids = ["a", "A", "a/b", "a b", "../../etc", "задача", "nul", ".hidden", "x" * 300, "a.b", "A~b"]
    with use() as engine:
        for i in ids:
            engine.remember("Project", {"id": i, "title": i[:20], "summary": "s"})
    assert len({file_name(i).lower() for i in ids}) == len(ids)
    assert len(list((root / "nodes").iterdir())) == len(ids)
    with use() as engine:
        assert set(engine.db.get_nodes(ids)) == set(ids)


def test_values_match_ladybug(tmp_path):
    """The same writes read back equal from both embedded backends."""
    from memory_engine.database.ladybug_driver import LadybugDriver

    ontology = parse_ontology({
        "id": "t", "name": "t",
        "slots": {"id": {"identifier": True}, "text": {}, "tags": {"multivalued": True}, "score": {"range": "float"},
                  "n": {"range": "integer"}, "ok": {"range": "boolean"}, "at": {"range": "datetime"},
                  "days": {"range": "date", "multivalued": True},
                  "mixed": {"any_of": [{"range": "integer"}, {"range": "float"}, {"range": "string"}]}},
        "classes": {"A": {"slots": ["id", "text", "tags", "score", "n", "ok", "at", "days", "mixed"]}},
    })
    zone = timezone(timedelta(hours=3))
    results = []
    for driver in (LadybugDriver(tmp_path / "a.lbdb"), JsonDriver(tmp_path / "a.graph")):
        engine = OntologyEngine(ontology, driver)
        engine.init()
        for i, mixed in enumerate([5, 1.5, "x"]):
            engine.remember("A", {
                "id": f"a{i}", "text": "", "tags": ["x", "y z"], "score": 2, "n": 0, "ok": False,
                "at": datetime(2027, 1, 1, 12, tzinfo=zone), "days": ["2027-01-01"], "mixed": mixed,
            })
        engine.remember("A", {"id": "empty", "tags": [], "score": "inf"})
        assert [n["id"] for n in engine.search("x,Y")] == ["a2", "a1", "a0"]
        results.append({
            n.id: {k: v for k, v in n.props.items() if k not in ("created_at", "updated_at")}
            for n in driver.find_nodes()
        })
        driver.close()
    assert results[0] == results[1]
    assert {k: type(v) for k, v in results[0]["a0"].items()} == {k: type(v) for k, v in results[1]["a0"].items()}


def test_rejected_writes_change_no_file(use, root):
    with use() as engine:
        ids = build_project(engine)
        before = files(root)
        with pytest.raises(ValidationError):
            engine.remember("WorkItem", {"id": "bad", "title": "t", "summary": "s", "kind": "task",
                                         "part_of": ids["project"]})
        with pytest.raises(NotFoundError):
            engine.db.write_node(ids["task"], "WorkItem", {"title": "x"}, {}, {"PART_OF": [("missing", {})]})
        with pytest.raises(ValidationError, match="is a Project"):
            engine.db.write_node(ids["project"], "Actor", {"title": "x"}, {}, {})
        assert engine.db.get_nodes([ids["task"]])[ids["task"]].props["title"] == "Build step 1"
        assert files(root) == before


def test_a_file_changed_behind_an_open_graph_is_not_overwritten(use, root):
    with use() as engine:
        engine.remember("Project", {"id": "p", "title": "P", "summary": "s"})
        path = root / "nodes" / "p.json"
        edited = path.read_text(encoding="utf-8").replace('"P"', '"From git"')
        path.write_text(edited, encoding="utf-8")
        with pytest.raises(DatabaseError, match="changed on disk"):
            engine.remember("Project", {"id": "p", "title": "Mine"})
        assert path.read_text(encoding="utf-8") == edited


def test_interrupted_import_is_recovered(use, root):
    with use() as engine:
        ids = build_project(engine)
    (root / "nodes").rename(root / ".nodes-old")  # the process died between the two renames
    (root / ".staging").mkdir()
    with use(read_only=True) as engine:
        assert engine.db.get_nodes([ids["task"]])
    with use() as engine:
        assert engine.db.get_nodes([ids["task"]])
    assert sorted(p.name for p in root.iterdir()) == [".gitignore", ".lock", "memory.json", "nodes"]


# ------------------------------------------------------------ damaged files


@pytest.mark.parametrize(("damage", "reason"), [
    (lambda t: "<<<<<<< HEAD\n" + t + "=======\n" + t + ">>>>>>> other\n", "unresolved git merge conflicts"),
    (lambda t: t[:40], "not valid JSON"),
    (lambda t: "", "not valid JSON"),
    (lambda t: t.replace('"title"', '"title": "one",\n    "title"'), "duplicate key `title`"),
    (lambda t: t.replace('"class"', '"klass"'), "exactly `id`, `class`"),
    (lambda t: t.replace('"id": "p"', '"id": "q"'), "must be named q.json"),
    (lambda t: t.replace("$datetime", "$when"), r"`created_at`: unknown value"),
])
def test_damaged_node_file_is_named(use, root, damage, reason):
    with use() as engine:
        engine.remember("Project", {"id": "p", "title": "P", "summary": "s"})
        engine.remember("Project", {"id": "other", "title": "P", "summary": "s"})
    path = root / "nodes" / "p.json"
    path.write_text(damage(path.read_text(encoding="utf-8")), encoding="utf-8")
    before = files(root)
    with pytest.raises(DatabaseError, match=reason) as exc, use():
        pass
    assert str(path) in exc.value.message
    assert files(root) == before
    result = CliRunner().invoke(main, ["--backend", "json", "--db", str(root), "validate"])
    assert result.exit_code == 2 and str(path) in json.loads(result.output)["message"]


def test_damaged_meta_file_is_named(use, root):
    with use() as engine:
        engine.remember("Project", {"id": "p", "title": "P", "summary": "s"})
    meta = root / "memory.json"
    text = meta.read_text(encoding="utf-8")
    meta.write_text("<<<<<<< a\n" + text, encoding="utf-8")
    with pytest.raises(DatabaseError, match=r"memory\.json has unresolved git merge"), use():
        pass
    meta.write_text(text.replace('"version": 1', '"version": 2'), encoding="utf-8")
    with pytest.raises(DatabaseError, match="format version 2"), use():
        pass
    meta.unlink()  # must not be recreated: that would accept the nodes under any identity
    with pytest.raises(DatabaseUnavailableError, match="Restore memory.json"), use():
        pass
    assert not meta.exists()


def test_edge_to_a_missing_node_is_reported_by_validate(use, root):
    with use() as engine:
        ids = build_project(engine)
        engine.remember("WorkItem", {"id": "t2", "title": "T", "summary": "s", "kind": "task", "part_of": ids["epic"],
                                     "depends_on": [ids["task"]]})
    (root / "nodes" / f"{ids['task']}.json").unlink()
    with use() as engine:
        result = engine.validate()
        assert result["issues"] == [{"id": "t2", "class": "WorkItem",
                                     "issue": f"`depends_on` target `{ids['task']}` does not exist"}]
        assert engine.get("t2")["node"]["id"] == "t2" and engine.context("t2")["links"] is not None
    with use(read_only=True) as engine, pytest.raises(QueryError, match="broken edges"):
        engine.query("MATCH (n:WorkItem) RETURN n.id")
    with use() as engine:
        engine.unlink("t2", "depends_on", ids["task"])
        assert engine.validate()["valid"]


# ------------------------------------------------------------ git


def git(repo, *args, ok=True):
    out = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=repo, capture_output=True, text=True, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull},
    )
    assert not ok or out.returncode == 0, out.stdout + out.stderr
    return out


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)


def branches(repo, use, ours, theirs):
    """Commit a graph, apply `theirs` on a branch and `ours` on main, then merge. Returns (merge result, ids)."""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    with use() as engine:
        ids = build_project(engine)
        engine.remember("WorkItem", {"id": "task2", "title": "T2", "summary": "s", "kind": "task",
                                     "part_of": ids["epic"]})
    commit(repo, "base")
    git(repo, "checkout", "-qb", "feature")
    with use() as engine:
        theirs(engine, ids)
    commit(repo, "theirs")
    git(repo, "checkout", "-q", "main")
    with use() as engine:
        ours(engine, ids)
    commit(repo, "ours")
    return git(repo, "merge", "feature", "-m", "merge", ok=False), ids


def add(node_id):
    return lambda e, ids: e.remember("WorkItem", {"id": node_id, "title": node_id, "summary": "s", "kind": "task",
                                                  "part_of": ids["epic"]})


def edit(key, **props):
    return lambda e, ids: e.remember("WorkItem", {"id": ids.get(key, key), **props})


def test_git_tracks_only_the_graph(use, root):
    repo = root.parent
    repo.mkdir()
    git(repo, "init", "-q")
    with use() as engine:
        engine.remember("Project", {"id": "p", "title": "P", "summary": "s"})
        (root / "nodes" / ".p.json.tmp-1234").write_text("x")
        listed = git(repo, "status", "--porcelain", "-uall").stdout.split()
    assert [f for f in listed if f != "??"] == [f"{root.name}/.gitignore", f"{root.name}/memory.json",
                                                f"{root.name}/nodes/p.json"]


@pytest.mark.parametrize(("ours", "theirs"), [
    (add("new-a"), add("new-b")),  # neighbours in sort order: the case a single sorted file conflicts on
    (edit("task", title="Ours"), edit("task2", title="Theirs")),
    (add("new-a"), edit("task", title="Theirs")),
])
def test_git_merges_changes_to_different_nodes(use, root, ours, theirs):
    merged, ids = branches(root.parent, use, ours, theirs)
    assert merged.returncode == 0, merged.stdout
    with use() as engine:
        assert engine.validate()["valid"]
        titles = {n.props["title"] for n in engine.db.find_nodes()}
    assert titles & {"new-a", "Ours"} and titles & {"new-b", "Theirs"}
    assert git(root.parent, "status", "--porcelain").stdout == ""


def test_git_conflict_on_one_node_is_reported(use, root):
    merged, ids = branches(root.parent, use, edit("task", title="Ours"), edit("task", title="Theirs"))
    path = root / "nodes" / f"{ids['task']}.json"
    assert merged.returncode == 1 and "CONFLICT" in merged.stdout
    with pytest.raises(DatabaseError, match="unresolved git merge conflicts") as exc, use():
        pass
    assert str(path) in exc.value.message
    git(root.parent, "checkout", "--theirs", str(path))
    with use() as engine:
        assert engine.db.get_nodes([ids["task"]])[ids["task"]].props["title"] == "Theirs"


def test_git_merge_can_leave_a_broken_edge(use, root):
    def delete(engine, ids):  # the engine has no delete; a person can still remove a file
        (root / "nodes" / "task2.json").unlink()

    merged, ids = branches(root.parent, use, edit("task", depends_on=["task2"]), delete)
    assert merged.returncode == 0, merged.stdout
    with use() as engine:
        assert [i["issue"] for i in engine.validate()["issues"]] == ["`depends_on` target `task2` does not exist"]


# ------------------------------------------------------------ opening


def test_identity_is_enforced(use, root, ontology):
    with use() as engine:
        engine.remember("Project", {"id": "p", "title": "P", "summary": "s"})
    before = files(root)
    result = CliRunner().invoke(main, ["--backend", "json", "--db", str(root), "--ontology", "architecture", "init"])
    assert result.exit_code == 2 and json.loads(result.output)["error"] == "ontology_mismatch"
    from dataclasses import replace

    with pytest.raises(OntologyMismatchError):
        open_driver(Settings.from_env(db_path=str(root), backend="json"), replace(ontology, name="other"))
    assert files(root) == before


def test_wrong_kind_of_path_is_refused(use, tmp_path, ontology):
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "main.py").write_text("x")
    with pytest.raises(DatabaseUnavailableError, match="not a JSON graph"), use(path=folder):
        pass
    assert [p.name for p in folder.iterdir()] == ["main.py"]
    with pytest.raises(DatabaseUnavailableError, match="is a file"), use(path=folder / "main.py"):
        pass
    with pytest.raises(DatabaseUnavailableError, match="json backend"):
        open_driver(Settings.from_env(db_path=str(folder), backend="ladybug"), ontology)


def test_read_only_open(use, root):
    with pytest.raises(DatabaseUnavailableError, match="No graph exists"), use(read_only=True):
        pass
    assert not root.exists()
    with use() as engine:
        build_project(engine)
    with use(read_only=True) as engine:
        with pytest.raises(DatabaseError, match="read-only"):
            engine.remember("Project", {"id": "x", "title": "P", "summary": "s"})
        with use() as writer:  # a loaded reader does not hold up a writer
            writer.remember("Project", {"id": "y", "title": "P", "summary": "s"})


def test_cypher_reads_and_refuses_writes(use, root):
    with use() as engine:
        ids = build_project(engine)
        with pytest.raises(QueryError, match="read-only connection"):
            engine.query("MATCH (w:WorkItem) RETURN w.id")
    before = files(root)
    with use(read_only=True) as engine:
        result = engine.query("MATCH (:WorkItem {id: $t})-[:PART_OF*1..5]->(p:Project) RETURN p.id AS id",
                              {"t": ids["task"]})
        assert result["backend"] == "json" and result["rows"] == [[ids["project"]]]
        for write in (
            "CREATE (x:WorkItem {id: 'sneaky'}) RETURN x",
            "MERGE (x:WorkItem {id: 'sneaky'}) RETURN x",
            "MATCH (w:WorkItem) SET w.title = 'x' RETURN w",
            "MATCH (w:WorkItem) DETACH DELETE w RETURN 1",
        ):
            with pytest.raises(QueryError, match="(?i)read.only"):
                engine.query(write)
        assert engine.query("MATCH (w:WorkItem) WHERE w.id = 'sneaky' OR w.title = 'x' RETURN w.id")["rows"] == []
        folder = engine.db._view[0].name
        assert os.path.isdir(folder)
    assert not os.path.exists(folder)
    assert files(root) == before


def test_locked_by_another_process(use, root):
    with use():
        script = textwrap.dedent(f"""
            from memory_engine.core.errors import DatabaseBusyError
            from memory_engine.database.json_driver import JsonDriver
            for read_only in (False, True):
                try:
                    JsonDriver({str(root)!r}, lock_timeout=0.3, read_only=read_only)
                except DatabaseBusyError as exc:
                    print(exc.code)
        """)
        out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
        assert out.stdout.split() == ["database_busy", "database_busy"], out.stderr
        with pytest.raises(DatabaseBusyError), use():
            pass
    with use():
        pass  # released on close


def test_concurrent_processes_lose_no_write(use, root):
    with use():
        pass
    script = textwrap.dedent(f"""
        import sys
        from memory_engine.database.json_driver import JsonDriver
        for i in range(10):
            drv = JsonDriver({str(root)!r}, lock_timeout=30)
            n = drv.get_nodes(["counter"])
            count = n["counter"].props["n"] if n else 0
            drv.write_node("counter", "Project", {{"n": count + 1}}, {{}}, {{}})
            drv.close()
    """)
    workers = [subprocess.Popen([sys.executable, "-c", script]) for _ in range(4)]
    assert [w.wait(timeout=60) for w in workers] == [0] * 4
    with use() as engine:
        assert engine.db.get_nodes(["counter"])["counter"].props["n"] == 40


def test_memory_graph_writes_nothing(ontology, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    driver = JsonDriver()
    driver.ensure_schema(schema_for(ontology))
    build_project(OntologyEngine(ontology, driver))
    assert len(driver.find_nodes()) == 6 and list(tmp_path.iterdir()) == []


# ------------------------------------------------------------ choosing the backend


def test_project_manifest_selects_json_and_the_skill_keeps_it(tmp_path, monkeypatch):
    from memory_engine.config import load_manifest
    from memory_engine.core.skill import build_project_skill

    monkeypatch.delenv("MEMORY_PROJECT", raising=False)
    manifest = tmp_path / "project.yaml"
    manifest.write_text("name: payments\nbackend: json\ndb: ./graph/payments.graph\n", encoding="utf-8")
    db = tmp_path / "graph" / "payments.graph"

    def mem(*args, project=manifest):
        result = CliRunner().invoke(main, ["--project", str(project), *args])
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    shown = mem("db-path")
    assert (shown["backend"], shown["path"], shown["exists"]) == ("json", str(db), False)
    mem("remember", "Project", "-p", "id=p", "-p", "title=P", "-p", "summary=s")
    assert (db / "nodes" / "p.json").is_file() and mem("db-path")["exists"] is True

    skill = build_project_skill(manifest, tmp_path / "skill", db_path=str(db))
    copied = load_manifest(skill / "references" / "project.yaml")
    assert copied.backend == "json" and copied.db == str(db)
    assert mem("get", "p", project=skill / "references" / "project.yaml")["node"]["id"] == "p"
