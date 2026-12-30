"""`florque-memory install` (also `memory-install`, and `./install.sh`): installs the toolkit into a project.

It asks for the project folder and the ontologies, one question at a time; a flag answers its question
in advance, and `--yes` takes the default for the rest. The toolkit goes into `<project>/.agents`:

    .agents/
      venv/              the memory-engine CLI, installed for this project only
      memory/            project manifest and the graph: one file, or a folder of JSON files (unless it is elsewhere)
      skills/<name>/     the generated skill; Codex and Pi read this folder directly
    .claude/skills/<name>  symlink to the skill, for Claude Code (it reads .claude/skills only)
    .cursor/               a rule and an MCP server entry, for Cursor (see cursor.py)

Nothing is installed until the summary is confirmed. Re-running the installer regenerates the skill
and refreshes the CLI; what the database holds is kept. The manifest of the earlier install supplies the
defaults, so `--yes` alone changes no answer.

With JSON storage the graph and the manifest are meant to be committed: the manifest then holds relative
paths, and whoever clones the project runs the installer to get the rest.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

import click
import yaml

from .config import (
    DEFAULT_BACKEND,
    DEFAULT_DOMAIN_PREFIX,
    DEFAULT_WORK_ONTOLOGY,
    DIST_NAME,
    STORAGE_SUFFIXES,
    bundled_bridges,
    bundled_ontologies,
    db_file_name,
    default_db_path,
    graph_exists,
    read_manifest,
    resolve_bridges,
    resolve_ontology,
    slug,
)
from .core.parser import Ontology, load_ontology
from .core.bridges import load_bridges
from .core.errors import MemoryEngineError, OntologyError
from .core.project import load_project
from .core.skill import SKILL_SUFFIX, _source_checkout, build_project_skill, skill_name
from .cursor import rule_path, setup_cursor

AGENTS = ("claude", "codex", "pi", "cursor")
# Codex and Pi read `.agents/skills` of the project themselves. Claude Code only reads `.claude/skills`.
AGENT_LINKS = {"claude": Path(".claude") / "skills"}
# what the memory keeps: the answer decides which ontology questions follow
WORK_ONLY, WORK_AND_DOMAIN, SINGLE = "1", "2", "3"
CONTENTS = {
    WORK_ONLY: "Work only: projects, goals, tasks (workgraph)",
    WORK_AND_DOMAIN: "Work and a domain: the same, linked to knowledge about your subject",
    SINGLE: "One ontology of your choice, without workgraph (for example family_tree)",
}
STORAGES = {
    "ladybug": "one database file on this computer, ignored by git",
    "json": "a folder of JSON files you can commit with the project and share",
}
MANIFEST = Path(".agents") / "memory" / "project.yaml"  # in the project folder
DOMAIN_PREFIX = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")
# how a generated skill finds the project's CLI: relative to the skill folder, so the project can move
ENGINE_BIN = '"$skill_dir/../../venv/bin/memory-engine"'

# installs the CLI from somewhere else than the package index, e.g. a locally built wheel
SOURCE_ENV = "FLORQUE_MEMORY_SOURCE"


@dataclass(frozen=True)
class Flags:
    """Answers given on the command line, unchecked; None means the question is still open."""

    dir: str | None = None
    name: str | None = None
    work: str | None = None
    domain: str | None = None
    domain_prefix: str | None = None
    bridges: str | None = None
    agents: str | None = None
    storage: str | None = None
    db: str | None = None
    yes: bool = False  # never prompt: open questions take their default

    @property
    def picks_ontologies(self) -> bool:
        return self.work is not None or self.domain is not None or self.needs_domain

    @property
    def needs_domain(self) -> bool:
        bridged = self.bridges is not None and self.bridges.strip().lower() != "none"
        return bridged or self.domain_prefix is not None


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
    storage: str = DEFAULT_BACKEND  # a key of STORAGES

    @property
    def toolkit(self) -> Path:
        return self.project_dir / ".agents"


@dataclass(frozen=True)
class Existing:
    """An earlier install, from its manifest: the defaults of the next one. References are as in Answers,
    and may no longer resolve; whoever uses one checks it."""

    manifest: Path
    data: dict[str, object]  # the manifest as written
    name: str
    work: str
    domain: str | None
    domain_prefix: str
    bridges: str | None
    storage: str
    db_path: Path


def read_existing(project_dir: Path) -> Existing | None:
    """The install in this project, or None. Raises OntologyError for a manifest that cannot be used."""
    manifest = project_dir / MANIFEST
    if not manifest.exists():
        return None
    data = read_manifest(manifest)
    wrong = [key for key, value in data.items() if value is not None and not isinstance(value, str)]
    if wrong or not (data.get("name") or "").strip():
        problem = f"`{wrong[0]}` must be text" if wrong else "`name` is missing"
        raise OntologyError(f"Project manifest `{manifest}`: {problem}")

    def ref(key: str) -> str | None:
        value = data.get(key)
        local = manifest.parent / Path(value).expanduser() if value else None  # an absolute path stays absolute
        return str(local.resolve()) if local is not None and local.is_file() else value

    name, storage = data["name"].strip(), (data.get("backend") or DEFAULT_BACKEND).strip().lower()
    return Existing(
        manifest=manifest,
        data=data,
        name=name,
        work=ref("work") or DEFAULT_WORK_ONTOLOGY,
        domain=ref("domain"),
        domain_prefix=data.get("domain_prefix") or DEFAULT_DOMAIN_PREFIX,
        bridges=ref("bridges"),
        storage=storage,
        db_path=_existing_db(manifest, data.get("db"), storage) or default_db_path(name, storage),
    )


def _existing_db(manifest: Path, raw: str | None, storage: str) -> Path | None:
    if not raw:
        return None
    path = (manifest.parent / Path(raw).expanduser()).resolve()
    local = manifest.parent / path.name
    # an absolute path into another project's .agents/memory: this project folder was moved or copied since
    if path.parent != manifest.parent and path.parts[-3:-1] == (".agents", "memory"):
        if graph_exists(local, storage) or not graph_exists(path, storage):
            return local
    return path


def installed_agents(project_dir: Path, skill: str) -> tuple[str, ...]:
    """The agents an earlier install set up here; all of them if this computer has no skill yet, such as a new
    clone. Codex and Pi need no files of their own, so they always count."""
    if not (project_dir / ".agents" / "skills" / skill).is_dir():
        return AGENTS
    present = {
        "claude": (project_dir / AGENT_LINKS["claude"] / skill).is_symlink(),
        "cursor": rule_path(project_dir, skill).exists(),
    }
    return tuple(agent for agent in AGENTS if present.get(agent, True))


# ---------------------------------------------------------------- questions


def _ask(question: str, *, default: str | None = None, check=None) -> str:
    """Ask until the answer passes `check`, which returns the cleaned value or raises ValueError/OntologyError."""
    while True:
        raw = click.prompt(question, default=default, show_default=default is not None, type=str).strip()
        try:
            return check(raw) if check else raw
        except (ValueError, OntologyError) as exc:
            click.secho(f"  {exc}", fg="red")


def _name_check(raw: str) -> str:
    if not raw:
        raise ValueError("the project name must not be empty")
    return raw


def _folder(raw: str) -> Path:
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise ValueError(f"`{raw}` is not a folder")
    return path


def _storage_check(raw: str, existing: Existing | None = None) -> str:
    storage = raw.lower()
    if storage not in STORAGES:
        raise ValueError(f"choose {' or '.join(STORAGES)}")
    if existing and storage != existing.storage and graph_exists(existing.db_path, existing.storage):
        raise ValueError(
            f"this project's memory is stored as {existing.storage} in {existing.db_path}, and the installer does not "
            f"convert it. To move it to {storage}: 1. run `mem export --out memory.jsonl` with the skill's scripts/mem; "
            f"2. move {existing.db_path} out of the project; 3. install again with --storage {storage}; "
            "4. run `mem import memory.jsonl`"
        )
    return storage


def _database(raw: str, folder: Path, storage: str = DEFAULT_BACKEND) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = folder / path
    suffix = STORAGE_SUFFIXES[storage]
    if path.suffix != suffix:
        raise ValueError(f"with {storage} storage the database name should end in {suffix}")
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


def _optional_domain_check(raw: str, work: str) -> str | None:
    return None if raw.lower() == "none" else _domain_check(raw, work)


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


class _Questions:
    """Answers one question at a time: from its flag, else (with --yes) from its default, else by asking."""

    def __init__(self, yes: bool):
        self.yes = yes
        self._numbers = itertools.count(1)

    def note(self, text: str) -> None:
        """Text that only helps someone who is being asked."""
        if not self.yes:
            click.echo(text)

    def ask(self, question: str, *, flag: str | None = None, given: str | None = None,
            default: str | None = None, check=None):
        if given is None and not self.yes:
            return _ask(f"{next(self._numbers)}. {question}", default=default, check=check)
        raw = default if given is None else given.strip()
        if raw is None:
            raise click.UsageError(f"{flag} is required here when --yes is given")
        try:
            return check(raw) if check else raw
        except (ValueError, OntologyError) as exc:
            raise click.BadParameter(str(exc), param_hint=flag) from exc


def _content_of(existing: Existing) -> str:
    if existing.domain is not None:
        return WORK_AND_DOMAIN
    return WORK_ONLY if existing.work == DEFAULT_WORK_ONTOLOGY else SINGLE


def _ask_ontologies(q: _Questions, flags: Flags, existing: Existing | None = None) -> tuple[str, str | None]:
    """The work ontology and the domain, if any. Ontology flags replace the "what to keep" question."""
    content = None
    old_work, old_domain = (existing.work, existing.domain) if existing else (None, None)
    if not flags.picks_ontologies:
        q.note("\nWhat should this memory keep?")
        for key, label in CONTENTS.items():
            q.note(f"   {key}) {label}")
        content = q.ask("Your choice", default=_content_of(existing) if existing else WORK_ONLY, check=_content_check)
    if content == WORK_ONLY:
        return DEFAULT_WORK_ONTOLOGY, None
    if flags.work is None or flags.domain is None:
        q.note(f"\nBundled ontologies: {', '.join(sorted(bundled_ontologies()))}")
    if content == SINGLE:
        return q.ask("Ontology: bundled name or YAML file", flag="--work", default=old_work, check=_ontology_check), None

    work = q.ask("Work ontology: bundled name or YAML file", flag="--work", given=flags.work,
                 default=old_work or DEFAULT_WORK_ONTOLOGY, check=_ontology_check)
    if content == WORK_AND_DOMAIN or flags.needs_domain:
        domain = q.ask("Domain ontology: bundled name or YAML file", flag="--domain", given=flags.domain,
                       default=old_domain, check=lambda raw: _domain_check(raw, work))
    else:
        domain = q.ask("Domain ontology: bundled name, YAML file, or none", flag="--domain", given=flags.domain,
                       default=old_domain or "none", check=lambda raw: _optional_domain_check(raw, work))
    return work, domain


def _default_bridges(work: str, domain: str) -> str:
    return "workgraph-architecture" if (work == "workgraph" and domain == "architecture") else "none"


def ask_all(flags: Flags = Flags()) -> Answers:
    """Every answer, in order. Each is checked before the next; questions that don't apply are skipped."""
    q = _Questions(flags.yes)
    q.note("florque-memory installer. Press Enter to accept a default in [brackets].\n")
    folder = q.ask("Project folder (the project you work in)", flag="--dir", given=flags.dir, check=_folder)
    try:
        existing = read_existing(folder)
    except OntologyError as exc:
        raise click.ClickException(f"{exc}\nFix this file, or remove it to install from scratch.") from exc
    if existing and existing.storage not in STORAGES:
        raise click.ClickException(
            f"{existing.manifest} uses the {existing.storage} backend, which the installer does not manage"
        )
    if existing:
        q.note(f"\n{folder} already has a memory. The defaults below keep it as it is.\n")
    name = q.ask("Project name", flag="--name", given=flags.name, default=existing.name if existing else slug(folder.name),
                 check=_name_check)
    work, domain = _ask_ontologies(q, flags, existing)
    same_domain = existing is not None and existing.domain == domain
    prefix, bridges = DEFAULT_DOMAIN_PREFIX, None
    if domain is not None:
        prefix = q.ask("Domain prefix (namespaces the domain names in the graph)", flag="--domain-prefix",
                       given=flags.domain_prefix, default=existing.domain_prefix if same_domain else DEFAULT_DOMAIN_PREFIX,
                       check=_prefix_check)
        if flags.bridges is None:
            q.note(f"\nBundled bridge sets: {', '.join(sorted(bundled_bridges()))}")
        bridges = q.ask("Bridges between work and domain: bundled name, YAML file, or none", flag="--bridges",
                        given=flags.bridges, check=_bridges_check,
                        default=(existing.bridges or "none") if same_domain else _default_bridges(work, domain))
    agents = q.ask(f"Agents to set up (comma-separated: {', '.join(AGENTS)})", flag="--agents", given=flags.agents,
                   default=",".join(installed_agents(folder, f"{slug(name)}{SKILL_SUFFIX}")), check=_agents_check)
    q.note("\nHow should the memory be stored?")
    for key, label in STORAGES.items():
        q.note(f"   {key}: {label}")
    storage = q.ask("Storage", flag="--storage", given=flags.storage, check=lambda raw: _storage_check(raw, existing),
                    default=existing.storage if existing else DEFAULT_BACKEND)
    keeps_db = existing is not None and existing.storage == storage
    db_default = str(existing.db_path if keeps_db else folder / MANIFEST.parent / db_file_name(name, storage))
    db = q.ask(f"Database {'folder' if storage == 'json' else 'file'} (relative paths start at the project folder)",
               flag="--db", given=flags.db, default=db_default, check=lambda raw: _database(raw, folder, storage))
    if keeps_db and db != existing.db_path and graph_exists(existing.db_path, storage):
        click.echo(f"Note: the memory in {existing.db_path} is kept, but the project will no longer use it.")
    return Answers(
        project_dir=folder,
        name=name,
        work=work,
        domain=domain,
        domain_prefix=prefix,
        bridges=bridges,
        agents=agents,
        storage=storage,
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
        ("Storage", answers.storage),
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


def package_source(override: str | None = None) -> list[str]:
    """`uv pip install` arguments that select the package: the override, else this checkout (editable:
    updates reach it), else exactly the version that is running."""
    if override:
        path = Path(override).expanduser()
        return [str(path.resolve()) if path.exists() else override]
    repo = _source_checkout()
    return ["-e", str(repo)] if repo else [f"{DIST_NAME}=={version(DIST_NAME)}"]


def install_cli(venv: Path, source: list[str]) -> None:
    """A project-local environment with the CLI from `source` (see `package_source`)."""
    python = venv / "bin" / "python"
    if not python.exists():
        # the project's own Python pin or requires-python must not decide what the toolkit runs on
        _run(["uv", "venv", "--quiet", "--no-project", "--python", ">=3.11", str(venv)])
    if any(venv.glob("lib/python*/site-packages/memory_engine-*.dist-info")):
        # the distribution's former name: it owns the same commands, so it must go before the new one arrives
        _run(["uv", "pip", "uninstall", "--quiet", "--python", str(python), "memory-engine"])
    # reinstall: the same version may be there from another source, such as a checkout that is now gone
    _run(["uv", "pip", "install", "--quiet", "--python", str(python), "--reinstall-package", DIST_NAME, *source])


def init_database(cli: Path, manifest: Path, db: Path, storage: str = DEFAULT_BACKEND) -> bool:
    """Create the database, or check and migrate an existing one; its items are kept. True if created.

    Runs the installed CLI, so the Ladybug version that creates the file is the one that will open it.
    """
    command = [str(cli), "--project", str(manifest), "--db", str(db), "--backend", storage, "init"]
    try:
        done = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise MemoryEngineError(f"cannot run {cli}: {exc}") from exc
    try:
        payload = json.loads(done.stdout)
    except json.JSONDecodeError:
        payload = {}
    if done.returncode != 0 or payload.get("status") != "success":
        reason = payload.get("message") or done.stderr.strip() or f"exit code {done.returncode}"
        details = "".join(f"\n  - {issue}" for issue in payload.get("issues") or [])
        raise MemoryEngineError(f"the database {db} could not be initialized: {reason}{details}")
    return bool(payload.get("created"))


def _link_for_agents(project_dir: Path, agents: tuple[str, ...], skill_dir: Path) -> list[str]:
    notes = []
    for agent in agents:
        if agent not in AGENT_LINKS:
            notes.append(f"{agent}: reads .agents/skills in the project, no link needed")
            continue
        link_dir = project_dir / AGENT_LINKS[agent]
        link = link_dir / skill_dir.name
        link_dir.mkdir(parents=True, exist_ok=True)
        if link.exists() and not link.is_symlink():
            notes.append(f"{agent}: {link} exists and is not a link; left alone")
            continue
        if link.is_symlink():
            link.unlink()
        link.symlink_to(os.path.relpath(skill_dir, link_dir))
        notes.append(f"{agent}: {link} -> {skill_dir.relative_to(project_dir)}")
    return notes


def manifest_path(ref: str, project_dir: Path, storage: str) -> str:
    """A reference as the manifest keeps it. The manifest of a JSON graph is committed with the project, so
    there a file inside the project becomes relative to the manifest; a bundled name stays as it is."""
    if storage != "json" or not Path(ref).is_absolute() or not Path(ref).is_relative_to(project_dir):
        return ref
    return Path(os.path.relpath(ref, (project_dir / MANIFEST).parent)).as_posix()


def _manifest_data(answers: Answers) -> dict[str, str]:
    data = {"name": answers.name, "work": answers.work, "db": str(answers.db_path)}
    if answers.domain is not None:
        data.update(domain=answers.domain, domain_prefix=answers.domain_prefix)
    if answers.bridges is not None:
        data["bridges"] = answers.bridges
    for key in ("work", "domain", "bridges", "db"):
        if key in data:
            data[key] = manifest_path(data[key], answers.project_dir, answers.storage)
    if answers.storage != DEFAULT_BACKEND:
        data["backend"] = answers.storage
    return data


def _gitignore(storage: str) -> str:
    if storage == "json":
        return (
            "# generated by memory-install. Commit memory/: it is the shared memory. The rest is made on each machine\n"
            "# by running the installer again.\n"
            "venv/\nskills/\n*.lbdb*\nmemory/project.new.yaml\n"
        )
    return (
        "# generated by memory-install; run it again on each machine instead of committing these\n"
        "venv/\nmemory/\nskills/\n"
    )


def sharing_notes(project_dir: Path, storage: str, db: Path, *refs: str | None) -> list[str]:
    """What would keep a JSON graph, or the ontology files it needs, from reaching someone who clones the project."""
    if storage != "json":
        return []
    files = [db, *(Path(r) for r in refs if r)]
    notes = [
        f"warning: {path} is outside the project, so a clone will not have it"
        for path in files if path.is_absolute() and not path.is_relative_to(project_dir)
    ]
    for path in (db / "memory.json", project_dir / MANIFEST):
        try:
            done = subprocess.run(["git", "-C", str(project_dir), "check-ignore", "-q", str(path)], capture_output=True)
        except OSError:  # no git here
            break
        if done.returncode == 0:
            notes.append(f"warning: git ignores {path}; change your .gitignore to share this memory")
    return notes


def skill_dir_of(project_dir: Path, ontology: Ontology) -> Path:
    return project_dir / ".agents" / "skills" / skill_name(ontology)


def build_installed_skill(manifest: Path, ontology: Ontology, project_dir: Path, db: Path) -> Path:
    return build_project_skill(manifest, skill_dir_of(project_dir, ontology), engine_bin=ENGINE_BIN, db_path=str(db))


def connect_agents(project_dir: Path, agents: tuple[str, ...], skill_dir: Path, ontology: Ontology) -> list[str]:
    """The skill link and the Cursor files. Returns one note per agent or file."""
    notes = _link_for_agents(project_dir, agents, skill_dir)
    if "cursor" in agents:
        notes += setup_cursor(project_dir, skill_dir.name, ontology)
    return notes


def install(answers: Answers, source: list[str], *, cli_installer=None) -> dict[str, object]:
    """Install the toolkit described by `answers`. The manifest and the skill of an earlier install are
    replaced only once the ontologies merge and the database accepts them."""
    cli_installer = cli_installer or install_cli
    toolkit = answers.toolkit
    cli = toolkit / "venv" / "bin" / "memory-engine"
    # every install is a project, even with one ontology: the memory is named after the project
    manifest = answers.project_dir / MANIFEST
    manifest.parent.mkdir(parents=True, exist_ok=True)
    (toolkit / ".gitignore").write_text(_gitignore(answers.storage), encoding="utf-8")
    candidate = manifest.with_name("project.new.yaml")
    try:
        candidate.write_text(yaml.safe_dump(_manifest_data(answers), sort_keys=False), encoding="utf-8")
        ontology = load_project(candidate)
        cli_installer(toolkit / "venv", source)
        created = init_database(cli, candidate, answers.db_path, answers.storage)
        candidate.replace(manifest)
    finally:
        candidate.unlink(missing_ok=True)
    out = build_installed_skill(manifest, ontology, answers.project_dir, answers.db_path)
    notes = connect_agents(answers.project_dir, answers.agents, out, ontology)
    notes += sharing_notes(
        answers.project_dir, answers.storage, answers.db_path, answers.work, answers.domain, answers.bridges
    )
    return {"skill": out, "cli": cli, "links": notes, "manifest": manifest, "created": created}


def _report(answers: Answers, result: dict[str, object]) -> None:
    skill = result["skill"]
    click.echo("\nInstalled.")
    click.echo(f"  CLI       {result['cli']}")
    click.echo(f"  Skill     {skill}")
    click.echo(f"  Database  {answers.db_path} ({'created' if result['created'] else 'already there, contents kept'})")
    for note in result["links"]:  # type: ignore[union-attr]
        click.echo(f"  {note}")
    click.echo(
        f"\nStart a new agent session in {answers.project_dir} to load the skill.\n"
        f"To check it by hand: {skill}/scripts/mem describe"
    )


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--dir", "dir", metavar="FOLDER", help="Project folder. Required with --yes.")
@click.option("--name", help="Project name (default: the folder name).")
@click.option("--work", metavar="ONTOLOGY", help="Work ontology: bundled name or YAML file (default: workgraph).")
@click.option("--domain", metavar="ONTOLOGY", help="Domain ontology: bundled name, YAML file, or none (default: none).")
@click.option("--domain-prefix", metavar="PREFIX", help="Namespaces the domain names in the graph (default: dom).")
@click.option(
    "--bridges",
    metavar="BRIDGES",
    help="Links between work and domain: bundled name, YAML file, or none (default: the bundled set for the two, if any).",
)
@click.option("--agents", metavar="LIST", help=f"Comma-separated: {', '.join(AGENTS)} (default: all).")
@click.option("--storage", metavar="KIND", help="ladybug (one file) or json (a folder you can commit) (default: ladybug).")
@click.option("--db", metavar="PATH", help="Database (default: .agents/memory/<name>.lbdb, or .graph for json).")
@click.option("--yes", "-y", is_flag=True, help="Never prompt: use defaults for what is not given, and install.")
@click.option("--source", envvar=SOURCE_ENV, hidden=True, help="Package to install the CLI from, e.g. a wheel file.")
def main(source: str | None, **flags) -> None:
    """Install florque-memory into a project's .agents folder.

    Asks each question in turn. An option answers its question in advance. In a project that already has a
    memory, the defaults are its current settings.
    """
    answers = ask_all(Flags(**flags))
    click.echo("\nAbout to install:\n" + summary(answers))
    if not flags["yes"] and not click.confirm("\nInstall now?", default=True):
        click.echo("Nothing was installed.")
        return
    try:
        result = install(answers, package_source(source))
    except (MemoryEngineError, OntologyError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    _report(answers, result)
