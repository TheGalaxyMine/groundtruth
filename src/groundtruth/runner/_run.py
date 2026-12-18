"""Ask every selected model every bank question and keep the evidence for grading."""

import os
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import anyio

from . import _config
from ._agent import converse
from ._config import credential_names, load_models, read_prompt, resolve_credentials, select_models, sha256_hex
from ._errors import FATAL, ProviderError, RunError, RunInterrupted, ToolServerError, TraceMismatch
from ._files import allocate_run, append_jsonl, write_atomic, write_json
from ._inputs import read_bank, read_check_report
from ._limits import limits
from ._mcp import TOOL_NAMES, leaf, open_stdio_session, server_environment
from ._providers import CLIENT_FACTORIES, make_provider
from ._reply import parse_final_reply
from ._trace import TraceIndex, reconcile, summarize


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Deps:
    """Everything that touches the outside world, swappable in tests."""

    clients: Mapping[str, Callable] = field(default_factory=lambda: dict(CLIENT_FACTORIES))
    open_session: Callable = open_stdio_session
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = _utc_now
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))


def default_deps() -> Deps:
    return Deps()


def run(models: Sequence[str], questions: Path, *, max_workers: int = 1) -> str:
    """Ask each model each question in the bank and return the completed run ID.

    Writes `results/runs/<run_id>/` under the working directory. Raises before
    creating a run for unknown models, missing keys, a bad bank or a failing
    data check, and raises `RunError` naming the run if any question and model
    end without an answer.
    """
    return execute(models, questions, max_workers=max_workers, deps=default_deps())


