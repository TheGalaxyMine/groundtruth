"""Read the server's tool_calls.jsonl by question and model and check it against the transcript."""

import json
from collections import defaultdict
from pathlib import Path

from ._errors import TraceMismatch


class TraceIndex:
    """Index this run's server log incrementally; the servers only ever append."""

    def __init__(self, path: Path, run_id: str):
        self.path = path
        self.run_id = run_id
        self._offset = 0
        self._partial = b""
        self._entries: dict[tuple, list[dict]] = defaultdict(list)

    def entries(self, question_id: str, model_id: str) -> list[dict]:
        self._refresh()
        return list(self._entries.get((question_id, model_id), ()))

    def _refresh(self) -> None:
        try:
            with self.path.open("rb") as stream:
                stream.seek(self._offset)
                chunk = stream.read()
        except FileNotFoundError:
            return
        self._offset += len(chunk)
        *lines, self._partial = (self._partial + chunk).split(b"\n")
        for line in lines:
            try:
                entry = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue  # a damaged line cannot be attributed; reconciliation will notice
            if isinstance(entry, dict) and entry.get("run_id") == self.run_id:
                self._entries[entry.get("question_id"), entry.get("model_id")].append(entry)


def summarize(entries: list[dict]) -> tuple[list[str], int]:
    """SQL attempted through run_query, in order, and the count of every logged call."""
    queries = [
        entry["input"]["sql"]
        for entry in entries
        if entry.get("tool") == "run_query"
        and isinstance(entry.get("input"), dict)
        and isinstance(entry["input"].get("sql"), str)
    ]
    return queries, len(entries)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def reconcile(steps: list[dict], entries: list[dict]) -> None:
    """Require the logged calls to match the transcript's calls one for one, in order."""
    expected = [
        (step["tool"], _canonical(step["input"]), step["status"])
        for step in steps
        if step["type"] == "tool_call"
    ]
    logged = [
        (entry.get("tool"), _canonical(entry.get("input")), "ok" if entry.get("status") == "ok" else "error")
        for entry in entries
    ]
    if expected == logged:
        return
    position = next(
        (index for index, (a, b) in enumerate(zip(expected, logged)) if a != b),
        min(len(expected), len(logged)),
    )
    raise TraceMismatch(
        f"The server trace does not match the transcript: {len(logged)} logged call(s),"
        f" {len(expected)} in the transcript, first difference at call {position + 1}"
    )
