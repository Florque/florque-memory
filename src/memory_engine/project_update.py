"""`mem project update`: apply changed ontologies to an installed project without risking its entries.

The generated skill pins copies of the ontologies, so editing a source file has no effect until this runs.
It works from the project's own manifest, `.agents/memory/project.yaml`, never from the copy in the skill.

    1. merge the new ontologies (a candidate manifest)
    2. open the graph read-only; check its identity and every entry against the new ontology
    3. open it read-write, check again under the lock, migrate the tables, switch manifest and skill

A refusal happens in step 2, before anything is written. Entries are never changed or deleted, and there is
no option to override a refusal. The one identity change allowed is adding a domain to a project without one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

import yaml

from .config import DEFAULT_DOMAIN_PREFIX, Settings, graph_exists, load_manifest
from .core.errors import DatabaseError, MemoryEngineError, OntologyError, OntologyMismatchError, ValidationError
from .core.identity import adds_domain, describe, identity_of
from .core.parser import Ontology
from .core.project import load_project
from .core.schema import schema_for
from .core.skill import _prepare_out
from .core.transfer import create_snapshot, snapshot_issues
from .database import GraphDriver, connect
from .installer import (
    AGENT_LINKS,
    MANIFEST,
    STORAGES,
    Existing,
    _bridges_check,
    _default_bridges,
    _ontology_check,
    _optional_domain_check,
    _prefix_check,
    build_installed_skill,
    connect_agents,
    installed_agents,
    manifest_path,
    read_existing,
    sharing_notes,
    skill_dir_of,
)

INSTALL_AGAIN = "run the installer for this project again"


def find_project(folder: str | None = None) -> Path:
    """The project to work on: the given folder; else the one whose skill runs this (its wrapper sets
    MEMORY_PROJECT to the copy inside the skill); else the current folder or the nearest one above it."""
    if folder is not None:
        return Path(folder).expanduser().resolve()
    if pinned := os.environ.get("MEMORY_PROJECT"):
        path = Path(pinned).expanduser().resolve()
        for parent in path.parents:
            if parent.name == ".agents" and (parent.parent / MANIFEST).is_file():
                return parent.parent
        raise MemoryEngineError(f"MEMORY_PROJECT is {path}, which is not in an installed project. Pass --dir FOLDER")
    here = Path.cwd().resolve()
    for parent in (here, *here.parents):
        if (parent / MANIFEST).is_file():
            return parent
    raise MemoryEngineError(f"No installed project in {here} or above it. Pass --dir FOLDER, or run `install` first")


# ---------------------------------------------------------------- the new manifest


def _checked(option: str, check: Callable[[str], Any], raw: str) -> Any:
    try:
        return check(raw.strip())
    except ValueError as exc:
        raise ValidationError(f"{option}: {exc}") from None


def _new_manifest(
    old: Existing, project_dir: Path, work: str | None, domain: str | None, domain_prefix: str | None, bridges: str | None
) -> dict[str, Any]:
    """The manifest with the given references replaced. What did not change stays as it was written."""
    refs: dict[str, str | None] = {"work": old.work, "domain": old.domain, "bridges": old.bridges}
    if work is not None:
        refs["work"] = _checked("--work", _ontology_check, work)
    if domain is not None:
        refs["domain"] = _checked("--domain", lambda raw: _optional_domain_check(raw, refs["work"]), domain)
    if refs["domain"] is None:
        if domain_prefix is not None or (bridges is not None and bridges.strip().lower() != "none"):
            raise ValidationError("--domain-prefix and --bridges need a domain; add one with --domain")
        refs["bridges"] = None
    elif bridges is not None:
        refs["bridges"] = _checked("--bridges", _bridges_check, bridges)
    elif old.domain is None:
        default = _default_bridges(refs["work"], refs["domain"])
        refs["bridges"] = None if default == "none" else default

    data = dict(old.data)
    for key, before in (("work", old.work), ("domain", old.domain), ("bridges", old.bridges)):
        if refs[key] is None:
            data.pop(key, None)
        elif refs[key] != before:
            data[key] = manifest_path(refs[key], project_dir, old.storage)
    if refs["domain"] is None:
        data.pop("domain_prefix", None)
    elif domain_prefix is not None or old.domain is None:
        data["domain_prefix"] = _checked("--domain-prefix", _prefix_check, domain_prefix or DEFAULT_DOMAIN_PREFIX)
    if data.get("db") and (old.manifest.parent / Path(data["db"]).expanduser()).resolve() != old.db_path:
        data["db"] = manifest_path(str(old.db_path), project_dir, old.storage)  # the project folder has moved
    return data


def _load_candidate(candidate: Path, project_dir: Path) -> Ontology:
    manifest = load_manifest(candidate)
    generated = (project_dir / ".agents" / "skills").resolve()
    for path in (manifest.work, manifest.domain, manifest.bridges):
        if path is not None and path.resolve().is_relative_to(generated):
            raise ValidationError(
                f"{path} is a generated copy and is replaced by every update. Copy it to another folder and use that file"
            )
    return load_project(candidate)


# ---------------------------------------------------------------- checks


@dataclass(frozen=True)
class Review:
    stored: dict[str, Any] | None  # the identity stamp in the graph
    counts: dict[str, int]
    known: list[str]  # issues the entries already had with the ontology in use


def _comparable(issue: str) -> str:
    return issue.split("; allowed: ")[0]  # the list of allowed values changes with the ontology


def review_graph(driver: GraphDriver, new: Ontology, old: Ontology | None) -> Review:
    """Check the stored graph against `new`. Only reads. Raises if the graph belongs to something else, or if
    an entry would become invalid; issues it already has with `old` are reported, not held against `new`."""
    stored, current = driver.read_meta(new.name), identity_of(new)
    if stored is not None and stored != current and not adds_domain(stored, current):
        raise OntologyMismatchError(
            "This update would turn the memory into a different one. Nothing was changed.",
            [
                f"the memory was created for {describe(stored)}",
                f"the update describes {describe(current)}",
                "the names and the domain prefix are fixed, and a domain can be added but not replaced or removed; "
                "for another combination, install a new memory with its own name",
            ],
        )
    if old is not None and old.identifier != new.identifier:
        raise ValidationError(f"The identifier slot cannot change from `{old.identifier}` to `{new.identifier}`")
    if driver.backend == "ladybug":
        try:
            driver.schema_changes(schema_for(new))  # type: ignore[attr-defined]
        except DatabaseError as exc:
            raise ValidationError("The database cannot take this change. Nothing was changed.", [exc.message]) from exc
    snapshot = create_snapshot(driver, new)
    before = {_comparable(i) for i in snapshot_issues(snapshot, old)} if old is not None else set()
    issues = list(dict.fromkeys(snapshot_issues(snapshot, new)))
    if caused := [i for i in issues if _comparable(i) not in before]:
        raise ValidationError(
            "Existing entries do not fit the new ontology. Nothing was changed. Keep what the entries use, or change "
            "the entries first. To require a new slot, add it as optional, fill it in, then make it required.",
            caused,
        )
    return Review(stored, snapshot.counts, issues)


def ontology_changes(old: Ontology, new: Ontology) -> list[str]:
    """Added and removed names, for the report. Changed descriptions and rules are not listed."""

    def compare(kind: str, before: Any, after: Any, where: str = "") -> list[str]:
        changes = [f"{kind} `{n}` added{where}" for n in after if n not in before]
        return changes + [f"{kind} `{n}` removed{where}" for n in before if n not in after]

    changes = compare("class", old.classes, new.classes) + compare("enum", old.enums, new.enums)
    for name in (n for n in new.classes if n in old.classes):
        changes += compare("slot", old.classes[name].slots, new.classes[name].slots, f" in {name}")
    for name in (n for n in new.enums if n in old.enums):
        changes += compare("value", old.enums[name].values, new.enums[name].values, f" in {name}")
    return changes


def _check_cli(project_dir: Path, storage: str) -> None:
    """The project's own CLI must exist, and must be the one to write a Ladybug file if its version differs:
    another version can leave a file that the project cannot open."""
    venv = project_dir / ".agents" / "venv"
    cli = venv / "bin" / "memory-engine"
    if not cli.exists():
        raise MemoryEngineError(f"{cli} is missing: the project is not installed on this computer yet; {INSTALL_AGAIN}")
    if storage != "ladybug" or Path(sys.prefix).resolve() == venv.resolve():
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMORY_")}
    try:
        done = subprocess.run([str(cli), "db-path"], capture_output=True, text=True, env=env)
        theirs = json.loads(done.stdout)["ladybug_version"]
    except (OSError, ValueError, KeyError) as exc:
        raise MemoryEngineError(f"{cli} does not work; {INSTALL_AGAIN}", detail=str(exc)) from exc
    if theirs != version("ladybug"):
        raise MemoryEngineError(
            f"The project uses Ladybug {theirs}, but this command runs {version('ladybug')}. Run it through the "
            "project's skill instead: .agents/skills/<name>/scripts/mem project update"
        )


# ---------------------------------------------------------------- update


def update_project(
    project_dir: Path,
    *,
    work: str | None = None,
    domain: str | None = None,
    domain_prefix: str | None = None,
    bridges: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Check the change and, unless `dry_run`, apply it. Raises MemoryEngineError with nothing changed."""
    project_dir = project_dir.resolve()
    existing = read_existing(project_dir)
    if existing is None:
        raise MemoryEngineError(f"{project_dir} has no installed memory ({MANIFEST} is missing); run `install` first")
    if existing.storage not in STORAGES:
        raise MemoryEngineError(f"`project update` supports {' and '.join(STORAGES)} storage, not {existing.storage}")
    if not graph_exists(existing.db_path, existing.storage):
        raise MemoryEngineError(f"The memory {existing.db_path} does not exist. Restore it, or {INSTALL_AGAIN}")
    _check_cli(project_dir, existing.storage)

    data = _new_manifest(existing, project_dir, work, domain, domain_prefix, bridges)
    candidate = existing.manifest.with_name("project.new.yaml")
    try:
        candidate.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
        new = _load_candidate(candidate, project_dir)
        skill = _prepare_out(skill_dir_of(project_dir, new))
        old = _ontology_in_use(skill)
        settings = Settings.from_env(project=candidate, db_path=existing.db_path, backend=existing.storage)
        driver = connect(settings, new, read_only=True)
        try:
            review = review_graph(driver, new, old)
        finally:
            driver.close()
        notes: list[str] = []
        if not dry_run:
            agents = tuple(a for a in installed_agents(project_dir, skill.name) if a in AGENT_LINKS or a == "cursor")
            review = _apply(settings, new, old, existing, None if data == existing.data else candidate, project_dir)
            notes = connect_agents(project_dir, agents, skill, new)
            now = read_existing(project_dir) or existing
            notes += sharing_notes(project_dir, now.storage, now.db_path, now.work, now.domain, now.bridges)
    except OSError as exc:
        raise MemoryEngineError(f"The update failed: {exc}. Run it again once this is fixed") from exc
    finally:
        candidate.unlink(missing_ok=True)

    modules = new.annotations["modules"]
    result: dict[str, Any] = {
        "dry_run": dry_run,
        "project": new.name,
        "skill": str(skill),
        "database": str(existing.db_path),
        "entries": review.counts,
        "ontology_changes": None if old is None else ontology_changes(old, new),  # None: no earlier skill to compare
        "notes": notes,
    }
    if review.stored is not None and review.stored != identity_of(new):
        result["domain_added"] = modules["domain"]
        result["bridges"] = data.get("bridges") or "none"
    if review.known:
        result["existing_issues"] = review.known
    return result


def _ontology_in_use(skill: Path) -> Ontology | None:
    """What the entries were written with: the copies in the skill, if there is one and it loads."""
    try:
        return load_project(skill / "references" / "project.yaml")
    except (OntologyError, OSError):
        return None


def _apply(
    settings: Settings, new: Ontology, old: Ontology | None, existing: Existing, candidate: Path | None, project_dir: Path
) -> Review:
    """Switch the graph, the manifest and the skill, holding the graph's lock so that no agent writes meanwhile.
    New tables stay if a later step fails: the ontology in use ignores them. The rest is put back."""
    driver = connect(settings, new)
    try:
        review = review_graph(driver, new, old)  # again: an agent may have written since the first check
        driver.ensure_schema(schema_for(new))
        before = existing.manifest.read_bytes()
        try:
            if review.stored != identity_of(new):
                driver.write_meta(new.name, identity_of(new))
            if candidate is not None:
                candidate.replace(existing.manifest)
            build_installed_skill(existing.manifest, new, project_dir, existing.db_path)
        except BaseException:
            existing.manifest.write_bytes(before)
            if review.stored is not None and review.stored != identity_of(new):
                driver.write_meta(new.name, review.stored)
            raise
        return review
    finally:
        driver.close()
