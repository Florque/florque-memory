import json
import os
import shutil
import subprocess
import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import memory_engine
from fakes import fake_cli
from memory_engine import cli, installer

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "install_cli", fake_cli)
    folder = tmp_path / "my-shop"
    folder.mkdir()
    return folder


def run(lines):
    return CliRunner().invoke(installer.main, input="\n".join(lines) + "\n")


def run_flags(*args):
    """No input at all: any prompt aborts the run."""
    return CliRunner().invoke(installer.main, [str(a) for a in args], input="")


def manifest_of(project):
    return yaml.safe_load((project / ".agents" / "memory" / "project.yaml").read_text())


def mem(project, *args, name="my-shop"):
    """The generated wrapper, as an agent runs it."""
    wrapper = project / ".agents" / "skills" / f"{name}-memory" / "scripts" / "mem"
    done = subprocess.run([str(wrapper), *args], capture_output=True, text=True)
    return json.loads(done.stdout)


def test_full_project_install_puts_everything_under_agents(project):
    result = run([str(project), "", "2", "", "architecture", "", "", "claude,codex", "", "", "y"])
    assert result.exit_code == 0, result.output

    toolkit = project / ".agents"
    manifest = yaml.safe_load((toolkit / "memory" / "project.yaml").read_text())
    assert manifest == {
        "name": "my-shop", "work": "workgraph", "domain": "architecture", "domain_prefix": "dom",
        "bridges": "workgraph-architecture", "db": str(toolkit / "memory" / "my-shop.lbdb"),
    }

    skill = toolkit / "skills" / "my-shop-memory"
    assert (skill / "SKILL.md").is_file()
    wrapper = (skill / "scripts" / "mem").read_text()
    assert '"$skill_dir/../../venv/bin/memory-engine"' in wrapper
    assert "MEMORY_DB_PATH=" in wrapper and "my-shop.lbdb" in wrapper
    assert "exec memory-engine" not in wrapper  # never the global CLI

    # Claude reads .claude/skills only; the link is relative, so the project can move
    link = project / ".claude" / "skills" / "my-shop-memory"
    assert link.is_symlink()
    assert link.resolve() == skill.resolve()
    assert os.readlink(link) == os.path.relpath(skill, link.parent)

    # Codex and Pi read .agents/skills directly: no extra link, and nothing for Pi
    assert not (project / ".pi").exists()
    assert (toolkit / "venv" / "bin" / "memory-engine").is_file()
    assert "venv/" in (toolkit / ".gitignore").read_text()


def test_work_only_install_is_a_project_named_after_the_project(project):
    result = run([str(project), "", "", "pi", "", "", "y"])
    assert result.exit_code == 0, result.output
    skill = project / ".agents" / "skills" / "my-shop-memory"
    assert (skill / "SKILL.md").is_file()
    manifest = yaml.safe_load((project / ".agents" / "memory" / "project.yaml").read_text())
    assert manifest["name"] == "my-shop" and manifest["work"] == "workgraph" and "domain" not in manifest
    assert "MEMORY_PROJECT" in (skill / "scripts" / "mem").read_text()
    assert not (project / ".claude").exists()


@pytest.mark.parametrize("ontology", ["family_tree", "architecture", "file"])
def test_one_ontology_replaces_workgraph(project, tmp_path, ontology):
    if ontology == "file":
        ontology = str(tmp_path / "mine.yaml")
        (tmp_path / "mine.yaml").write_text(installer.resolve_ontology("family_tree").read_text())
    result = run([str(project), "", "3", ontology, "claude", "", "", "y"])
    assert result.exit_code == 0, result.output
    assert "Domain" not in result.output and "Bridges" not in result.output
    manifest = yaml.safe_load((project / ".agents" / "memory" / "project.yaml").read_text())
    assert manifest["work"] == ontology and "domain" not in manifest
    skill = (project / ".agents" / "skills" / "my-shop-memory" / "SKILL.md").read_text()
    assert "WorkItem" not in skill and "dom_" not in skill


def test_domain_must_differ_from_work(project):
    result = run([str(project), "", "2", "", "workgraph", "family_tree", "", "", "pi", "", "", "y"])
    assert result.exit_code == 0, result.output
    assert "must be a different ontology" in result.output
    manifest = yaml.safe_load((project / ".agents" / "memory" / "project.yaml").read_text())
    assert manifest["domain"] == "family_tree"


