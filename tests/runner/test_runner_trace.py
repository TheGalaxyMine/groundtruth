"""TraceIndex reads only whole lines of this run's server log."""

import json

import pytest

from groundtruth.runner._errors import TraceMismatch
from groundtruth.runner._trace import TraceIndex, reconcile, summarize


def line(question_id, tool="run_query", run_id="2026-12-17", sql="SELECT 1"):
    entry = {"run_id": run_id, "question_id": question_id, "model_id": "claude", "tool": tool, "input": {"sql": sql}, "status": "ok"}
    return json.dumps(entry, ensure_ascii=False) + "\n"  # as the server writes it


def test_a_partial_last_line_waits_for_the_rest(tmp_path):
    path = tmp_path / "tool_calls.jsonl"
    first, second = line("q1"), line("q2", sql="SELECT 2")
    path.write_bytes((first + second[:25]).encode())
    index = TraceIndex(path, "2026-12-17")

    assert len(index.entries("q1", "claude")) == 1
    assert index.entries("q2", "claude") == []

    with path.open("ab") as stream:
        stream.write(second[25:].encode())
    [entry] = index.entries("q2", "claude")
    assert entry["input"] == {"sql": "SELECT 2"}
    assert len(index.entries("q1", "claude")) == 1  # nothing counted twice


def test_a_line_split_inside_a_multibyte_character_is_decoded_whole(tmp_path):
    path = tmp_path / "tool_calls.jsonl"
    data = line("q1", sql="SELECT 'Dallas – Hub'").encode()
    cut = data.index("–".encode()) + 1  # mid-character
    path.write_bytes(data[:cut])
    index = TraceIndex(path, "2026-12-17")
    assert index.entries("q1", "claude") == []
    with path.open("ab") as stream:
        stream.write(data[cut:])
    assert index.entries("q1", "claude")[0]["input"]["sql"] == "SELECT 'Dallas – Hub'"


def test_other_runs_and_damaged_lines_are_ignored(tmp_path):
    path = tmp_path / "tool_calls.jsonl"
    path.write_text(line("q1", run_id="2026-12-16") + "{not json\n" + line("q1"))
    assert len(TraceIndex(path, "2026-12-17").entries("q1", "claude")) == 1


def test_a_missing_log_has_no_entries(tmp_path):
    assert TraceIndex(tmp_path / "absent.jsonl", "2026-12-17").entries("q1", "claude") == []


def test_summary_and_reconciliation():
    entries = [json.loads(line("q1", tool="list_metrics")), json.loads(line("q1")), dict(json.loads(line("q1")), status="timeout")]
    assert summarize(entries) == (["SELECT 1", "SELECT 1"], 3)
    steps = [
        {"type": "tool_call", "tool": e["tool"], "input": e["input"], "status": "ok" if e["status"] == "ok" else "error"}
        for e in entries
    ]
    reconcile(steps, entries)
    with pytest.raises(TraceMismatch, match="call 3"):
        reconcile(steps[:2] + [dict(steps[2], status="ok")], entries)
