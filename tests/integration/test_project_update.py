"""`mem project update` on installed projects, run the way agents and people run it, on both embedded storages."""

import hashlib
import json
import os
import shutil
import subprocess
import sys

import pytest
import yaml
from click.testing import CliRunner

from fakes import fake_cli
from memory_engine import cli, installer, project_update
from memory_engine.config import bundled_ontologies
from memory_engine.core.errors import DatabaseBusyError, MemoryEngineError

pytestmark = pytest.mark.ladybug

ONTOLOGY = {
    "id": "https://x/notes", "name": "notes", "default_range": "string",
    "enums": {"Kind": {"permissible_values": {"idea": {}, "fact": {}}}},
    "slots": {
        "id": {"identifier": True}, "title": {"required": True}, "kind": {"range": "Kind"}, "rank": {},
        "about": {"range": "Topic", "annotations": {"edge": True}},
    },
    "classes": {
        "Topic": {"slots": ["id", "title"]},
        "Note": {"slots": ["id", "title", "kind", "rank", "about"]},
        "Unused": {"slots": ["id", "title"]},
    },
}


class Project:
    def __init__(self, folder, storage):
        self.folder, self.storage = folder, storage
        self.source = folder / "notes.yaml"
        self.manifest = folder / ".agents" / "memory" / "project.yaml"
        self.skill = folder / ".agents" / "skills" / "shop-memory"
        self.db = folder / ".agents" / "memory" / ("shop.graph" if storage == "json" else "shop.lbdb")

    def install(self, *args):
        self.folder.mkdir()
        self.write(ONTOLOGY)
        result = CliRunner().invoke(
            installer.main, ["--dir", str(self.folder), "--storage", self.storage, "--yes", *map(str, args)]
        )
        assert result.exit_code == 0, result.output

    def write(self, ontology):
        self.source.write_text(yaml.safe_dump(ontology, sort_keys=False), encoding="utf-8")

    def edit(self, change):
        ontology = json.loads(json.dumps(ONTOLOGY))
        change(ontology)
        self.write(ontology)

    def mem(self, *args, code=0, cwd=None):
        """The generated wrapper, from an unrelated folder."""
        done = subprocess.run(
            [str(self.skill / "scripts" / "mem"), *map(str, args)], capture_output=True, text=True, cwd=cwd or "/"
        )
        assert done.returncode == code, done.stdout + done.stderr
        return json.loads(done.stdout)

    def state(self):
        """Content of everything an update may touch; lock files aside."""
        roots = [self.folder / ".agents", self.folder / ".cursor"]
        return {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for root in roots for p in sorted(root.rglob("*")) if p.is_file() and p.name != ".lock"
        }


@pytest.fixture(params=["ladybug", "json"])
def blank(request, tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "install_cli", fake_cli)
    monkeypatch.delenv("MEMORY_PROJECT", raising=False)
    return Project(tmp_path / "shop", request.param)


@pytest.fixture
def project(blank):
    blank.install("--work", blank.source)
    blank.mem("remember", "Topic", "-p", "id=t", "-p", "title=T")
    blank.mem("remember", "Note", "-p", "id=n", "-p", "title=N", "-p", "kind=idea", "-p", "about=t", "-p", "rank=high")
    return blank


def refused(project, *args):
    before = project.state()
    for extra in (["--dry-run"], []):
        error = project.mem("project", "update", *args, *extra, code=1)
        assert project.state() == before
    assert project.mem("get", "n")["node"]["title"] == "N"
    return error


def test_editing_the_source_and_running_without_arguments(project):
    before = project.mem("get", "n")

    def grow(o):
        o["enums"]["Kind"]["permissible_values"]["question"] = {}
        o["slots"]["due"] = {"range": "date"}
        o["classes"]["Note"]["slots"].append("due")
        o["classes"]["Source"] = {"slots": ["id", "title"]}

    project.edit(grow)
    state = project.state()
    plan = project.mem("project", "update", "--dry-run")
    assert project.state() == state
    assert plan["dry_run"] is True and plan["entries"] == {"nodes": 2, "edges": 1}
    assert plan["ontology_changes"] == [
        "class `Source` added", "slot `due` added in Note", "value `question` added in Kind",
    ]
    assert "error" in project.mem("remember", "Source", "-p", "title=S", code=1)

    done = project.mem("project", "update")
    assert done["status"] == "success" and done["ontology_changes"] == plan["ontology_changes"]
    assert project.mem("get", "n") == before
    assert project.mem("validate")["valid"]
    project.mem("remember", "Source", "-p", "id=s", "-p", "title=S")
    project.mem("remember", "Note", "-p", "id=n2", "-p", "title=Q", "-p", "kind=question", "-p", "due=2027-01-31")
    assert "Source" in (project.skill / "references" / "ontology.md").read_text()
    assert "question" in (project.skill / "references" / "work.yaml").read_text()
    assert (project.folder / ".claude" / "skills" / "shop-memory" / "SKILL.md").is_file()
    assert project.mem("project", "update")["ontology_changes"] == []