def test_wrong_answers_are_asked_again(project):
    result = run(["not-a-folder", str(project), "", "9", "3", "missing-ontology", "family_tree", "pi", "", "", "y"])
    assert result.exit_code == 0, result.output
    assert "is not a folder" in result.output
    assert "answer 1, 2, 3" in result.output
    assert "neither a file nor a bundled ontology" in result.output
    assert (project / ".agents" / "skills" / "my-shop-memory" / "SKILL.md").is_file()


def test_declining_the_summary_installs_nothing(project):
    result = run([str(project), "", "", "claude", "", "", "n"])
    assert result.exit_code == 0
    assert "Nothing was installed." in result.output
    assert not (project / ".agents").exists()


def test_existing_real_directory_is_not_replaced_by_a_link(project):
    (project / ".claude" / "skills" / "my-shop-memory").mkdir(parents=True)
    result = run([str(project), "", "", "claude", "", "", "y"])
    assert result.exit_code == 0, result.output
    assert "exists and is not a link; left alone" in result.output
    assert not (project / ".claude" / "skills" / "my-shop-memory").is_symlink()


def test_agents_and_database_answers_are_checked(project):
    assert installer._agents_check(" Claude, codex ,claude") == ("claude", "codex")
    with pytest.raises(ValueError, match="choose from"):
        installer._agents_check("windsurf")
    with pytest.raises(ValueError, match="end in .lbdb"):
        installer._database("memory.db", project)
    assert installer._database("memory/x.lbdb", project) == (project / "memory" / "x.lbdb").resolve()
    with pytest.raises(ValueError, match="letters and digits"):
        installer._prefix_check("bad-prefix")


# ---------------------------------------------------------------- flags and --yes


def test_yes_with_only_a_folder_takes_the_interactive_defaults(project, tmp_path):
    result = run_flags("--dir", project, "--yes")
    assert result.exit_code == 0, result.output
    by_flags = manifest_of(project)

    other = tmp_path / "asked" / "my-shop"
    other.mkdir(parents=True)
    assert run([str(other), "", "", "", "", "", "y"]).exit_code == 0
    asked = manifest_of(other)
    assert by_flags.pop("db") == str(project / ".agents" / "memory" / "my-shop.lbdb")
    asked.pop("db")
    assert by_flags == asked == {"name": "my-shop", "work": "workgraph"}
    assert (project / ".claude" / "skills" / "my-shop-memory").is_symlink()


def test_every_flag_reaches_the_manifest(project):
    result = run_flags(
        "--dir", project, "--name", "Flower Shop", "--work", "workgraph", "--domain", "architecture",
        "--domain-prefix", "arch", "--bridges", "none", "--agents", "codex", "--db", "data/shop.lbdb", "--yes",
    )
    assert result.exit_code == 0, result.output
    db = project / "data" / "shop.lbdb"
    assert manifest_of(project) == {
        "name": "Flower Shop", "work": "workgraph", "domain": "architecture", "domain_prefix": "arch", "db": str(db),
    }
    assert db.is_file()
    assert (project / ".agents" / "skills" / "flower-shop-memory" / "SKILL.md").is_file()
    assert not (project / ".claude").exists()


@pytest.mark.parametrize(("domain", "bridges"), [("architecture", "workgraph-architecture"), ("family_tree", None)])
def test_domain_without_bridges_gets_the_interactive_default(project, domain, bridges):
    result = run_flags("--dir", project, "--domain", domain, "--yes")
    assert result.exit_code == 0, result.output
    assert manifest_of(project).get("bridges") == bridges


def test_work_flag_alone_is_a_single_ontology(project):
    assert run_flags("--dir", project, "--work", "family_tree", "--yes").exit_code == 0
    assert manifest_of(project)["work"] == "family_tree" and "domain" not in manifest_of(project)


@pytest.mark.parametrize(("args", "message"), [
    ([], "--dir is required"),
    (["--dir", "/no/such/folder"], "is not a folder"),
    (["--dir", ".", "--name", " "], "must not be empty"),
    (["--dir", ".", "--work", "nope"], "neither a file nor a bundled ontology"),
    (["--dir", ".", "--domain", "workgraph"], "must be a different ontology"),
    (["--dir", ".", "--domain", "architecture", "--bridges", "nope"], "neither a file nor a bundled bridge set"),
    (["--dir", ".", "--bridges", "workgraph-architecture"], "--domain is required"),
    (["--dir", ".", "--domain-prefix", "x"], "--domain is required"),
    (["--dir", ".", "--domain", "architecture", "--domain-prefix", "a-b"], "letters and digits"),
    (["--dir", ".", "--agents", "emacs"], "choose from"),
    (["--dir", ".", "--db", "x.db"], "end in .lbdb"),
])
def test_yes_reports_missing_and_invalid_values(project, monkeypatch, args, message):
    monkeypatch.chdir(project)
    result = run_flags(*args, "--yes")
    assert result.exit_code != 0
    assert message in " ".join(result.output.split())
    assert not (project / ".agents").exists()


