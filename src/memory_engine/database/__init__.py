"""Graph storage backends. `open_driver` picks one from Settings; drivers are imported lazily
so the Neo4j client is only needed when MEMORY_BACKEND=neo4j."""

from __future__ import annotations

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
    are created/migrated on open (cheap and idempotent) and no separate `init` step is needed.
    Neo4j keeps `mem init` for its constraints.
    """
    from ..core.identity import check_identity, identity_of
    from ..core.schema import schema_for

    current = identity_of(ontology)
    if settings.backend == "neo4j":
        driver = _open_neo4j(settings, ontology, read_only)
        schema = None
    else:
        from ..config import default_db_path
        from .ladybug_driver import LadybugDriver

        path = settings.db_path or default_db_path(ontology.name)
        driver = LadybugDriver(path, ontology.identifier, lock_timeout=lock_timeout, read_only=read_only)
        schema = schema_for(ontology)
    try:
        stored = driver.read_meta(ontology.name)
        if stored is not None:
            check_identity(stored, current)
        if read_only:  # a read-only open never creates tables or stamps; it needs an existing graph
            if stored is None:
                raise DatabaseUnavailableError("No graph exists for this ontology yet; create items first")
        else:
            if schema is not None:
                driver.ensure_schema(schema)
            if stored != current:  # first open of this database, or one created before stamps existed
                driver.write_meta(ontology.name, current)
    except Exception:
        driver.close()
        raise
    return driver


def _open_neo4j(settings: Settings, ontology: Ontology, read_only: bool = False) -> GraphDriver:
    try:
        from .neo4j_driver import Neo4jDynamicDriver
    except ImportError as exc:
        raise DatabaseUnavailableError(
            "The Neo4j backend needs the neo4j client: pip install 'memory-engine[neo4j]'"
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
