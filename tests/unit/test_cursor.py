"""The files the installer writes for Cursor."""

import json

import pytest

from fakes import fake_cli
from memory_engine import installer
from memory_engine.cursor import RULE_MARKER, server_entry, setup_cursor

NAME = "my-shop-memory"


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "my-shop"
    folder.mkdir()
    return folder


def install(project, *agents):
    answers = installer.Answers(
        project_dir=project, name="my-shop", work="workgraph", domain=None, domain_prefix="dom", bridges=None,
        agents=agents or ("cursor",), db_path=project / ".agents" / "memory" / "my-shop.lbdb",
    )
    installer.install(answers, [], cli_installer=fake_cli)


def test_install_writes_the_rule_and_the_server(project):
    install(project)
    rule = (project / ".cursor" / "rules" / f"{NAME}.mdc").read_text()
    assert rule.startswith("---\ndescription: ") and "\nalwaysApply: true\n---\n" in rule
    assert f".agents/skills/{NAME}/SKILL.md" in rule and "describe_ontology" in rule
    config = json.loads((project / ".cursor" / "mcp.json").read_text())
    assert config == {"mcpServers": {NAME: server_entry(NAME)}}
    command = config["mcpServers"][NAME]["command"]
    assert command.startswith("${workspaceFolder}/") and str(project) not in command
    assert (project / command.removeprefix("${workspaceFolder}/")).is_file()
    assert not (project / ".claude").exists()


def test_other_agents_get_no_cursor_files(project):
    install(project, "claude", "codex", "pi")
    assert not (project / ".cursor").exists()


def test_running_again_changes_nothing(project):
    install(project)
    files = [project / ".cursor" / "mcp.json", project / ".cursor" / "rules" / f"{NAME}.mdc"]
    before = [(f.read_bytes(), f.stat().st_mtime_ns) for f in files]
    install(project)
    assert [(f.read_bytes(), f.stat().st_mtime_ns) for f in files] == before


def test_existing_servers_and_keys_are_kept(tmp_path, ontology):
    config = tmp_path / ".cursor" / "mcp.json"
    config.parent.mkdir()
    other = {"command": "npx", "args": ["-y", "straße"]}
    config.write_text(json.dumps({
        "inputs": [1],
        "mcpServers": {"other": other, NAME: {"command": "/old/path", "env": {"MEMORY_ACTOR": "ann"}}},
    }))
    setup_cursor(tmp_path, NAME, ontology)
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["inputs"] == [1] and data["mcpServers"]["other"] == other
    assert data["mcpServers"][NAME] == {**server_entry(NAME), "env": {"MEMORY_ACTOR": "ann"}}


@pytest.mark.parametrize("content", ['{"mcpServers": {}, // mine\n}', "", "[]", '{"mcpServers": []}', '{"mcpServers": null}'])
def test_unusable_mcp_json_is_left_alone_and_reported(tmp_path, ontology, content):
    config = tmp_path / ".cursor" / "mcp.json"
    config.parent.mkdir()
    config.write_text(content)
    notes = setup_cursor(tmp_path, NAME, ontology)
    assert config.read_text() == content
    assert any("left alone" in n and "scripts/mem" in n for n in notes)


def test_rule_not_generated_here_is_left_alone(tmp_path, ontology):
    rule = tmp_path / ".cursor" / "rules" / f"{NAME}.mdc"
    rule.parent.mkdir(parents=True)
    rule.write_text("mine")
    assert "left alone" in setup_cursor(tmp_path, NAME, ontology)[0]
    assert rule.read_text() == "mine"
    rule.write_text(f"{RULE_MARKER}\nolder version")
    setup_cursor(tmp_path, NAME, ontology)
    assert "describe_ontology" in rule.read_text()


def test_unwritable_target_is_reported(tmp_path, ontology):
    (tmp_path / ".cursor").write_text("a file")
    notes = setup_cursor(tmp_path, NAME, ontology)
    assert len(notes) == 2 and all("could not write" in n for n in notes)
