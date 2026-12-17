"""Timeouts, call logs and session identifiers."""

import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from mcp_helpers import (
    CLIENT_NAME,
    error_text,
    mcp_session,
    payload,
    read_log,
    server_environment,
)

from groundtruth import mcp_server

SLOW = (
    "SELECT COUNT(*) FROM inventory_daily a, inventory_daily b, inventory_daily c"
    " WHERE hash(a.on_hand_units, b.units_shipped, c.units_received) = 0"
)
FIELDS = {
    "run_id",
    "question_id",
    "model_id",
    "agent",
    "tool",
    "input",
    "started_at",
    "elapsed_ms",
    "status",
    "error",
}


def test_timeout_interrupts_the_query_and_frees_the_server(project, monkeypatch):
    from groundtruth.mcp_server import _query

    monkeypatch.setattr(_query, "TIMEOUT_SECONDS", 0.5)
    threads = threading.active_count()
    started = time.monotonic()
    with pytest.raises(mcp_server.QueryTimeout):
        mcp_server.run_query(SLOW)
    assert time.monotonic() - started < 5
    # The worker thread has stopped, not merely been abandoned.
    assert threading.active_count() == threads
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM products")["rows"] == [[30]]


def test_ten_second_timeout_over_stdio_is_logged_once(project):
    async def scenario():
        async with mcp_session(project) as client:
            started = time.monotonic()
            slow = await client.call_tool("run_query", {"sql": SLOW})
            elapsed = time.monotonic() - started
            after = payload(
                await client.call_tool(
                    "run_query", {"sql": "SELECT COUNT(*) AS n FROM warehouses"}
                )
            )
            return slow, elapsed, after

    slow, elapsed, after = anyio.run(scenario)
    assert "10 seconds" in error_text(slow)
    assert 10 <= elapsed < 20
    assert after["rows"] == [[2]]

    first, second = read_log(project / "results/mcp_calls.jsonl")
    assert first["status"] == "timeout" and "10 seconds" in first["error"]
    assert first["input"] == {"sql": SLOW}
    assert 10_000 <= first["elapsed_ms"] < 20_000
    assert second["status"] == "ok" and second["error"] is None


def test_standalone_calls_are_logged_once_each(project):
    calls = [
        ("list_metrics", {}),
        ("get_metric", {"id": "nope"}),
        ("describe_table", {"table": "products"}),
        ("run_query", {"sql": "DROP TABLE products"}),
        ("run_query", {"sql": "SELECT COUNT(*) AS n FROM orders"}),
        ("not_a_tool", {"x": 1}),
    ]
    window_start = datetime.now(UTC)

    async def scenario():
        async with mcp_session(project) as client:
            return [await client.call_tool(name, args) for name, args in calls]

    results = anyio.run(scenario)
    window_end = datetime.now(UTC)
    assert [r.is_error for r in results] == [False, True, False, True, False, True]

    records = read_log(project / "results/mcp_calls.jsonl")
    assert len(records) == len(calls)
    assert not (project / "results/runs").exists()
    for record, (name, args), result in zip(records, calls, results, strict=True):
        assert set(record) == FIELDS
        assert record["run_id"] is record["question_id"] is record["model_id"] is None
        assert record["agent"] == CLIENT_NAME
        assert record["tool"] == name
        assert record["input"] == args
        started = datetime.fromisoformat(record["started_at"])
        assert started.utcoffset() == timedelta(0)
        assert window_start - timedelta(seconds=1) <= started <= window_end
        assert isinstance(record["elapsed_ms"], (int, float))
        assert record["elapsed_ms"] >= 0
        if result.is_error:
            assert record["status"] == "error"
            assert record["error"] == result.content[0].text
        else:
            assert record["status"] == "ok" and record["error"] is None


def test_runner_sessions_log_to_the_run_with_distinct_questions(project):
    async def ask(question_id, sql):
        async with mcp_session(
            project,
            GROUNDTRUTH_RUN_ID="2026-12-13-02",
            GROUNDTRUTH_QUESTION_ID=question_id,
            GROUNDTRUTH_MODEL_ID="claude",
        ) as client:
            await client.call_tool("list_metrics", {})
            await client.call_tool("run_query", {"sql": sql})

    async def scenario():
        await ask("q-0001", "SELECT 1 AS one")
        await ask("q-0002", "UPDATE products SET unit_cost = 0")

    anyio.run(scenario)
    assert not (project / "results/mcp_calls.jsonl").exists()
    records = read_log(project / "results/runs/2026-12-13-02/tool_calls.jsonl")
    assert [(r["question_id"], r["tool"], r["status"]) for r in records] == [
        ("q-0001", "list_metrics", "ok"),
        ("q-0001", "run_query", "ok"),
        ("q-0002", "list_metrics", "ok"),
        ("q-0002", "run_query", "error"),
    ]
    for record in records:
        assert record["run_id"] == "2026-12-13-02"
        assert record["model_id"] == "claude"
        assert record["agent"] == CLIENT_NAME


