"""UTF-8 CSVs with headers: empty fields for nulls, JSON for nested fields, no exponent notation."""

import csv
import json
import math
import os
import tempfile
from collections.abc import Iterable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any


def cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Exports hold only finite numbers.")
        # The shortest round-trip digits, written positionally: 5.4e-06 becomes 0.0000054.
        return format(Decimal(repr(value)), "f")
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return str(value)


def json_cell(text: str | None) -> str:
    """A stored JSON value: numbers keep the number format, other values stay JSON."""
    if text is None:
        return ""
    value = json.loads(text)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return cell(value)
    return text


def write_csv(path: Path, header: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    """Replace `path` atomically so Power BI never reads a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(header)
            for row in rows:
                writer.writerow([value if isinstance(value, str) else cell(value) for value in row])
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