def test_guidance_and_agent_files_are_regenerated(project):
    rule = project.folder / ".cursor" / "rules" / "shop-memory.mdc"
    mcp = project.folder / ".cursor" / "mcp.json"
    good = rule.read_text()
    rule.write_text(good + "stale")
    mcp.unlink()
    (project.skill / "SKILL.md").write_text("stale")
    manifest = project.manifest.read_bytes()
    project.mem("project", "update")
    assert rule.read_text() == good and "shop-memory" in json.loads(mcp.read_text())["mcpServers"]
    guide = (project.skill / "SKILL.md").read_text()
    assert "mem project update --dry-run" in guide and str(project.source) in guide
    assert project.manifest.read_bytes() == manifest


def test_agents_that_were_not_set_up_stay_out(blank):
    blank.install("--work", blank.source, "--agents", "codex")
    blank.mem("project", "update")
    assert not (blank.folder / ".claude").exists() and not (blank.folder / ".cursor").exists()


@pytest.mark.parametrize(("change", "issue"), [
    (lambda o: (o["classes"].pop("Topic"), o["slots"].pop("about"), o["classes"]["Note"]["slots"].remove("about")),
     "label Topic is not a concrete class"),
    (lambda o: o["enums"]["Kind"]["permissible_values"].pop("idea"), "`idea` is not a valid Kind"),
    (lambda o: (o["slots"].update(owner={"required": True}), o["classes"]["Note"]["slots"].append("owner")),
     "`owner` is required"),
    (lambda o: o["classes"]["Note"]["slots"].remove("rank"), "`rank` is not a property of Note"),
    (lambda o: o["slots"]["rank"].update(range="integer"), "rank"),
])
def test_a_change_that_entries_do_not_fit_is_refused(project, change, issue):
    project.edit(change)
    error = refused(project)
    assert error["error"] == "validation_error" and "Nothing was changed" in error["message"]
    assert any(issue in i for i in error["issues"])


def test_an_unused_class_can_go(project):
    project.edit(lambda o: o["classes"].pop("Unused"))
    assert project.mem("project", "update")["ontology_changes"] == ["class `Unused` removed"]
    assert project.mem("validate")["valid"]


@pytest.mark.parametrize(("change", "code"), [({"name": "other"}, 2), ({"surprise": 1}, 1)])
def test_renamed_or_invalid_ontology_is_refused(project, change, code):
    project.edit(lambda o: o.update(change))
    before = project.state()
    project.mem("project", "update", code=code)
    assert project.state() == before and project.mem("validate")["valid"]


def test_issues_from_before_do_not_block_an_update(project):
    if project.storage != "json":
        pytest.skip("a hand edit needs text files")
    node = project.db / "nodes" / "n.json"
    node.write_text(node.read_text().replace('"idea"', '"gone"'))
    project.edit(lambda o: o["enums"]["Kind"]["permissible_values"].update(question={}))
    assert "`gone` is not a valid Kind" in project.mem("project", "update")["existing_issues"][0]


# ---------------------------------------------------------------- domains


@pytest.fixture
def work_only(blank):
    blank.install()
    blank.mem("remember", "Project", "-p", "id=n", "-p", "title=N", "-p", "summary=S")
    return blank


def test_adding_a_domain_with_bridges(work_only):
    before = work_only.mem("get", "n")
    state = work_only.state()
    assert work_only.mem("project", "update", "--domain", "architecture", "--dry-run")["domain_added"] == "architecture"
    assert work_only.state() == state

    done = work_only.mem("project", "update", "--domain", "architecture")
    assert done["domain_added"] == "architecture" and done["bridges"] == "workgraph-architecture"
    manifest = yaml.safe_load(work_only.manifest.read_text())
    assert manifest["domain"] == "architecture" and manifest["bridges"] == "workgraph-architecture"
    assert work_only.mem("get", "n") == before and work_only.mem("validate")["valid"]
    guide = work_only.mem("describe", "--format", "json")
    assert "dom_Component" in guide["classes"] and "WorkItem" in guide["classes"]
    work_only.mem("remember", "dom_System", "-p", "id=sys", "-p", "name=Sys", "-p", "description=S")
    work_only.mem(
        "remember", "Signal", "-p", "id=w", "-p", "title=W", "-p", "summary=S", "-p", "kind=metric",
        "-p", "part_of=n", "-p", "measures=sys",
    )
    assert work_only.mem("validate")["valid"]
    assert "domain_added" not in work_only.mem("project", "update")
    in_use = work_only.mem("project", "update", "--bridges", "none", code=1)
    assert any("MEASURES" in issue for issue in in_use["issues"])

    for args in (["--domain", "family_tree", "--bridges", "none"], ["--domain", "none"], ["--domain-prefix", "area"]):
        state = work_only.state()
        error = work_only.mem("project", "update", *args, code=2)
        assert error["error"] == "ontology_mismatch" and "can be added but not replaced" in error["issues"][-1]
        assert work_only.state() == state
    assert work_only.mem("validate")["valid"]