class _Redactor:
    def __init__(self, secrets):
        # Clients receive stripped keys, so hide both forms; longest first.
        forms = {form for secret in secrets for form in (secret, secret.strip())}
        self._secrets = sorted({s for s in forms if len(s) >= 4}, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[redacted]")
        return text

    def scrub(self, value):
        if isinstance(value, str):
            return self(value)
        if isinstance(value, list):
            return [self.scrub(item) for item in value]
        if isinstance(value, dict):
            return {key: self.scrub(item) for key, item in value.items()}
        return value


class _Stop(Exception):
    """A fatal error in one pair that ends the whole run."""

    def __init__(self, error: BaseException):
        super().__init__(str(error))
        self.error = error


class _Interrupted(Exception):
    """Ctrl-C reached a pair directly; stop the others, then re-raise outside the event loop."""


def _pair_only(error: BaseException) -> bool:
    return (
        (isinstance(error, ProviderError) and error.kind != FATAL)
        or (isinstance(error, ToolServerError) and not error.fatal)
        or isinstance(error, TraceMismatch)
    )


def _describe(error: BaseException) -> str:
    if isinstance(error, (ProviderError, ToolServerError, TraceMismatch)):
        return str(error)
    return f"{type(error).__name__}: {error}"


class _Run:
    def __init__(self, *, run_id, directory, bank, selected, providers, instructions, deps, hidden, redact, max_workers):
        self.run_id = run_id
        self.directory = directory
        self.bank = bank
        self.selected = selected
        self.records = {record["id"]: record for record in selected}
        self.providers = providers
        self.instructions = instructions
        self.deps = deps
        self.hidden = hidden
        self.redact = redact
        self.max_workers = max_workers
        self.trace = TraceIndex(directory / "tool_calls.jsonl", run_id)
        self.versions: dict[str, list[str]] = {record["id"]: [] for record in selected}
        self.failures: list[tuple[str, str]] = []
        self.answered = 0
        self.fatal: BaseException | None = None
        self.interrupted = False

    @property
    def total(self) -> int:
        return len(self.bank) * len(self.selected)

    async def execute(self) -> None:
        # Bank order, then model order; workers take the next pair as they finish.
        pairs = iter([(question, model) for question in self.bank for model in self.selected])
        async with anyio.create_task_group() as group:
            for _ in range(min(self.max_workers, self.total)):
                group.start_soon(self._worker, pairs, group.cancel_scope)

    async def _worker(self, pairs: Iterator, scope: anyio.CancelScope) -> None:
        for question, model in pairs:
            if self.fatal is not None:
                return
            try:
                await self._pair(question, model)
            except _Stop as stop:
                if self.fatal is None:
                    self.fatal = stop.error
                scope.cancel()
                return
            except _Interrupted:
                self.interrupted = True
                scope.cancel()
                return

    async def _pair(self, question: dict, model: dict) -> None:
        question_id, model_id = question["question_id"], model["id"]
        steps: list[dict] = []
        try:
            answer = await self._answer(question, model, steps)
        except BaseException as raised:
            error = leaf(raised)
            if isinstance(error, (anyio.get_cancelled_exc_class(), KeyboardInterrupt)):
                if self.fatal is not None:
                    reason = "cancelled because the run stopped after a fatal error"
                else:
                    reason = "interrupted before this question finished (the run was stopped, e.g. by Ctrl-C)"
                self._fail(question_id, model_id, steps, reason)
                if isinstance(error, KeyboardInterrupt):
                    # Escaping a task would bypass the task group; let the worker cancel the rest.
                    raise _Interrupted from raised
                raise
            self._fail(question_id, model_id, steps, _describe(error))
            if _pair_only(error):
                return
            if isinstance(error, Exception):
                raise _Stop(error) from raised
            raise
        self._transcript(question_id, model_id, steps)
        append_jsonl(self.directory / "answers.jsonl", answer)
        self.answered += 1

    async def _answer(self, question: dict, model: dict, steps: list[dict]) -> dict:
        question_id, model_id = question["question_id"], model["id"]
        env = server_environment(self.deps.environ, self.run_id, question_id, model_id, self.hidden)
        async with self.deps.open_session(self.run_id, question_id, model_id, env) as server:
            tools = await server.list_tools()
            names = [tool["name"] for tool in tools]
            if sorted(names) != sorted(TOOL_NAMES):
                raise ToolServerError(f"The MCP server offers {names}, not the four GroundTruth tools", fatal=True)
            # Only the common instructions and the question text reach the model.
            conversation = self.providers[model_id].start(self.instructions, question["text"], tools)
            outcome = await converse(
                conversation, server, steps, sleep=self.deps.sleep, clock=self.deps.clock, redact=self.redact
            )
        entries = self.trace.entries(question_id, model_id)
        reconcile(steps, entries)
        queries, calls = summarize(entries)
        final_answer, explanation = parse_final_reply(outcome.final_text)
        for version in outcome.versions:
            if version not in self.versions[model_id]:
                self.versions[model_id].append(version)
        rates = self.records[model_id]
        cost = (
            outcome.tokens_in * rates["input_usd_per_million"] + outcome.tokens_out * rates["output_usd_per_million"]
        ) / 1_000_000
        return {
            "run_id": self.run_id,
            "question_id": question_id,
            "model_id": model_id,
            "final_answer": final_answer,
            "explanation": explanation,
            "queries_run": queries,
            "tool_calls": calls,
            "tokens_in": outcome.tokens_in,
            "tokens_out": outcome.tokens_out,
            "seconds": outcome.seconds,
            "cost_usd": cost,
        }

    def _transcript(self, question_id: str, model_id: str, steps: list[dict]) -> None:
        record = {"run_id": self.run_id, "question_id": question_id, "model_id": model_id, "steps": steps}
        append_jsonl(self.directory / "transcripts.jsonl", self.redact.scrub(record))

    def _fail(self, question_id: str, model_id: str, steps: list[dict], message: str) -> None:
        """Keep the trace of an unanswered pair and log it. Never invent an answer."""
        message = self.redact(message)
        steps.append({"type": "error", "message": f"No answer: {message}"})
        self._transcript(question_id, model_id, steps)
        append_jsonl(
            self.directory / "errors.jsonl",
            {
                "run_id": self.run_id,
                "question_id": question_id,
                "model_id": model_id,
                "error": message,
                "failed_at": self.deps.now().astimezone(UTC).isoformat(),
            },
        )
        self.failures.append((question_id, model_id))


def _finish(directory: Path, manifest: dict, state: _Run, complete: bool, now: datetime) -> None:
    manifest["status"] = "complete" if complete else "incomplete"
    manifest["completed_at"] = now.astimezone(UTC).isoformat() if complete else None
    for model in manifest["models"]:
        model["resolved_versions"] = list(state.versions.get(model["id"], []))
    write_json(directory / "run.json", manifest)


def execute(models: Sequence[str], questions: Path, *, max_workers: int = 1, deps: Deps) -> str:
    """`run` with explicit dependencies."""
    if isinstance(max_workers, bool) or not isinstance(max_workers, int) or max_workers < 1:
        raise ValueError("max_workers must be a positive integer")

    # Refuse to start before creating anything.
    configured = load_models()
    selected = select_models(models, configured)
    keys = resolve_credentials(selected, deps.environ)
    prompt, instructions = read_prompt()
    metrics = _config.METRICS_PATH.read_bytes()
    bank_bytes, bank = read_bank(Path(questions))
    report_bytes, report = read_check_report()
    providers = {
        record["id"]: make_provider(record, deps.clients[record["provider"]](record, keys[record["id"]]))
        for record in selected
    }
    for provider in providers.values():
        # Local models: fail fast if the server is down or lacks the model; record its digest.
        if preflight := getattr(provider, "preflight", None):
            preflight()
    hidden = credential_names(configured)
    redact = _Redactor(deps.environ.get(name, "") for name in hidden)

    started = deps.now().astimezone(UTC)
    run_id, directory = allocate_run(started.date())
    write_atomic(directory / "questions.jsonl", bank_bytes)
    write_atomic(directory / "checks.json", report_bytes)
    write_atomic(directory / "prompt.md", prompt)
    for name in ("answers.jsonl", "transcripts.jsonl", "errors.jsonl", "tool_calls.jsonl"):
        (directory / name).touch()
    manifest = {
        "run_id": run_id,
        "status": "running",
        "started_at": started.isoformat(),
        "completed_at": None,
        "dataset": report["dataset"],
        "dataset_version": report["version"],
        "prompt_version": sha256_hex(prompt),
        "metrics_version": sha256_hex(metrics),
        "questions_sha256": sha256_hex(bank_bytes),
        "models": [{**record, "resolved_versions": []} for record in selected],
        "limits": limits(),
    }
    write_json(directory / "run.json", manifest)

    state = _Run(
        run_id=run_id,
        directory=directory,
        bank=bank,
        selected=selected,
        providers=providers,
        instructions=instructions,
        deps=deps,
        hidden=hidden,
        redact=redact,
        max_workers=max_workers,
    )
    try:
        anyio.run(state.execute)
    except BaseException as raised:
        _finish(directory, manifest, state, False, deps.now())
        error = leaf(raised)
        if isinstance(error, Exception):
            raise RunError(run_id, redact(_describe(error))) from raised
        if isinstance(error, KeyboardInterrupt):
            raise RunInterrupted(run_id) from None  # Ctrl-C, possibly wrapped by the task group
        raise
    if state.interrupted:
        _finish(directory, manifest, state, False, deps.now())
        raise RunInterrupted(run_id)

    complete = state.fatal is None and not state.failures and state.answered == state.total
    _finish(directory, manifest, state, complete, deps.now())
    progress = f"{state.answered} of {state.total} question-model pairs answered; see errors.jsonl"
    if state.fatal is not None:
        raise RunError(run_id, f"stopped after a fatal error: {redact(_describe(state.fatal))} ({progress})") from state.fatal
    if not complete:
        raise RunError(run_id, progress)
    return run_id