def start_server(cwd, **session):
    return subprocess.run(
        [sys.executable, "-m", "groundtruth.mcp_server"],
        cwd=cwd,
        env=server_environment(**session),
        input="",
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize(
    "session",
    [
        {"GROUNDTRUTH_RUN_ID": "2026-12-13"},
        {
            "GROUNDTRUTH_RUN_ID": "2026-12-13",
            "GROUNDTRUTH_QUESTION_ID": "q-0001",
        },
        {
            "GROUNDTRUTH_RUN_ID": "../../outside",
            "GROUNDTRUTH_QUESTION_ID": "q-0001",
            "GROUNDTRUTH_MODEL_ID": "claude",
        },
        {
            "GROUNDTRUTH_RUN_ID": "2026-12-13",
            "GROUNDTRUTH_QUESTION_ID": "",
            "GROUNDTRUTH_MODEL_ID": "claude",
        },
    ],
)
def test_refuses_incomplete_or_unsafe_session_identifiers(project, session):
    result = start_server(project, **session)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "GROUNDTRUTH_" in result.stderr
    assert not (project / "results").exists()


def test_refuses_to_serve_an_incomplete_load(tmp_path, checked_project):
    (tmp_path / "config").symlink_to(checked_project / "config")
    (tmp_path / "data").mkdir()
    (tmp_path / "data/groundtruth.duckdb").symlink_to(
        checked_project / "data/groundtruth.duckdb"
    )
    result = start_server(tmp_path)
    assert result.returncode != 0
    assert result.stdout == ""
    assert "check report" in result.stderr.lower()


# regexp_replace ignores interrupt() until it finishes: about 1 s for 10M
# characters and about 20 s for the reviewer's 150M.
STUBBORN = "SELECT length(regexp_replace(repeat('ab', {n}), 'a', 'xyz', 'g')) AS n"


def wait_until(condition, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def query_threads():
    return [t for t in threading.enumerate() if t.name == "groundtruth-query"]


def test_uninterruptible_query_is_abandoned_promptly(project, monkeypatch):
    from groundtruth.mcp_server import _query

    monkeypatch.setattr(_query, "TIMEOUT_SECONDS", 0.2)
    started = time.monotonic()
    with pytest.raises(mcp_server.QueryTimeout):
        mcp_server.run_query(STUBBORN.format(n=20_000_000))
    assert time.monotonic() - started < 0.2 + _query.GRACE_SECONDS + 0.5
    assert query_threads(), "the stubborn query should still be finishing"

    monkeypatch.setattr(_query, "TIMEOUT_SECONDS", 10.0)
    started = time.monotonic()
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM products")["rows"] == [[30]]
    assert time.monotonic() - started < 1

    # The abandoned worker closes its own connection when DuckDB lets go.
    assert wait_until(lambda: not query_threads(), 30)
    assert _query.open_connections() == 0


def test_stubborn_query_over_stdio_returns_near_ten_seconds(project):
    async def scenario():
        async with mcp_session(project) as client:
            started = time.monotonic()
            slow = await client.call_tool(
                "run_query", {"sql": STUBBORN.format(n=150_000_000)}
            )
            elapsed = time.monotonic() - started
            started = time.monotonic()
            after = payload(
                await client.call_tool(
                    "run_query", {"sql": "SELECT COUNT(*) AS n FROM warehouses"}
                )
            )
            return slow, elapsed, after, time.monotonic() - started

    slow, elapsed, after, after_elapsed = anyio.run(scenario)
    assert "10 seconds" in error_text(slow)
    assert 10 <= elapsed < 12
    assert after["rows"] == [[2]] and after_elapsed < 2
    statuses = [r["status"] for r in read_log(project / "results/mcp_calls.jsonl")]
    assert statuses == ["timeout", "ok"]


def test_client_cancellation_is_logged_once_and_stops_the_query(project):
    async def scenario():
        async with mcp_session(project) as client:
            with anyio.move_on_after(1):
                await client.call_tool("run_query", {"sql": SLOW})
            started = time.monotonic()
            after = payload(
                await client.call_tool("run_query", {"sql": "SELECT 1 AS one"})
            )
            return after, time.monotonic() - started

    after, after_elapsed = anyio.run(scenario)
    assert after["rows"] == [[1]] and after_elapsed < 2
    first, second = read_log(project / "results/mcp_calls.jsonl")
    assert first["tool"] == "run_query" and first["input"] == {"sql": SLOW}
    assert first["status"] == "error" and first["error"] == "cancelled by client"
    assert first["elapsed_ms"] < 5000
    assert second["status"] == "ok"


def test_closing_the_session_mid_call_still_logs_it(project):
    async def scenario():
        async with (
            mcp_session(project) as client,
            anyio.create_task_group() as group,
        ):
            group.start_soon(client.call_tool, "run_query", {"sql": SLOW})
            await anyio.sleep(1)
            # Leaving the session closes the server while the call is running.
            group.cancel_scope.cancel()

    started = time.monotonic()
    anyio.run(scenario)
    assert time.monotonic() - started < 9
    log = project / "results/mcp_calls.jsonl"
    assert wait_until(log.exists, 5)
    [record] = read_log(log)
    assert record["status"] == "error" and record["error"] == "cancelled by client"


@pytest.fixture
def stuck_worker(monkeypatch):
    """Make validation ignore interrupt() until released, like a stubborn query."""
    from groundtruth.mcp_server import _query

    release = threading.Event()
    original = _query._validate

    def stuck(db, sql):
        if "stuck" in sql:
            release.wait(60)
        return original(db, sql)

    monkeypatch.setattr(_query, "_validate", stuck)
    monkeypatch.setattr(_query, "TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(_query, "GRACE_SECONDS", 0.05)
    yield release
    release.set()
    assert wait_until(lambda: _query.abandoned_queries() == 0, 10)


def test_abandoned_queries_are_capped(project, stuck_worker):
    from groundtruth.mcp_server import _query

    assert _query.MAX_ABANDONED == 2
    for _ in range(2):
        with pytest.raises(mcp_server.QueryTimeout):
            mcp_server.run_query("SELECT 1 AS stuck")
    assert _query.abandoned_queries() == 2

    started = time.monotonic()
    with pytest.raises(mcp_server.QueryBusy, match="Server busy") as caught:
        mcp_server.run_query("SELECT COUNT(*) AS n FROM products")
    assert "retry" in str(caught.value)
    assert isinstance(caught.value, mcp_server.QueryError)
    assert time.monotonic() - started < 0.5
    assert _query.open_connections() == 2  # refused before opening a connection

    stuck_worker.set()
    assert wait_until(lambda: _query.abandoned_queries() == 0, 10)
    assert wait_until(lambda: _query.open_connections() == 0, 10)
    assert mcp_server.run_query("SELECT COUNT(*) AS n FROM products")["rows"] == [[30]]


def test_concurrent_queries_below_the_cap_are_unaffected(project, stuck_worker):
    from concurrent.futures import ThreadPoolExecutor

    from groundtruth.mcp_server import _query

    with pytest.raises(mcp_server.QueryTimeout):
        mcp_server.run_query("SELECT 1 AS stuck")
    assert _query.abandoned_queries() == 1

    _query.TIMEOUT_SECONDS = 10.0  # restored by monkeypatch
    sql = "SELECT COUNT(*) AS n FROM order_lines"
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(mcp_server.run_query, [sql] * 6))
    assert [r["rows"] for r in results] == [[[13551]]] * 6


def test_busy_refusal_is_a_logged_tool_error(project, monkeypatch):
    from groundtruth.mcp_server import _query, _server

    monkeypatch.setattr(_query, "abandoned_queries", lambda: _query.MAX_ABANDONED)
    log = _server.CallLog(_server.Session(None, None, None))
    result = anyio.run(
        _server.handle_call, log, "agent", "run_query", {"sql": "SELECT 1 AS one"}
    )
    assert result.is_error
    assert result.content[0].text.startswith("Server busy")
    [record] = read_log(project / "results/mcp_calls.jsonl")
    assert record["status"] == "error" and record["error"].startswith("Server busy")
    assert record["tool"] == "run_query" and record["agent"] == "agent"


def test_failed_thread_start_releases_the_connection(project, monkeypatch):
    from groundtruth.mcp_server import _query

    class NoThreads(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(_query, "_Worker", NoThreads)
        with pytest.raises(RuntimeError, match="can't start new thread"):
            mcp_server.run_query("SELECT 1 AS one")
    assert _query.open_connections() == 0
    assert mcp_server.run_query("SELECT 1 AS one")["rows"] == [[1]]
