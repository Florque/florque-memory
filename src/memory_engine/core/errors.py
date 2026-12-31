"""Error types. `code` is what agents see in the JSON error envelope."""

from __future__ import annotations

import difflib
from collections.abc import Iterable


def close_match(word: str, options: Iterable[str]) -> str | None:
    """The option `word` was most likely meant to be, ignoring case, or None."""
    by_lower = {str(option).lower(): str(option) for option in options}
    wanted = word.strip().lower()
    found = difflib.get_close_matches(wanted, by_lower, n=1, cutoff=0.6)
    if not found and len(wanted) > 3:  # `due_date` for `due`
        found = [o for o in by_lower if len(o) >= 3 and (wanted.startswith(o) or o.startswith(wanted))][:1]
    return by_lower[found[0]] if found else None


def did_you_mean(word: str, options: Iterable[str]) -> str:
    """` (did you mean `x`?)`, or an empty string when nothing is close."""
    match = close_match(word, options)
    return f" (did you mean `{match}`?)" if match else ""


class MemoryEngineError(Exception):
    """`message` and `issues` are written for the caller. `detail` is the raw underlying error, if any:
    for debugging only, never the explanation."""

    code = "error"

    def __init__(self, message: str, issues: Iterable[str] = (), detail: str | None = None):
        super().__init__(message)
        self.message = message
        self.issues = list(issues)
        self.detail = detail

    def __str__(self) -> str:
        if not self.issues:
            return self.message
        return self.message + "\n" + "\n".join(f"  - {issue}" for issue in self.issues)


class OntologyError(MemoryEngineError):
    """The ontology file itself is invalid or uses unsupported LinkML."""

    code = "ontology_error"


class ValidationError(MemoryEngineError):
    """A request does not fit the ontology."""

    code = "validation_error"


class NotFoundError(MemoryEngineError):
    code = "not_found"


class DatabaseError(MemoryEngineError):
    """The database failed a request (driver-neutral; drivers translate their native errors)."""

    code = "database_error"


class DatabaseUnavailableError(DatabaseError):
    """The database cannot be reached or opened."""

    code = "database_unavailable"


class OntologyMismatchError(DatabaseError):
    """The database was created for a different ontology or project; nothing was written."""

    code = "ontology_mismatch"


class QueryError(MemoryEngineError):
    """A read-only query was refused or failed (wrong connection, syntax, or a write the database refused)."""

    code = "query_failed"


class DatabaseBusyError(DatabaseUnavailableError):
    """An embedded database file is locked by another process."""

    code = "database_busy"


class RemoteRejectedError(MemoryEngineError):
    """A remote project refused a push, or a check before the upload did. Nothing was changed there."""

    code = "remote_rejected"


class RemoteOntologyError(RemoteRejectedError):
    """The remote project is another one, or its ontology does not accept this graph. Nothing was uploaded."""

    code = "remote_ontology_mismatch"


class RemoteUnavailableError(MemoryEngineError):
    """The remote cannot be reached, failed, or gave an answer that cannot be used."""

    code = "remote_unavailable"