def test_catching_up_with_a_domain_added_on_another_computer(work_only, tmp_path):
    """The graph and the manifest arrive with git; the skill is local and still has the old ontology."""
    old_skill = tmp_path / "old-skill"
    shutil.copytree(work_only.skill, old_skill)
    work_only.mem("project", "update", "--domain", "architecture")
    shutil.rmtree(work_only.skill)
    old_skill.rename(work_only.skill)
    assert "run `mem project update`" in work_only.mem("get", "n", code=2)["issues"][-1]
    assert "class `dom_System` added" in work_only.mem("project", "update")["ontology_changes"]
    assert work_only.mem("get", "n")["node"]["title"] == "N"


def test_a_failure_while_switching_puts_everything_back(work_only, monkeypatch):
    def fail(*_):
        raise OSError("disk full")

    before = work_only.state()
    monkeypatch.setattr(project_update, "build_installed_skill", fail)
    with pytest.raises(MemoryEngineError, match="disk full"):
        project_update.update_project(work_only.folder, domain="architecture")
    after = work_only.state()
    if work_only.storage == "ladybug":  # the added tables stay; the ontology in use ignores them
        before.pop(str(work_only.db)), after.pop(str(work_only.db))
    assert after == before
    assert work_only.mem("get", "n")["node"]["title"] == "N"  # the old identity opens it again


def test_references_are_checked(work_only):
    copy = work_only.skill / "references" / "work.yaml"
    for args, message in [
        (["--work", "nope"], "neither a file nor a bundled ontology"),
        (["--domain", "workgraph"], "must be a different ontology"),
        (["--bridges", "workgraph-architecture"], "need a domain"),
        (["--domain", "architecture", "--domain-prefix", "a-b"], "letters and digits"),
        (["--work", copy], "is a generated copy"),
    ]:
        state = work_only.state()
        assert message in work_only.mem("project", "update", *args, code=1)["message"]
        assert work_only.state() == state


def test_customizing_a_bundled_ontology(work_only):
    mine = work_only.folder / "mine.yaml"
    mine.write_text(bundled_ontologies()["workgraph"].read_text().replace("  WorkKind:", "  Extra:\n    permissible_values: {a: {}}\n  WorkKind:"))
    done = work_only.mem("project", "update", "--work", mine)
    assert done["ontology_changes"] == ["enum `Extra` added"]
    kept = yaml.safe_load(work_only.manifest.read_text())["work"]
    assert kept == ("../../mine.yaml" if work_only.storage == "json" else str(mine.resolve()))


# ---------------------------------------------------------------- finding the project


def test_the_project_is_found_from_the_option_the_skill_and_the_folder(project, tmp_path, monkeypatch):
    def update(*args):
        result = CliRunner().invoke(cli.main, [*args])
        return result.exit_code, json.loads(result.output)

    dry = ["project", "update", "--dry-run"]
    monkeypatch.chdir(tmp_path)
    assert "No installed project" in update(*dry)[1]["message"]
    assert update(*dry, "--dir", str(project.folder))[0] == 0
    (project.folder / "src").mkdir()
    monkeypatch.chdir(project.folder / "src")
    assert update(*dry)[0] == 0
    monkeypatch.setenv("MEMORY_PROJECT", str(tmp_path / "hand-made.yaml"))
    assert "not in an installed project" in update(*dry)[1]["message"]
    assert "--dir" in update("--db", "x.lbdb", *dry)[1]["message"]


def test_a_busy_graph_is_reported(project, monkeypatch):
    module, name = ("json_driver", "JsonDriver") if project.storage == "json" else ("ladybug_driver", "LadybugDriver")
    code = (
        f"from memory_engine.database.{module} import {name}; d = {name}({str(project.db)!r}); "
        "print('open', flush=True); input()"
    )
    holder = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    connect = project_update.connect
    monkeypatch.setattr(project_update, "connect", lambda s, o, **k: connect(s, o, lock_timeout=0.1, **k))
    try:
        assert holder.stdout.readline() == "open\n"
        with pytest.raises(DatabaseBusyError):
            project_update.update_project(project.folder)
    finally:
        holder.communicate("\n")


def test_missing_parts_are_explained(project):
    moved = project.db.with_name("moved")
    project.db.rename(moved)
    with pytest.raises(MemoryEngineError, match="does not exist"):
        project_update.update_project(project.folder)
    moved.rename(project.db)
    os.remove(project.folder / ".agents" / "venv" / "bin" / "memory-engine")
    with pytest.raises(MemoryEngineError, match="not installed on this computer"):
        project_update.update_project(project.folder)


def test_another_ladybug_version_may_not_write_the_file(project, monkeypatch):
    monkeypatch.setattr(project_update, "version", lambda _: "0.0.1")
    if project.storage == "json":
        assert project_update.update_project(project.folder)["project"] == "shop"
        return
    with pytest.raises(MemoryEngineError, match="scripts/mem project update"):
        project_update.update_project(project.folder)
