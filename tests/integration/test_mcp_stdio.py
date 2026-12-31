"""The server as a real process, driven by the official MCP SDK client through the generated Cursor config."""

import json
import os
import subprocess
import sys

import anyio
import pytest
from mcp import Client, StdioServerParameters

from memory_engine import installer
from memory_engine.core.parser import load_ontology
from memory_engine.config import resolve_ontology
from memory_engine.database.ladybug_driver import LadybugDriver

pytestmark = pytest.mark.ladybug


def this_environment(venv, repo):
    """Stands in for `uv pip install`: the project's CLI is the one under test."""
    (venv / "bin").mkdir(parents=True)
    exe = venv / "bin" / "memory-engine"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m memory_engine.cli "$@"\n')
    exe.chmod(0o755)


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "my shop"  # a space: the wrapper and the config must cope
    folder.mkdir()
    installer.install(
        installer.Answers(
            project_dir=folder, name="my-shop", work="workgraph", domain=None, domain_prefix="dom", bridges=None,
            agents=("cursor",), db_path=folder / ".agents" / "memory" / "my-shop.lbdb",
        ),
        folder, cli_installer=this_environment,
    )
    return folder


def generated_command(project):
    """What Cursor runs: the entry from mcp.json with its workspace variable resolved."""
    entry = json.loads((project / ".cursor" / "mcp.json").read_text())["mcpServers"]["my-shop-memory"]
    return [part.replace("${workspaceFolder}", str(project)) for part in (entry["command"], *entry["args"])]


def mem(project, *args):
    wrapper = project / ".agents" / "skills" / "my-shop-memory" / "scripts" / "mem"
    return subprocess.run([wrapper, *args], capture_output=True, text=True, timeout=60)


async def call(client, tool, arguments=None):
    result = await client.call_tool(tool, arguments or {})
    return result.is_error, json.loads(result.content[0].text)


PROJECT = {"entity_type": "Project", "properties": {"id": "shop", "title": "Shop", "summary": "Flowers."}}


@pytest.mark.parametrize("mode, version", [("auto", "2026-07-28"), ("legacy", "2025-11-25")])
def test_sdk_client_round_trip_beside_the_shell(project, mode, version):
    command, *args = generated_command(project)

    async def scenario():
        with anyio.fail_after(90):
            async with Client(StdioServerParameters(command=command, args=args, cwd="/"), mode=mode) as client:
                assert client.protocol_version == version
                assert "describe_ontology" in client.instructions
                tools = {t.name: t for t in (await client.list_tools()).tools}
                assert tools["search_memory"].annotations.read_only_hint is True

                failed, guide = await call(client, "describe_ontology")  # before any database exists
                assert not failed and "### Project" in guide["guide"]
                assert (await call(client, "remember_entity", PROJECT))[0] is False
                failed, bad = await call(client, "remember_entity", {"entity_type": "Project", "properties": {}})
                assert failed and bad["error"] == "validation_error"

                # the server is alive and idle: another process can write, and the server sees the result
                other = await anyio.to_thread.run_sync(
                    lambda: mem(project, "remember", "Project", "-p", "id=second", "-p", "title=T", "-p", "summary=S")
                )
                assert other.returncode == 0, other.stdout + other.stderr
                failed, second = await call(client, "get_entity", {"id": "second"})
                assert not failed and second["node"]["title"] == "T"
                failed, rows = await call(client, "query_graph", {"cypher": "MATCH (p:Project) RETURN count(p) AS n"})
                assert not failed and rows["rows"] == [[2]]

    anyio.run(scenario)


def test_busy_database_is_a_tool_error_and_the_server_recovers(project):
    db = project / ".agents" / "memory" / "my-shop.lbdb"
    assert mem(project, "remember", "Project", "-p", "id=shop", "-p", "title=T", "-p", "summary=S").returncode == 0
    command, *args = generated_command(project)

    async def scenario():
        with anyio.fail_after(90):
            async with Client(StdioServerParameters(command=command, args=args)) as client:
                holder = LadybugDriver(db, load_ontology(resolve_ontology("workgraph")).identifier)
                try:
                    failed, busy = await call(client, "get_entity", {"id": "shop"})
                finally:
                    holder.close()
                assert failed and busy["error"] == "database_busy"
                assert (await call(client, "get_entity", {"id": "shop"}))[0] is False

    anyio.run(scenario)


def test_stdout_is_protocol_only_and_garbage_does_not_kill_the_server(project):
    lines = [b"garbage", b"\xff", b"", b'{"jsonrpc":"2.0","id":1,"method":"ping"}']
    done = subprocess.run(generated_command(project), input=b"\n".join(lines) + b"\n", capture_output=True, timeout=60)
    assert done.returncode == 0
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r.get("error", {}).get("code") for r in replies] == [-32700, -32700, None]


def test_startup_errors_never_reach_stdout(tmp_path):
    env = {**os.environ, "MEMORY_PROJECT": str(tmp_path / "missing.yaml")}
    done = subprocess.run([sys.executable, "-m", "memory_engine.cli", "mcp"], input=b"", capture_output=True, env=env)
    assert done.returncode == 1 and done.stdout == b"" and b"does not exist" in done.stderr


def test_memory_database_is_refused():
    done = subprocess.run(
        [sys.executable, "-m", "memory_engine.cli", "--db", ":memory:", "mcp"], input=b"", capture_output=True
    )
    assert done.returncode == 1 and done.stdout == b"" and b"needs a database file" in done.stderr