def test_flags_skip_only_their_own_question(project):
    args = ["--dir", str(project), "--domain", "architecture", "--agents", "pi"]
    # asked: name, work, prefix, bridges, storage, database, confirmation
    result = CliRunner().invoke(installer.main, args, input="shop\n\n\nnone\n\n\ny\n")
    assert result.exit_code == 0, result.output
    assert "Project folder (" not in result.output and "What should this memory keep" not in result.output
    assert "Domain ontology:" not in result.output and "Agents to set up" not in result.output
    assert manifest_of(project)["name"] == "shop" and "bridges" not in manifest_of(project)


def test_work_flag_still_asks_for_a_domain(project):
    args = ["--dir", str(project), "--work", "family_tree"]
    result = CliRunner().invoke(installer.main, args, input="\nnone\n\n\n\ny\n")
    assert result.exit_code == 0, result.output
    assert "Domain ontology" in result.output and "domain" not in manifest_of(project)


# ---------------------------------------------------------------- database


def test_fresh_install_initializes_the_database(project, monkeypatch):
    monkeypatch.setenv("MEMORY_DB_PATH", str(project / "elsewhere.lbdb"))  # the installer's answer wins
    monkeypatch.setenv("MEMORY_BACKEND", "neo4j")
    result = run_flags("--dir", project, "--yes")
    assert result.exit_code == 0, result.output
    assert "(created)" in result.output
    monkeypatch.delenv("MEMORY_DB_PATH")
    monkeypatch.delenv("MEMORY_BACKEND")
    info = mem(project, "db-path")
    assert info["exists"] is True and info["path"] == str(project / ".agents" / "memory" / "my-shop.lbdb")
    assert not (project / "elsewhere.lbdb").exists()
    # a read-only open refuses a database without tables or stamp
    assert mem(project, "query", "MATCH (p:Project) RETURN p.id")["status"] == "success"


def test_reinstall_keeps_the_data(project):
    assert run_flags("--dir", project, "--yes").exit_code == 0
    assert mem(project, "remember", "Project", "-p", "id=shop", "-p", "title=Shop", "-p", "summary=S")["status"] == "success"
    again = run_flags("--dir", project, "--yes")
    assert again.exit_code == 0, again.output
    assert "contents kept" in again.output
    assert mem(project, "get", "shop")["status"] == "success"


def test_identity_mismatch_is_readable_and_keeps_the_working_install(project):
    assert run_flags("--dir", project, "--yes").exit_code == 0
    before = manifest_of(project)
    result = run_flags("--dir", project, "--domain", "architecture", "--yes")
    assert result.exit_code == 1
    assert "created for a different ontology or project" in result.output
    assert "domain `architecture`" in result.output and "Traceback" not in result.output
    assert "mem project update --domain" in result.output
    assert manifest_of(project) == before
    assert not (project / ".agents" / "memory" / "project.new.yaml").exists()
    assert mem(project, "validate")["status"] == "success"


# ---------------------------------------------------------------- storage


