"""Graph storage backends. `open_driver` picks one from Settings; drivers are imported lazily
so the Neo4j client is only needed when MEMORY_BACKEND=neo4j."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ..core.errors import DatabaseUnavailableError
from .base import Column, Edge, GraphDriver, GraphSchema, Node, RelTable

if TYPE_CHECKING:
    from ..config import Settings
    from ..core.parser import Ontology

__all__ = ["Column", "Edge", "GraphDriver", "GraphSchema", "Node", "RelTable", "open_driver"]


def open_driver(
    settings: Settings, ontology: Ontology, lock_timeout: float = 5.0, read_only: bool = False
) -> GraphDriver:
    """Connect to the configured backend and fail fast if it is unusable.

    The database's identity stamp is checked first: a database created for another ontology or
    project is refused before any table is created or changed. Ladybug is embedded, so its tables
    are created/migrated on open (cheap and idempotent) and no separate `init` step is needed. JSON is
    embedded too and has no tables.
    Neo4j keeps `mem init` for its constraints.
    """
    from ..core.identity import check_identity, identity_of
    from ..core.schema import schema_for

    current = identity_of(ontology)
    driver = connect(settings, ontology, lock_timeout, read_only)
    try:
        stored = driver.read_meta(ontology.name)
        if stored is not None:
            check_identity(stored, current)
        if read_only:  # a read-only open never creates tables or stamps; it needs an existing graph
            if stored is None:
                raise DatabaseUnavailableError("No graph exists for this ontology yet; create items first")
        else:
            if settings.backend != "neo4j":
                driver.ensure_schema(schema_for(ontology))
            if stored != current:  # first open of this database, or one created before stamps existed
                driver.write_meta(ontology.name, current)
    except Exception:
        driver.close()
        raise
    return driver


def connect(
    settings: Settings, ontology: Ontology, lock_timeout: float = 5.0, read_only: bool = False
) -> GraphDriver:
    """The configured backend as it is: identity not checked, no table or stamp written. Use `open_driver`,
    unless the point is to compare the stored graph with an ontology it may not fit (project_update.py)."""
    from ..core.schema import schema_for

    if settings.backend == "neo4j":
        return _open_neo4j(settings, ontology, read_only)
    if settings.backend == "json":
        from .json_driver import JsonDriver

        return JsonDriver(
            settings.graph_path(ontology.name), ontology.identifier,
            lock_timeout=lock_timeout, read_only=read_only, schema=schema_for(ontology),
        )
    from .ladybug_driver import LadybugDriver

    path = settings.graph_path(ontology.name)
    if Path(path).is_dir():
        raise DatabaseUnavailableError(
            f"{path} is a folder, but a Ladybug database is a file. If it is a JSON graph, use the json backend"
        )
    return LadybugDriver(path, ontology.identifier, lock_timeout=lock_timeout, read_only=read_only)


def _open_neo4j(settings: Settings, ontology: Ontology, read_only: bool = False) -> GraphDriver:
    try:
        from .neo4j_driver import Neo4jDynamicDriver
    except ImportError as exc:
        raise DatabaseUnavailableError(
            "The Neo4j backend needs the neo4j client: pip install 'florque-memory[neo4j]'"
        ) from exc
    driver = Neo4jDynamicDriver(
        settings.neo4j_uri,
        (settings.neo4j_user, settings.neo4j_password),
        settings.neo4j_database,
        ontology.identifier,
        read_only=read_only,
        connection_timeout=5,
        max_transaction_retry_time=5,
    )
    try:
        driver.verify()  # fail fast instead of entering the driver's retry loop
    except Exception:
        driver.close()
        raise
    return driver
