"""`memory-install`: interactive installer, started by `./install.sh` from a clone of this repository.

It asks for the project folder and the ontologies, one question at a time, then installs the toolkit
into `<project>/.agents`:

    .agents/
      venv/              the memory-engine CLI, installed for this project only
      memory/            project manifest and the database file (unless the database is elsewhere)
      skills/<name>/     the generated skill; Codex and Pi read this folder directly
    .claude/skills/<name>  symlink to the skill, for Claude Code (it reads .claude/skills only)

Nothing is installed until the summary is confirmed. Re-running the installer regenerates the skill
and refreshes the CLI; the database is never touched.
"""

from __future__ import annotations

import itertools
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import click
import yaml

from .config import (
    DEFAULT_WORK_ONTOLOGY,
    bundled_bridges,
    bundled_ontologies,
    resolve_bridges,
    resolve_ontology,
    slug,
)
from .core.parser import load_ontology
from .core.bridges import load_bridges
from .core.errors import MemoryEngineError, OntologyError
from .core.project import load_project
from .core.skill import _source_checkout, build_project_skill, skill_name

AGENTS = ("claude", "codex", "pi")
# Codex and Pi read `.agents/skills` of the project themselves. Claude Code only reads `.claude/skills`.
AGENT_LINKS = {"claude": Path(".claude") / "skills"}
# what the memory keeps: the answer decides which ontology questions follow
WORK_ONLY, WORK_AND_DOMAIN, SINGLE = "1", "2", "3"
CONTENTS = {
    WORK_ONLY: "Work only: projects, goals, tasks (workgraph)",
    WORK_AND_DOMAIN: "Work and a domain: the same, linked to knowledge about your subject",
    SINGLE: "One ontology of your choice, without workgraph (for example family_tree)",
}
DOMAIN_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
# how a generated skill finds the project's CLI: relative to the skill folder, so the project can move
ENGINE_BIN = '"$skill_dir/../../venv/bin/memory-engine"'


@dataclass
class Answers:
    project_dir: Path
    name: str
    work: str  # bundled name or absolute file path; the only ontology when there is no domain
    domain: str | None  # bundled name, absolute file path, or None for a single-ontology memory
    domain_prefix: str
    bridges: str | None  # bundled name, absolute file path, or None
    agents: tuple[str, ...]
    db_path: Path

    @property
    def toolkit(self) -> Path:
        return self.project_dir / ".agents"


# ---------------------------------------------------------------- questions


def _ask(question: str, *, default: str | None = None, check=None) -> str:
    """Ask until the answer passes `check`, which returns the cleaned value or raises ValueError/OntologyError."""
    while True:
        raw = click.prompt(question, default=default, show_default=default is not None, type=str).strip()
        try:
            return check(raw) if check else raw
        except (ValueError, OntologyError) as exc:
            click.secho(f"  {exc}", fg="red")


def _folder(raw: str) -> Path:
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"`{raw}` is not a folder")
    return path


