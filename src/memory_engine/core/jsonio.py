"""JSON text for graph values, shared by the JSON driver and the JSONL snapshots (core/transfer.py).

JSON has no dates, so typed values carry their type: `{"$date": "2027-03-31"}`,
`{"$datetime": "2027-03-31T12:00:00.000000Z"}` (always UTC) and `{"$float": "nan"}` for non-finite floats.
Property values are scalars or lists of scalars, never objects, so the tags cannot clash with data.
"""

from __future__ import annotations

import json
import math
import os
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any


def utc(value: datetime) -> datetime:
    """Aware UTC datetime; a naive one is taken as UTC, as the Ladybug driver does."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def encode(value: Any) -> Any:
    if isinstance(value, datetime):  # before date: a datetime is a date too
        text = utc(value).replace(tzinfo=None).isoformat(timespec="microseconds")
        return {"$datetime": f"{text}Z"}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    if isinstance(value, float) and not math.isfinite(value):
        return {"$float": repr(value)}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise ValueError(f"cannot store a value of type {type(value).__name__}")


def decode(value: Any) -> Any:
    if isinstance(value, list):
        return [decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        [(tag, text)] = value.items()
        if isinstance(text, str):
            if tag == "$datetime":
                return utc(datetime.fromisoformat(text))
            if tag == "$date":
                return date.fromisoformat(text)
            if tag == "$float":
                return float(text)
    raise ValueError(f"unknown value {json.dumps(value, ensure_ascii=False)}")


def decode_props(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("`props` must be an object")
    props = {}
    for key, value in raw.items():
        try:
            props[key] = decode(value)
        except ValueError as exc:
            raise ValueError(f"`{key}`: {exc}") from None
    return props


def dumps(value: Any) -> str:
    """One line of JSON. Key order is the caller's; text stays readable (no \\u escapes)."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):  # a text merge can keep both sides; json.loads would drop one silently
        keys = [k for k, _ in pairs]
        raise ValueError(f"duplicate key `{next(k for k in keys if keys.count(k) > 1)}`")
    return result


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def loads(text: str) -> Any:
    """Strict JSON: duplicate keys and NaN/Infinity literals raise ValueError."""
    try:
        return json.loads(text, object_pairs_hook=_unique, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("nested too deeply") from None


def write_atomic(path: Path, data: bytes) -> None:
    """Replace `path` in one step: readers see the old or the new content, never a part of it."""
    tmp = path.with_name(f".{path.name[:80]}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
