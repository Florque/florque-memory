import os

import pytest
import yaml
from click.testing import CliRunner

from memory_engine import installer


def fake_cli(venv, repo):
    """Stands in for `uv venv` + `uv pip install`: only the shape of the project-local CLI."""
    (venv / "bin").mkdir(parents=True)
    exe = venv / "bin" / "memory-engine"
    exe.write_text("#!/bin/sh\necho fake\n")
    exe.chmod(0o755)
    (venv / "bin" / "python").write_text("")


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "install_cli", fake_cli)
    folder = tmp_path / "my-shop"
    folder.mkdir()
    return folder


def run(lines):
    return CliRunner().invoke(installer.main, input="\n".join(lines) + "\n")


def test_full_project_install_puts_everything_under_agents(project):
    result = run([str(project), "", "", "architecture", "", "", "claude,codex", "", "y"])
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
    result = run([str(project), "", "", "none", "pi", "", "y"])
    assert result.exit_code == 0, result.output
    skill = project / ".agents" / "skills" / "my-shop-memory"
    assert (skill / "SKILL.md").is_file()
    manifest = yaml.safe_load((project / ".agents" / "memory" / "project.yaml").read_text())
    assert manifest["name"] == "my-shop" and manifest["work"] == "workgraph" and "domain" not in manifest
    assert "MEMORY_PROJECT" in (skill / "scripts" / "mem").read_text()
    assert not (project / ".claude").exists()


def test_wrong_answers_are_asked_again(project):
    result = run(["not-a-folder", str(project), "", "missing-ontology", "", "none", "pi", "", "y"])
    assert result.exit_code == 0, result.output
    assert "is not a folder" in result.output
    assert "neither a file nor a bundled ontology" in result.output
    assert (project / ".agents" / "skills" / "my-shop-memory" / "SKILL.md").is_file()


def test_declining_the_summary_installs_nothing(project):
    result = run([str(project), "", "", "none", "claude", "", "n"])
    assert result.exit_code == 0
    assert "Nothing was installed." in result.output
    assert not (project / ".agents").exists()


def test_existing_real_directory_is_not_replaced_by_a_link(project):
    (project / ".claude" / "skills" / "my-shop-memory").mkdir(parents=True)
    result = run([str(project), "", "", "none", "claude", "", "y"])
    assert result.exit_code == 0, result.output
    assert "exists and is not a link; left alone" in result.output
    assert not (project / ".claude" / "skills" / "my-shop-memory").is_symlink()


def test_agents_and_database_answers_are_checked(project):
    assert installer._agents_check(" Claude, codex ,claude") == ("claude", "codex")
    with pytest.raises(ValueError, match="choose from"):
        installer._agents_check("cursor")
    with pytest.raises(ValueError, match="end in .lbdb"):
        installer._database("memory.db", project)
    assert installer._database("memory/x.lbdb", project) == (project / "memory" / "x.lbdb").resolve()
    with pytest.raises(ValueError, match="letters and digits"):
        installer._prefix_check("bad-prefix")