def _database(raw: str, folder: Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = folder / path
    if path.suffix != ".lbdb":
        raise ValueError("the database file name should end in .lbdb")
    return path.resolve()


def _ref(raw: str) -> str:
    """A file that exists becomes its absolute path; anything else is kept as a bundled name."""
    path = Path(raw).expanduser()
    return str(path.resolve()) if path.is_file() else raw


def _ontology_check(raw: str) -> str:
    load_ontology(resolve_ontology(raw))  # validates the file or bundled ontology now, not at install time
    return _ref(raw)


def _domain_check(raw: str, work: str) -> str:
    ref = _ontology_check(raw)
    if resolve_ontology(ref).resolve() == resolve_ontology(work).resolve():
        raise ValueError("the domain must be a different ontology than the work one")
    return ref


def _content_check(raw: str) -> str:
    if raw not in CONTENTS:
        raise ValueError(f"answer {', '.join(CONTENTS)}")
    return raw


def _prefix_check(raw: str) -> str:
    if not DOMAIN_PREFIX.match(raw):
        raise ValueError("the prefix must start with a letter and use only letters and digits")
    return raw


def _bridges_check(raw: str) -> str | None:
    if raw.lower() == "none":
        return None
    load_bridges(resolve_bridges(raw))
    return _ref(raw)


def _agents_check(raw: str) -> tuple[str, ...]:
    chosen = tuple(dict.fromkeys(a.strip().lower() for a in raw.split(",") if a.strip()))
    unknown = [a for a in chosen if a not in AGENTS]
    if not chosen or unknown:
        raise ValueError(f"choose from {', '.join(AGENTS)} (comma-separated)")
    return chosen


def ask_all() -> Answers:
    """The interactive flow. Each question is checked before the next; ones that don't apply are skipped."""
    click.echo("florque-memory installer. Press Enter to accept a default in [brackets].\n")
    numbers = itertools.count(1)

    def ask(question: str, *, default: str | None = None, check=None):
        return _ask(f"{next(numbers)}. {question}", default=default, check=check)

    folder = ask("Project folder (the project you work in)", check=_folder)
    name = ask("Project name", default=slug(folder.name))

    click.echo("\nWhat should this memory keep?")
    for key, label in CONTENTS.items():
        click.echo(f"   {key}) {label}")
    content = ask("Your choice", default=WORK_ONLY, check=_content_check)

    work, domain, prefix, bridges = DEFAULT_WORK_ONTOLOGY, None, "dom", None
    if content != WORK_ONLY:
        click.echo(f"\nBundled ontologies: {', '.join(sorted(bundled_ontologies()))}")
    if content == SINGLE:
        work = ask("Ontology: bundled name or YAML file", check=_ontology_check)
    elif content == WORK_AND_DOMAIN:
        work = ask("Work ontology: bundled name or YAML file", default=DEFAULT_WORK_ONTOLOGY, check=_ontology_check)
        domain = ask("Domain ontology: bundled name or YAML file", check=lambda raw: _domain_check(raw, work))
        prefix = ask("Domain prefix (namespaces the domain names in the graph)", default="dom", check=_prefix_check)
        default_bridges = "workgraph-architecture" if (work == "workgraph" and domain == "architecture") else "none"
        click.echo(f"\nBundled bridge sets: {', '.join(sorted(bundled_bridges()))}")
        bridges = ask(
            "Bridges between work and domain: bundled name, YAML file, or none",
            default=default_bridges,
            check=_bridges_check,
        )
    agents = ask(
        "Agents to set up (comma-separated: claude, codex, pi)",
        default=",".join(AGENTS),
        check=_agents_check,
    )
    db_default = str(folder / ".agents" / "memory" / f"{slug(name)}.lbdb")
    db = ask("Database file (relative paths start at the project folder)", default=db_default,
             check=lambda raw: _database(raw, folder))
    return Answers(
        project_dir=folder,
        name=name,
        work=work,
        domain=domain,
        domain_prefix=prefix,
        bridges=bridges,
        agents=agents,
        db_path=db,
    )


def summary(answers: Answers) -> str:
    rows = [
        ("Project folder", answers.project_dir),
        ("Toolkit", answers.toolkit),
        ("Project name", answers.name),
    ]
    if answers.domain is None:
        rows.append(("Ontology", answers.work))
    else:
        rows += [
            ("Work ontology", answers.work),
            ("Domain ontology", answers.domain),
            ("Domain prefix", answers.domain_prefix),
            ("Bridges", answers.bridges or "none"),
        ]
    rows += [
        ("Agents", ", ".join(answers.agents)),
        ("Database", answers.db_path),
    ]
    width = max(len(label) for label, _ in rows)
    return "\n".join(f"  {label.ljust(width)}  {value}" for label, value in rows)


# ---------------------------------------------------------------- installation


def _run(args: list[str]) -> None:
    try:
        subprocess.run(args, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise MemoryEngineError(f"`{args[0]}` is required: https://docs.astral.sh/uv/") from exc
    except subprocess.CalledProcessError as exc:
        raise MemoryEngineError(f"`{' '.join(args[:2])}` failed: {exc.stderr.strip() or exc}") from exc


def install_cli(venv: Path, repo: Path) -> None:
    """A project-local environment with memory-engine from this checkout (editable: updates reach it)."""
    python = venv / "bin" / "python"
    if not python.exists():
        _run(["uv", "venv", "--quiet", str(venv)])
    _run(["uv", "pip", "install", "--quiet", "--python", str(python), "-e", str(repo)])


def _link_for_agents(answers: Answers, skill_dir: Path) -> list[str]:
    notes = []
    for agent in answers.agents:
        if agent not in AGENT_LINKS:
            notes.append(f"{agent}: reads .agents/skills in the project, no link needed")
            continue
        link_dir = answers.project_dir / AGENT_LINKS[agent]
        link = link_dir / skill_dir.name
        link_dir.mkdir(parents=True, exist_ok=True)
        if link.exists() and not link.is_symlink():
            notes.append(f"{agent}: {link} exists and is not a link; left alone")
            continue
        if link.is_symlink():
            link.unlink()
        link.symlink_to(os.path.relpath(skill_dir, link_dir))
        notes.append(f"{agent}: {link} -> {skill_dir.relative_to(answers.project_dir)}")
    return notes


def install(answers: Answers, repo: Path, *, cli_installer=None) -> dict[str, object]:
    """Install the toolkit described by `answers`. Validates everything before it writes the skill."""
    cli_installer = cli_installer or install_cli
    toolkit = answers.toolkit
    toolkit.mkdir(parents=True, exist_ok=True)
    (toolkit / ".gitignore").write_text(
        "# generated by memory-install; run it again on each machine instead of committing these\n"
        "venv/\nmemory/\nskills/\n",
        encoding="utf-8",
    )
    cli_installer(toolkit / "venv", repo)
    db = str(answers.db_path)
    answers.db_path.parent.mkdir(parents=True, exist_ok=True)

    # every install is a project, even with one ontology: the memory is named after the project
    manifest = toolkit / "memory" / "project.yaml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    data = {"name": answers.name, "work": answers.work, "db": db}
    if answers.domain is not None:
        data.update(domain=answers.domain, domain_prefix=answers.domain_prefix)
    if answers.bridges is not None:
        data["bridges"] = answers.bridges
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    ontology = load_project(manifest)
    out = toolkit / "skills" / skill_name(ontology)
    build_project_skill(manifest, out, engine_bin=ENGINE_BIN, db_path=db)

    links = _link_for_agents(answers, out)
    return {"skill": out, "cli": toolkit / "venv" / "bin" / "memory-engine", "links": links, "manifest": manifest}


def _report(answers: Answers, result: dict[str, object]) -> None:
    skill = result["skill"]
    click.echo("\nInstalled.")
    click.echo(f"  CLI       {result['cli']}")
    click.echo(f"  Skill     {skill}")
    click.echo(f"  Database  {answers.db_path}")
    for note in result["links"]:  # type: ignore[union-attr]
        click.echo(f"  {note}")
    click.echo(
        f"\nStart a new agent session in {answers.project_dir} to load the skill.\n"
        f"To check it by hand: {skill}/scripts/mem describe"
    )


@click.command(help="Install florque-memory into a project's .agents folder. Asks each question in turn.")
def main() -> None:
    repo = _source_checkout()
    if repo is None:
        raise click.ClickException("run the installer from a clone of florque-memory (./install.sh)")
    answers = ask_all()
    click.echo("\nAbout to install:\n" + summary(answers))
    if not click.confirm("\nInstall now?", default=True):
        click.echo("Nothing was installed.")
        return
    try:
        result = install(answers, repo)
    except (MemoryEngineError, OntologyError) as exc:
        raise click.ClickException(str(exc)) from exc
    _report(answers, result)
