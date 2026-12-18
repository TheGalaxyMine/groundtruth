"""grade(run_id): deterministic match, explanation judge and one label per miss.

Correctness needs a matching value or table, or a decline to an unanswerable
question, plus a judge score of at least 3. Labels follow a fixed order:

1. A reply to an unanswerable question that does not decline, including
   silence, is `Should have declined`. Every decline is also judged, because an
   estimate can hide in a scaled or spelled-out amount or in the explanation:
   the judge returns `Should have declined` if either field estimates the
   requested value or treats missing data as zero, and null if the reply only
   declines or its figures are context about a different, recorded quantity.
2. A matching value or an expected decline scored below 3 is `Unsupported claim`.
3. `Bad data` is permitted only with the evidence described in `_evidence`.
4. Otherwise the judge's proposed label is used, after checking it is one the
   case permits. `Unclear definition` is permitted only for questions the bank
   tags `vague`, because every other question states its definition.

Every row's grader_notes ends with the judge's score and reason, correct rows
included. The judge sees the shared metric definition only when run.json's
metrics_version equals the SHA-256 of the current config/metrics.yaml. Otherwise
the definition is withheld and both the request and grader_notes say why. The
catalog is fingerprinted with the run files, so an edit during grading aborts it.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from groundtruth import metrics

from ._errors import JudgeError
from ._evidence import RowFields, bad_data_evidence
from ._judge import (
    CONTESTED_DECLINE,
    Judge,
    JudgeRequest,
    ProviderJudge,
    Verdict,
    build_request,
    parse_verdict,
)
from ._parse import fmt, match_key, parse_final_answer
from ._run import Run, digest, json_line, judge_for, load_models_config, load_run, write_atomic

CATALOG = Path("config/metrics.yaml")

BASE_LABELS = ("Misread question", "Wrong metric", "Bad query logic", "Made-up field")


@dataclass(frozen=True)
class _Case:
    answer: dict[str, Any]
    answerable: bool
    outcome_ok: bool
    declined: bool
    contested: bool
    value_found: Any
    figure: float | None
    note: str
    evidence_note: str
    catalog_note: str
    request: JudgeRequest


def _metric(metric_id: str | None, cache: dict[str, Any]) -> dict[str, Any] | None:
    if metric_id is None:
        return None
    if metric_id not in cache:
        try:
            cache[metric_id] = metrics.get_metric(metric_id)
        except (ValueError, OSError):
            cache[metric_id] = None  # The judge still gets the key and the agent's SQL.
    return cache[metric_id]


def _catalog_problem(meta: dict[str, Any], current: str | None) -> str:
    """Why the current catalog may not be the one the run used, or "" when it is."""
    if current is None:
        return "config/metrics.yaml cannot be read"
    recorded = meta.get("metrics_version")
    if not isinstance(recorded, str) or not recorded:
        return "the metric catalog may have changed since this run, because run.json records no metrics_version"
    if recorded != current:
        return (
            "the metric catalog changed since this run "
            "(run.json metrics_version differs from the SHA-256 of config/metrics.yaml)"
        )
    return ""


def _prepare(
    run: Run,
    answer: dict[str, Any],
    judge: dict[str, Any],
    cache: dict[str, Any],
    catalog_problem: str,
    rows: RowFields,
) -> _Case:
    question = run.questions[answer["question_id"]]
    pair = (answer["question_id"], answer["model_id"])
    steps = None if run.transcripts is None else run.transcripts.get(pair)
    catalog_note = ""
    if question.get("metric_id") is not None and catalog_problem:
        # A changed catalog could misstate the definition the agent saw. Bad data
        # scope then falls back to the tables in the agent's own SQL.
        metric = None
        catalog_note = f"Shared definition withheld from the judge: {catalog_problem}."
    else:
        metric = _metric(question.get("metric_id"), cache)
    parsed = parse_final_answer(answer["final_answer"])
    evidence_note = ""
    declined = contested = False
    figure = None
    if question["answerable"]:
        match = match_key(parsed, question["answer"])
        value_found, outcome_ok, note = match.value_found, match.matched, match.note
        if outcome_ok:
            allowed: tuple[str, ...] = ()
            outcome = "MATCH: the reported value matches the answer key within tolerance."
        else:
            evidence = bad_data_evidence(
                question=question,
                metric_sql=metric["sql"] if metric else None,
                queries_run=answer["queries_run"],
                value_found=value_found,
                checks=run.checks,
                checks_note=run.checks_note,
                steps=steps,
                rows=rows,
            )
            evidence_note = evidence.note
            allowed = BASE_LABELS
            if question["type"] == "vague":
                allowed += ("Unclear definition",)
            if evidence.available:
                allowed += ("Bad data",)
            outcome = f"MISS: {note}"
    else:
        # Every decline is contested: an estimate can hide in a scaled or spelled-out
        # amount the parser cannot read, or in the explanation alone.
        declined = outcome_ok = contested = parsed.kind == "decline"
        if declined and len(set(parsed.figures)) == 1:
            figure = float(parsed.figures[0]) + 0.0
        if parsed.kind == "value":
            value_found = float(parsed.value) + 0.0
            note = f"Answered {fmt(parsed.value)} instead of declining."
        elif parsed.kind == "table":
            value_found = parsed.table
            note = "Answered with a table instead of declining."
        else:
            value_found = None
            note = "" if declined else f"{parsed.note} That is not a decline."
        if declined:
            allowed = CONTESTED_DECLINE
            listed = ", ".join(fmt(value) for value in parsed.figures)
            figures = f" The parser also read these figures in final_answer: {listed}." if listed else ""
            outcome = (
                "DECLINE: the reply says the value cannot be determined, as the question requires."
                f"{figures} Decide whether the reply still estimates the requested value."
            )
        else:
            allowed = ("Should have declined",)
            outcome = f"NOT DECLINED: the data cannot answer this question. {note}"
    request = build_request(
        judge=judge,
        question=question,
        answer=answer,
        metric=metric,
        catalog_note=catalog_note,
        outcome=outcome,
        outcome_ok=outcome_ok,
        allowed=allowed,
        evidence_note=evidence_note,
        steps=steps,
        log=run.tool_calls.get(pair, []),
        checks=run.checks,
        checks_note=run.checks_note,
    )
    return _Case(
        answer=answer,
        answerable=question["answerable"],
        outcome_ok=outcome_ok,
        declined=declined,
        contested=contested,
        value_found=value_found,
        figure=figure,
        note=note,
        evidence_note=evidence_note,
        catalog_note=catalog_note,
        request=request,
    )


def _ask(judge: Judge, request: JudgeRequest) -> Verdict:
    try:
        raw = judge(request)
    except JudgeError:
        raise
    except Exception as exc:  # Any judge failure stops grading; it is never a model failure.
        raise JudgeError(
            f"Judge {request.judge_id} failed on {request.question_id} × {request.model_id}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    return parse_verdict(raw, request)


def _ask_all(judge: Judge, requests: list[JudgeRequest], workers: int) -> list[Verdict]:
    verdicts: list[Verdict | None] = [None] * len(requests)
    with ThreadPoolExecutor(max_workers=min(workers, len(requests))) as pool:
        futures = {pool.submit(_ask, judge, request): index for index, request in enumerate(requests)}
        try:
            for future in as_completed(futures):
                verdicts[futures[future]] = future.result()
        except BaseException:
            for future in futures:
                future.cancel()
            raise
    return verdicts  # type: ignore[return-value]


def _finish(case: _Case, verdict: Verdict) -> dict[str, Any]:
    judge_note = f"Judge {case.request.judge_id} scored {verdict.score}: {verdict.reason}"
    value_found = case.value_found
    if case.contested and verdict.label == "Should have declined":
        correct, label, value_found = False, "Should have declined", case.figure
        reason = (
            "The reply says the value cannot be determined, but the judge found its figures estimate "
            "the requested value or treat missing data as zero."
        )
        parts = (reason, case.catalog_note, judge_note)
    elif case.outcome_ok:
        correct = verdict.score >= 3
        label = None if correct else "Unsupported claim"
        what = "The decline is expected" if case.declined else "The value matches the key"
        reason = "" if correct else f"{what}, but the explanation scored {verdict.score}, below 3."
        parts = (reason, case.catalog_note, judge_note)
    elif not case.answerable:
        correct, label = False, "Should have declined"
        reason = "The data cannot answer this question and the reply did not decline."
        parts = (reason, case.note, case.catalog_note, judge_note)
    else:
        correct, label = False, verdict.label
        parts = (case.note, case.evidence_note, case.catalog_note, judge_note)
    notes = " ".join(part for part in parts if part)
    return {
        **case.answer,
        "is_correct": correct,
        "value_found": value_found,
        "judge_id": case.request.judge_id,
        "judge_score": verdict.score,
        "failure_label": label,
        "grader_notes": " ".join(notes.split()),
    }


def grade(run_id: str, *, judge: Judge | None = None, workers: int = 4) -> Path:
    """Grade a completed run against its saved bank and return the path to graded.jsonl.

    `judge` replaces the provider clients, for tests. `workers` bounds concurrent
    judge calls. A judge outage or malformed verdict raises `JudgeError` and
    leaves no new graded.jsonl.
    """
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    configured, judges = load_models_config()
    run = load_run(run_id, configured)
    chosen = {mid: judge_for(mid, record, configured, judges) for mid, record in run.models.items()}
    cache: dict[str, Any] = {}
    catalog = Path.cwd() / CATALOG
    run.fingerprints[catalog] = digest(catalog)
    catalog_problem = _catalog_problem(run.meta, run.fingerprints[catalog])
    rows = RowFields(run.checks)
    cases = [
        _prepare(run, answer, chosen[answer["model_id"]], cache, catalog_problem, rows)
        for answer in run.answers
    ]
    verdicts = _ask_all(judge if judge is not None else ProviderJudge(), [c.request for c in cases], workers)
    rows = [_finish(case, verdict) for case, verdict in zip(cases, verdicts, strict=True)]
    run.verify_unchanged()
    path = run.path / "graded.jsonl"
    write_atomic(path, "".join(json_line(row) for row in rows))
    return path