def git(folder, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", "-C", str(folder), *identity, *args], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


def add_project_node(project, node_id="shop"):
    done = mem(project, "remember", "Project", "-p", f"id={node_id}", "-p", "title=Shop", "-p", "summary=S")
    assert done["status"] == "success", done


@pytest.mark.parametrize("answers", ["asked", "flags"])
def test_json_storage_reaches_the_manifest_and_the_skill(project, answers):
    if answers == "asked":
        result = run([str(project), "", "", "", "sqlite", "json", "", "y"])
        assert "choose ladybug or json" in result.output
    else:
        result = run_flags("--dir", project, "--storage", "json", "--yes")
    assert result.exit_code == 0, result.output
    assert manifest_of(project) == {"name": "my-shop", "work": "workgraph", "db": "my-shop.graph", "backend": "json"}
    add_project_node(project)
    info = mem(project, "db-path")
    assert info["backend"] == "json" and info["path"] == str(project / ".agents" / "memory" / "my-shop.graph")
    assert (project / ".agents" / "memory" / "my-shop.graph" / "nodes" / "shop.json").is_file()


@pytest.mark.parametrize(("args", "message"), [
    (["--storage", "neo4j"], "choose ladybug or json"),
    (["--storage", "json", "--db", "x.lbdb"], "end in .graph"),
    (["--db", "x.graph"], "end in .lbdb"),
])
def test_storage_flags_are_checked(project, args, message):
    result = run_flags("--dir", project, *args, "--yes")
    assert result.exit_code == 2 and message in " ".join(result.output.split())
    assert not (project / ".agents").exists()


@pytest.mark.parametrize("db", [None, "team/memory.graph"])
def test_json_graph_travels_with_a_git_clone(project, tmp_path, db):
    (project / "ontology").mkdir()
    (project / "ontology" / "work.yaml").write_text(installer.resolve_ontology("workgraph").read_text())
    git(project, "init", "-q")
    args = ["--storage", "json", "--work", project / "ontology" / "work.yaml", *(["--db", db] if db else [])]
    result = run_flags("--dir", project, *args, "--yes")
    assert result.exit_code == 0 and "warning" not in result.output, result.output
    assert manifest_of(project)["work"] == "../../ontology/work.yaml"
    add_project_node(project)
    (project / ".agents" / "memory" / "old.lbdb").touch()

    git(project, "add", "-A")
    committed = git(project, "diff", "--cached", "--name-only").splitlines()
    graph = db or ".agents/memory/my-shop.graph"
    assert {f"{graph}/memory.json", f"{graph}/nodes/shop.json", ".agents/memory/project.yaml"} <= set(committed)
    assert not [f for f in committed if "venv/" in f or f.startswith(".agents/skills") or ".lbdb" in f or f.endswith(".lock")]
    git(project, "commit", "-qm", "memory")

    clone = tmp_path / "elsewhere" / "another-name"
    clone.parent.mkdir()
    git(tmp_path, "clone", "-q", str(project), str(clone))
    again = run_flags("--dir", clone, "--yes")
    assert again.exit_code == 0 and "contents kept" in again.output, again.output
    assert mem(clone, "db-path")["path"] == str(clone / graph)
    assert mem(clone, "get", "shop")["status"] == "success"
    assert (clone / ".claude" / "skills" / "my-shop-memory" / "SKILL.md").is_file()
    assert git(clone, "status", "--porcelain") == ""  # installing on a second machine changes nothing shared


def test_json_warns_about_what_a_clone_would_miss(project, tmp_path):
    ontology = tmp_path / "outside.yaml"
    ontology.write_text(installer.resolve_ontology("workgraph").read_text())
    git(project, "init", "-q")
    (project / ".gitignore").write_text(".agents/\n")
    result = run_flags("--dir", project, "--storage", "json", "--work", ontology, "--yes")
    assert result.exit_code == 0, result.output
    assert f"warning: {ontology.resolve()} is outside the project" in result.output
    assert "warning: git ignores" in result.output


@pytest.mark.parametrize(("first", "second"), [("ladybug", "json"), ("json", "ladybug")])
def test_changing_the_storage_is_refused_and_the_described_steps_work(project, tmp_path, first, second):
    assert run_flags("--dir", project, "--storage", first, "--yes").exit_code == 0
    add_project_node(project)
    before = manifest_of(project)
    result = run_flags("--dir", project, "--storage", second, "--yes")
    text = " ".join(result.output.split())
    assert result.exit_code == 2 and "mem export" in text and "mem import" in text
    assert manifest_of(project) == before and mem(project, "get", "shop")["status"] == "success"

    snapshot = tmp_path / "memory.jsonl"
    assert mem(project, "export", "--out", str(snapshot))["nodes"] == 1
    old = Path(mem(project, "db-path")["path"])
    old.rename(tmp_path / old.name)
    assert run_flags("--dir", project, "--storage", second, "--yes").exit_code == 0
    assert mem(project, "import", str(snapshot))["status"] == "success"
    assert mem(project, "get", "shop")["status"] == "success" and mem(project, "db-path")["backend"] == second


# ---------------------------------------------------------------- running again


def test_yes_without_flags_keeps_every_earlier_answer(project, tmp_path):
    result = run_flags(
        "--dir", project, "--name", "Flower Shop", "--domain", "architecture", "--domain-prefix", "arch",
        "--bridges", "none", "--agents", "codex", "--storage", "json", "--db", "team/shop.graph", "--yes",
    )
    assert result.exit_code == 0, result.output
    before = manifest_of(project)
    again = run_flags("--dir", project, "--yes")
    assert again.exit_code == 0 and "contents kept" in again.output, again.output
    assert manifest_of(project) == before
    assert not (project / ".claude").exists() and not (project / ".cursor").exists()
    asked = run([str(project), "", "", "", "", "", "", "", "", "", "y"])
    assert asked.exit_code == 0, asked.output
    assert "already has a memory" in asked.output and manifest_of(project) == before


def test_yes_keeps_a_single_ontology(project, tmp_path):
    assert run_flags("--dir", project, "--work", "family_tree", "--yes").exit_code == 0
    assert run_flags("--dir", project, "--yes").exit_code == 0
    assert manifest_of(project)["work"] == "family_tree"


@pytest.mark.parametrize("how", ["moved", "copied"])
def test_a_moved_or_copied_project_uses_its_own_database(project, how):
    assert run_flags("--dir", project, "--yes").exit_code == 0
    add_project_node(project)
    other = project.with_name("other-place")
    shutil.copytree(project, other, symlinks=True)
    if how == "moved":
        shutil.rmtree(project)
    assert run_flags("--dir", other, "--yes").exit_code == 0
    assert mem(other, "db-path")["path"] == str(other / ".agents" / "memory" / "my-shop.lbdb")
    assert mem(other, "get", "shop")["status"] == "success"


@pytest.mark.parametrize("text", ["name: [", "name: x\nwork: [a]\n", "work: workgraph\n", "name: x\ncolour: red\n"])
def test_an_unusable_manifest_is_not_overwritten(project, text):
    manifest = project / ".agents" / "memory" / "project.yaml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(text)
    result = run_flags("--dir", project, "--yes")
    assert result.exit_code == 1 and str(manifest) in result.output and "Traceback" not in result.output
    assert manifest.read_text() == text


# ---------------------------------------------------------------- package source


def test_package_source(monkeypatch, tmp_path):
    assert installer.package_source() == ["-e", str(REPO)]
    monkeypatch.setattr(installer, "_source_checkout", lambda: None)  # running from a wheel
    assert installer.package_source() == [f"florque-memory=={version('florque-memory')}"]
    wheel = tmp_path / "x.whl"
    wheel.touch()
    monkeypatch.chdir(tmp_path)
    assert installer.package_source("x.whl") == [str(wheel.resolve())]
    assert installer.package_source("florque-memory==9.9") == ["florque-memory==9.9"]


def test_source_override_comes_from_the_environment(project, monkeypatch):
    seen = []
    monkeypatch.setattr(installer, "install_cli", lambda venv, source: (seen.append(source), fake_cli(venv, source)))
    monkeypatch.setenv(installer.SOURCE_ENV, "florque-memory==9.9")
    assert run_flags("--dir", project, "--yes").exit_code == 0
    assert seen == [["florque-memory==9.9"]]


def test_install_is_a_subcommand_that_needs_no_working_memory(project, monkeypatch):
    monkeypatch.setenv("MEMORY_PROJECT", "/no/such/manifest.yaml")
    result = CliRunner().invoke(cli.main, ["install", "--dir", str(project), "--yes"])
    assert result.exit_code == 0, result.output


def test_versions_agree():
    declared = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    assert memory_engine.__version__ == declared
    assert f'version="{declared}"' in (REPO / "install.sh").read_text()


# ---------------------------------------------------------------- install.sh


@pytest.fixture
def shell(tmp_path):
    """Runs install.sh with a `uv` that prints its arguments, in a session without a terminal."""
    stub = tmp_path / "bin" / "uv"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    stub.chmod(0o755)

    def run_shell(command, path=f"{stub.parent}:/usr/bin:/bin", **kwargs):
        return subprocess.run(command, capture_output=True, text=True, cwd=tmp_path, env={"PATH": path},
                              start_new_session=True, **kwargs)

    return run_shell


def test_install_sh_in_a_clone_runs_the_clone(shell):
    done = shell([str(REPO / "install.sh"), "--name", "a b"], stdin=subprocess.DEVNULL)
    assert done.stdout.splitlines() == ["run", "--project", str(REPO), "memory-install", "--name", "a b"]


def test_install_sh_piped_installs_the_pinned_release(shell):
    script = (REPO / "install.sh").read_text()
    done = shell(["sh", "-s", "--", "--name", "a b", "--yes"], input=script)
    assert done.stdout.splitlines() == [
        "tool", "run", "--python", ">=3.11", "--from", f"florque-memory=={memory_engine.__version__}",
        "florque-memory", "install", "--name", "a b", "--yes",
    ]


def test_install_sh_piped_without_a_terminal_asks_for_flags(shell):
    done = shell(["sh"], input=(REPO / "install.sh").read_text())
    assert done.returncode == 1 and "--yes" in done.stderr and not done.stdout


def test_install_sh_needs_uv(shell):
    done = shell(["sh", "-s", "--", "--yes"], path="/usr/bin:/bin", input=(REPO / "install.sh").read_text())
    assert done.returncode == 1 and "uv is required" in done.stderr
