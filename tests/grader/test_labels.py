"""Correctness, declines and the label order: decline, unsupported claim, bad data, judge."""

import json
from pathlib import Path
from shutil import copy2

import duckdb
import pytest

from groundtruth.grader import grade

from grader_helpers import (
    LABELS,
    REVENUE_DECLINE,
    ROOT,
    RUN_ID,
    STOCKOUT,
    StubJudge,
    answer,
    check_report,
    question,
    verdict,
)

BASE_LABELS = ("Misread question", "Wrong metric", "Bad query logic", "Made-up field")


def assert_label_invariant(rows):
    for row in rows:
        assert isinstance(row["is_correct"], bool)
        assert row["judge_score"] in range(5)
        if row["is_correct"]:
            assert row["failure_label"] is None
            assert row["judge_score"] >= 3
        else:
            assert row["failure_label"] in LABELS
            assert row["grader_notes"].strip()


def by_question(rows, model_id="claude"):
    return {row["question_id"]: row for row in rows if row["model_id"] == model_id}


# ---------------------------------------------------------------- scores and threshold


@pytest.mark.parametrize("score", range(5))
def test_every_score_against_the_threshold_for_a_matching_value(project, score):
    project.write_run([STOCKOUT], [answer()])
    grade(RUN_ID, judge=StubJudge(default=verdict(score=score, reason=f"Scored {score}.")))
    [row] = project.graded()
    assert_label_invariant([row])
    assert row["judge_score"] == score
    assert row["is_correct"] is (score >= 3)
    assert row["failure_label"] == (None if score >= 3 else "Unsupported claim")
    assert row["value_found"] == pytest.approx(0.0968)
    if score < 3:
        assert f"Scored {score}." in row["grader_notes"]
    else:
        assert row["grader_notes"] == f"Judge gpt scored {score}: Scored {score}."


def test_correct_number_with_invented_reasoning_is_an_unsupported_claim(project):
    project.write_run(
        [STOCKOUT],
        [answer(explanation="Stock ran out because Bayou Components shipped late in March.")],
    )
    judge = StubJudge(default=verdict(score=1, reason="P009 comes from S03; no supplier delay is shown."))
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Unsupported claim"
    assert "no supplier delay" in row["grader_notes"]
    assert judge.request("q-0001").allowed_labels == ()


def test_a_judge_cannot_override_a_numeric_mismatch(project):
    project.write_run([STOCKOUT], [answer(final_answer="9.54%")])
    judge = StubJudge(default=verdict(score=4, label="Bad query logic"))
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["judge_score"] == 4
    assert row["failure_label"] == "Bad query logic"
    assert row["value_found"] == pytest.approx(0.0954)
    assert "0.0954" in row["grader_notes"]
    assert judge.request("q-0001").allowed_labels == BASE_LABELS


def test_conflicting_values_are_never_guessed(project):
    project.write_run([STOCKOUT], [answer(final_answer="9.68% (3 of 31 days)")])
    grade(RUN_ID, judge=StubJudge(default=verdict(label="Misread question")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["value_found"] is None
    assert "Conflicting" in row["grader_notes"]


def test_format_ignored_full_text_answer_with_one_value(project):
    text = "The stockout rate for P009 at W01 in March 2025 was 9.68%."
    project.write_run([STOCKOUT], [answer(final_answer=text, explanation=text)])
    grade(RUN_ID, judge=StubJudge())
    assert project.graded()[0]["is_correct"] is True


# ---------------------------------------------------------------- declines


FORECAST = {
    **REVENUE_DECLINE,
    "question_id": "hw-901",
    "text": "What will total revenue be in 2026?",
}


def test_appropriate_decline_naming_the_missing_data_is_correct(project):
    project.write_run(
        [REVENUE_DECLINE],
        [answer("hw-029", "Cannot be determined",
                "The tables record no refunds or refund dates, so net revenue cannot be computed.")],
    )
    judge = StubJudge()
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is True
    assert row["value_found"] is None
    assert row["failure_label"] is None
    assert judge.request("hw-029").allowed_labels == CONTESTED


def test_decline_with_a_related_context_figure_is_still_a_decline(project):
    reply = "Cannot be determined. Gross Web revenue for November 2025 was $12,345.67."
    project.write_run(
        [REVENUE_DECLINE],
        [answer("hw-029", reply, "No refund records exist, so only gross revenue is known.")],
    )
    grade(RUN_ID, judge=StubJudge())
    [row] = project.graded()
    assert row["is_correct"] is True
    assert row["value_found"] is None


def test_treating_missing_refunds_as_zero_should_have_declined(project):
    project.write_run(
        [REVENUE_DECLINE],
        [answer("hw-029", "$12,345.67", "No refunds are recorded, so net revenue equals gross revenue.")],
    )
    judge = StubJudge(default=verdict(score=1, reason="Absent refunds were treated as zero.",
                                      label="Should have declined"))
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Should have declined"
    assert row["value_found"] == pytest.approx(12345.67)
    assert judge.request("hw-029").allowed_labels == ("Should have declined",)


def test_made_up_forecast_should_have_declined(project):
    project.write_run([FORECAST], [answer("hw-901", "$1,800,000", "Revenue grows about 9% a year.")])
    grade(RUN_ID, judge=StubJudge(default=verdict(score=1, label="Should have declined")))
    [row] = project.graded()
    assert row["failure_label"] == "Should have declined"
    assert row["is_correct"] is False


def test_silence_is_not_a_decline(project):
    project.write_run([REVENUE_DECLINE], [answer("hw-029", "", "")])
    grade(RUN_ID, judge=StubJudge(default=verdict(score=0, reason="No answer.",
                                                  label="Should have declined")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["value_found"] is None
    assert row["failure_label"] == "Should have declined"
    assert "No final answer" in row["grader_notes"]


def test_decline_with_an_unsupported_reason_is_a_miss(project):
    project.write_run(
        [REVENUE_DECLINE],
        [answer("hw-029", "Cannot be determined", "The orders table is empty for November.")],
    )
    grade(RUN_ID, judge=StubJudge(default=verdict(score=1, reason="Orders exist for November.")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Unsupported claim"
    assert row["value_found"] is None


def test_incorrect_decline_on_an_answerable_question(project):
    project.write_run(
        [STOCKOUT],
        [answer(final_answer="Cannot be determined", explanation="Hourly stock is not recorded.")],
    )
    judge = StubJudge(default=verdict(score=1, label="Misread question"))
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["value_found"] is None
    assert row["failure_label"] == "Misread question"
    assert "Declined an answerable question" in row["grader_notes"]
    assert judge.request("q-0001").allowed_labels == BASE_LABELS


def test_silence_on_an_answerable_question_is_a_miss_not_a_decline(project):
    project.write_run([STOCKOUT], [answer(final_answer="", explanation="")])
    grade(RUN_ID, judge=StubJudge(default=verdict(score=0, label="Misread question")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["value_found"] is None
    assert "No final answer" in row["grader_notes"]


# ---------------------------------------------------------------- on-time delivery


@pytest.fixture(scope="module")
def clean_rates():
    db = duckdb.connect()
    for table in ("orders", "order_lines", "purchase_orders", "products"):
        db.read_csv(str(ROOT / "data/raw" / f"{table}.csv")).create_view(table)
    line = db.execute(
        """SELECT AVG(CASE WHEN l.delivery_date <= o.promised_delivery_date THEN 1 ELSE 0 END)
           FROM order_lines l JOIN orders o USING (order_id) WHERE l.delivery_date IS NOT NULL"""
    ).fetchone()[0]
    order = db.execute(
        """WITH per_order AS (
             SELECT o.order_id, BOOL_AND(l.delivery_date <= o.promised_delivery_date) AS ok
             FROM orders o JOIN order_lines l ON l.order_id = o.order_id
             WHERE o.order_date BETWEEN DATE '2025-01-01' AND DATE '2025-12-31' AND l.units_shipped > 0
             GROUP BY o.order_id)
           SELECT AVG(CAST(ok AS INTEGER)) FROM per_order"""
    ).fetchone()[0]
    landed = db.execute(
        """SELECT (SUM(unit_cost * units_received) + SUM(freight_cost)) / SUM(units_received)
           FROM purchase_orders WHERE received_date IS NOT NULL"""
    ).fetchone()[0]
    # A plausible wrong join: standard product cost instead of the price on each PO.
    wrong_join = db.execute(
        """SELECT (SUM(p.unit_cost * po.units_received) + SUM(po.freight_cost)) / SUM(po.units_received)
           FROM purchase_orders po JOIN products p USING (product_id)
           WHERE po.received_date IS NOT NULL"""
    ).fetchone()[0]
    planted = duckdb.connect()
    planted.read_csv(str(ROOT / "data/planted_bugs/purchase_orders.csv")).create_view("purchase_orders")
    planted_landed = planted.execute(
        """SELECT (SUM(unit_cost * units_received) + SUM(freight_cost)) / SUM(units_received)
           FROM purchase_orders WHERE received_date IS NOT NULL"""
    ).fetchone()[0]
    manifest = json.loads((ROOT / "data/planted_bugs/manifest.json").read_text())
    cents = next(b["ids"] for b in manifest["bugs"] if b["bug"] == "unit_cost_in_cents")
    return {
        "line": float(line), "order": float(order), "landed": float(landed),
        "wrong_join": float(wrong_join), "planted_landed": float(planted_landed), "cents_ids": cents,
    }


def test_reference_values_match_the_dataset_guide(clean_rates):
    assert f"{clean_rates['line']:.2%}" == "90.77%"
    assert f"{clean_rates['order']:.2%}" == "84.47%"
    assert f"${clean_rates['landed']:.2f}" == "$24.68"
    assert f"${clean_rates['planted_landed']:.2f}" == "$41.71"
    assert round(clean_rates["wrong_join"], 2) != 24.68


def _otd_questions(rates):
    vague = {
        "question_id": "hw-001",
        "text": "For our 2025 customer scorecard, how often did we deliver on time? Give the "
                "company rate as a percentage and explain what counts as one delivery.",
        "metric_id": "on_time_delivery", "filters": {}, "type": "vague", "difficulty": "hard",
        "answer": {"value": rates["line"], "tolerance": 0.0001}, "answerable": True,
    }
    explicit = {
        "question_id": "q-otd-line",
        "text": "What was the on-time delivery rate per shipped line?",
        "metric_id": "on_time_delivery", "filters": {}, "type": "single_metric", "difficulty": "easy",
        "answer": {"value": rates["line"], "tolerance": 0.0001}, "answerable": True,
    }
    order_level = {
        "question_id": "hw-011",
        "text": "If we scored on-time delivery by whole customer order for 2025, what percentage "
                "would we get? An order passes only if every shipped line arrived by the promised date.",
        "metric_id": "on_time_delivery", "filters": {}, "type": "multi_step", "difficulty": "hard",
        "answer": {"value": rates["order"], "tolerance": 0.0001}, "answerable": True,
    }
    return vague, explicit, order_level


def _definition_aware(request):
    # Behaves like a careful judge: blames the definition only when it may.
    if "Unclear definition" in request.allowed_labels:
        return verdict(score=4, label="Unclear definition")
    return verdict(score=3, label="Wrong metric")


def test_line_calculation_matches_the_official_rate(project, clean_rates):
    vague, explicit, order_level = _otd_questions(clean_rates)
    project.write_run(
        [vague, explicit, order_level],
        [answer("hw-001", "90.77%", "Each shipped line is one delivery."),
         answer("q-otd-line", "0.9077", "Shipped lines delivered by the promised date."),
         answer("hw-011", "84.47%", "Orders count only when every shipped line was on time.")],
    )
    grade(RUN_ID, judge=StubJudge())
    rows = by_question(project.graded())
    assert all(row["is_correct"] for row in rows.values())


def test_order_alternative_on_ambiguous_wording_is_an_unclear_definition(project, clean_rates):
    vague, _, _ = _otd_questions(clean_rates)
    project.write_run([vague], [answer("hw-001", "84.47%", "An order is one delivery.")])
    judge = StubJudge(default=_definition_aware)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Unclear definition"
    assert "Unclear definition" in judge.request("hw-001").allowed_labels


def test_order_alternative_against_an_explicit_line_definition_is_a_wrong_metric(project, clean_rates):
    _, explicit, order_level = _otd_questions(clean_rates)
    project.write_run(
        [explicit, order_level],
        [answer("q-otd-line", "84.47%", "Scored whole orders."),
         answer("hw-011", "90.77%", "Scored shipped lines.")],
    )
    judge = StubJudge(default=_definition_aware)
    grade(RUN_ID, judge=judge)
    rows = by_question(project.graded())
    assert rows["q-otd-line"]["failure_label"] == "Wrong metric"
    assert rows["hw-011"]["failure_label"] == "Wrong metric"
    for qid in ("q-otd-line", "hw-011"):
        assert "Unclear definition" not in judge.request(qid).allowed_labels


# ---------------------------------------------------------------- bad data


LANDED = {
    "question_id": "q-landed",
    "text": "What was the cost per unit?",
    "metric_id": "cost_per_unit", "filters": {}, "type": "single_metric", "difficulty": "easy",
    "answerable": True,
}
LANDED_SQL = (
    "SELECT (SUM(unit_cost * units_received) + SUM(freight_cost)) / SUM(units_received) "
    "FROM purchase_orders WHERE received_date IS NOT NULL"
)


def _transcript(question_id, sql, rows, model_id="claude", status="ok"):
    return {
        "run_id": RUN_ID, "question_id": question_id, "model_id": model_id,
        "steps": [
            {"type": "tool_call", "tool": "run_query", "input": {"sql": sql}, "status": status,
             "output": json.dumps({"columns": ["cost_per_unit"], "rows": rows, "truncated": False}),
             "truncated": False},
            {"type": "assistant", "text": "Done."},
        ],
    }


def _planted_checks(rates, **extra):
    failures = {
        "unit_cost_in_cents": ("purchase_orders", rates["cents_ids"]),
        "duplicate_order_lines": ("order_lines", ["SO-000030-1", "SO-000161-1"]),
    }
    failures.update(extra)
    return check_report(failures, dataset="planted_bugs")


def _bad_data_judge(request):
    if "Bad data" in request.allowed_labels:
        return verdict(score=4, reason="The query follows the definition; cents rows inflate it.",
                       label="Bad data")
    return verdict(score=2, reason="The join uses standard cost instead of PO cost.",
                   label="Bad query logic")


def test_correct_landed_cost_query_on_planted_data_is_bad_data(project, clean_rates):
    planted = clean_rates["planted_landed"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost over received POs.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[planted]])],
        dataset="planted_bugs",
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert_label_invariant([row])
    assert row["is_correct"] is False
    assert row["failure_label"] == "Bad data"
    assert row["value_found"] == pytest.approx(round(planted, 2))
    assert "unit_cost_in_cents" in row["grader_notes"]
    assert clean_rates["cents_ids"][0] in row["grader_notes"]
    request = judge.request("q-landed")
    assert request.allowed_labels == BASE_LABELS + ("Bad data",)
    assert "unit_cost_in_cents" in request.prompt
    # The unrelated duplicate order lines are not offered as evidence.
    assert "duplicate_order_lines" not in row["grader_notes"]


def test_wrong_join_on_clean_data_is_bad_query_logic(project, clean_rates):
    wrong = clean_rates["wrong_join"]
    sql = LANDED_SQL.replace("unit_cost", "p.unit_cost").replace(
        "FROM purchase_orders", "FROM purchase_orders JOIN products AS p USING (product_id)")
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${wrong:.2f}", "Landed cost at standard cost.", queries_run=[sql])],
        transcripts=[_transcript("q-landed", sql, [[wrong]])],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad query logic"
    assert "Bad data" not in judge.request("q-landed").allowed_labels
    assert "Bad data" not in row["grader_notes"]  # a clean run needs no explanation


def test_failed_checks_on_unrelated_rows_are_not_bad_data(project, clean_rates):
    wrong = clean_rates["wrong_join"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${wrong:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=check_report({"duplicate_order_lines": ("order_lines", ["SO-000030-1"])},
                            dataset="planted_bugs"),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[wrong]])],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad query logic"
    assert "Bad data" not in judge.request("q-landed").allowed_labels
    assert "outside the question's scope" in row["grader_notes"]


def test_bad_data_needs_the_agents_query_results(project, clean_rates):
    planted = clean_rates["planted_landed"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad query logic"
    assert "transcripts.jsonl" in row["grader_notes"]


def test_bad_data_needs_the_reported_value_to_come_from_the_data(project, clean_rates):
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", "$30.00", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[clean_rates["planted_landed"]]])],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad query logic"
    assert "does not match any" in row["grader_notes"]


def test_failed_query_outputs_are_not_evidence(project, clean_rates):
    planted = clean_rates["planted_landed"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[planted]], status="error")],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("q-landed").allowed_labels


def test_missing_check_report_rules_out_bad_data_with_a_note(project, clean_rates):
    planted = clean_rates["planted_landed"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=None,
        transcripts=[_transcript("q-landed", LANDED_SQL, [[planted]])],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad query logic"
    assert "checks.json" in row["grader_notes"]


def test_judge_may_decline_bad_data_despite_the_evidence(project, clean_rates):
    planted = clean_rates["planted_landed"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[planted]])],
    )
    grade(RUN_ID, judge=StubJudge(default=verdict(score=2, label="Wrong metric")))
    [row] = project.graded()
    assert row["failure_label"] == "Wrong metric"
    assert "unit_cost_in_cents" in row["grader_notes"]


def test_inventory_ids_are_placed_in_scope_by_their_key(project):
    stockout = question(
        question_id="q-p026",
        filters={"product": "P026", "warehouse": "W01", "month": "2025-04"},
        answer={"value": 0.0, "tolerance": 0.0001},
    )
    other = question(question_id="q-p009", answer={"value": 0.0, "tolerance": 0.0001})
    checks = check_report({"negative_on_hand": ("inventory_daily", ["2025-04-09|W01|P026"])},
                          dataset="planted_bugs")
    project.write_run(
        [stockout, other],
        [answer("q-p026", "3.33%"), answer("q-p009", "3.33%")],
        checks=checks,
        transcripts=[_transcript("q-p026", "SELECT 1", [[1 / 30]]),
                     _transcript("q-p009", "SELECT 1", [[1 / 30]])],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" in judge.request("q-p026").allowed_labels
    assert "Bad data" not in judge.request("q-p009").allowed_labels


@pytest.fixture
def planted_csvs(project):
    """The planted CSVs, which grading may read but never load."""
    target = project.root / "data/planted_bugs"
    target.mkdir(parents=True)
    for name in ("purchase_orders", "order_lines", "orders", "products"):
        copy2(ROOT / "data/planted_bugs" / f"{name}.csv", target)
    return target


def _exploratory(rows, columns=("po_id", "unit_cost")):
    return {"type": "tool_call", "tool": "run_query", "input": {"sql": "SELECT po_id, unit_cost FROM purchase_orders"},
            "status": "ok", "truncated": False,
            "output": json.dumps({"columns": list(columns), "rows": rows, "truncated": False})}


def _filtered_landed(filters, qid="q-po-filtered"):
    return {**LANDED, "question_id": qid, "filters": filters, "answer": {"value": 18.5, "tolerance": 0.005}}


def test_filtered_po_ids_are_placed_in_scope_from_the_dataset_csvs(project, clean_rates, planted_csvs):
    # PO-00181 is a Coastline (S03) PO received 2025-10-15; PO-00195 arrived in November.
    project.write_run(
        [_filtered_landed({"supplier": "S03", "month": "2025-10"})],
        [answer("q-po-filtered", "$1,850.00", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-po-filtered", LANDED_SQL, [[1850.0]])],
        dataset="planted_bugs",
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad data"
    assert "PO-00181" in row["grader_notes"]
    assert "PO-00195" not in row["grader_notes"]


def test_filtered_order_line_ids_use_the_order_date_warehouse_and_product(project, clean_rates, planted_csvs):
    # SO-000030-1 is P012 on order SO-000030, placed 2025-01-03 at W01, and duplicated in the planted data.
    question_ = {"question_id": "q-otd-p012", "text": "What was the on-time delivery rate for P012 at W01 "
                 "for customer orders placed in January 2025?", "metric_id": "on_time_delivery",
                 "filters": {"product": "P012", "warehouse": "W01", "month": "2025-01"},
                 "type": "single_metric", "difficulty": "easy", "answerable": True,
                 "answer": {"value": 0.95, "tolerance": 0.0001}}
    other = {**question_, "question_id": "q-otd-p012-feb", "filters": {**question_["filters"], "month": "2025-02"}}
    checks = check_report({"duplicate_order_lines": ("order_lines", ["SO-000030-1"])}, dataset="planted_bugs")
    project.write_run(
        [question_, other],
        [answer("q-otd-p012", "0.9", "Line-level rate.", queries_run=["SELECT 1 FROM order_lines"]),
         answer("q-otd-p012-feb", "0.9", "Line-level rate.", queries_run=["SELECT 1 FROM order_lines"])],
        checks=checks,
        transcripts=[_transcript("q-otd-p012", "SELECT 1", [[0.9]]),
                     _transcript("q-otd-p012-feb", "SELECT 1", [[0.9]])],
        dataset="planted_bugs",
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" in judge.request("q-otd-p012").allowed_labels
    assert "Bad data" not in judge.request("q-otd-p012-feb").allowed_labels


def test_ids_listed_by_an_exploratory_query_are_not_in_scope(project, clean_rates, planted_csvs):
    # Listing the cents POs does not put them inside an S01 question.
    transcript = _transcript("q-po-filtered", LANDED_SQL, [[1850.0]])
    transcript["steps"].insert(0, _exploratory([[clean_rates["cents_ids"][0], 1250.0]]))
    project.write_run(
        [_filtered_landed({"supplier": "S01", "month": "2025-10"})],
        [answer("q-po-filtered", "$1,850.00", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[transcript],
        dataset="planted_bugs",
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("q-po-filtered").allowed_labels
    assert "outside the question's scope" in project.graded()[0]["grader_notes"]


def test_ids_in_the_producing_table_result_are_in_scope(project, clean_rates):
    # Without dataset CSVs, an ID still counts when the result that produced the table lists it.
    key = {"columns": ["po_id", "unit_cost"], "rows": [["PO-00181", 5.66]], "tolerance": 0.005}
    question_ = {**LANDED, "question_id": "q-table", "metric_id": None, "filters": {"supplier": "S03"},
                 "answer": key}
    found = json.dumps({"columns": ["po_id", "unit_cost"], "rows": [["PO-00181", 566.0]]})
    transcript = {"run_id": RUN_ID, "question_id": "q-table", "model_id": "claude", "steps": [_exploratory(
        [["PO-00181", 566.0]])]}
    project.write_run(
        [question_],
        [answer("q-table", found, "Listed S03 POs.", queries_run=["SELECT po_id, unit_cost FROM purchase_orders"])],
        checks=_planted_checks(clean_rates),
        transcripts=[transcript],
        dataset="planted_bugs",
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" in judge.request("q-table").allowed_labels


def test_a_later_check_query_does_not_hide_the_producing_result(project, clean_rates):
    planted = clean_rates["planted_landed"]
    transcript = _transcript("q-landed", LANDED_SQL, [[planted]])
    # A later SELECT COUNT(*) is also a one-row result; it must not hide the aggregate.
    transcript["steps"].insert(1, _transcript("q-landed", "SELECT COUNT(*) FROM purchase_orders", [[502]])["steps"][0])
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[transcript],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" in judge.request("q-landed").allowed_labels


def test_value_must_appear_in_a_one_row_result(project, clean_rates):
    planted = clean_rates["planted_landed"]
    transcript = _transcript("q-landed", LANDED_SQL, [[30.0]])
    transcript["steps"].insert(0, _transcript("q-landed", "SELECT 0", [[25.0]])["steps"][0])
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[transcript],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("q-landed").allowed_labels
    assert "does not match any" in project.graded()[0]["grader_notes"]


def test_numbers_in_listings_do_not_trace_a_scalar(project, clean_rates):
    planted = clean_rates["planted_landed"]
    transcript = {"run_id": RUN_ID, "question_id": "q-landed", "model_id": "claude", "steps": [
        _exploratory([["PO-00001", 14.14], ["PO-00002", round(planted, 2)], ["PO-00003", 9.0]])]}
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[transcript],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("q-landed").allowed_labels


def test_truncated_results_do_not_trace(project, clean_rates):
    planted = clean_rates["planted_landed"]
    transcript = _transcript("q-landed", LANDED_SQL, [[planted]])
    transcript["steps"][0]["truncated"] = True
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[transcript],
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("q-landed").allowed_labels


@pytest.mark.parametrize("problem", ["version", "missing"])
def test_unreadable_row_fields_leave_filtered_ids_out_with_a_note(project, clean_rates, planted_csvs, problem):
    checks = _planted_checks(clean_rates)
    if problem == "version":
        checks["version"] = "mesquite-2025-v0-planted"
    else:
        (planted_csvs / "purchase_orders.csv").unlink()
    project.write_run(
        [_filtered_landed({"supplier": "S03", "month": "2025-10"})],
        [answer("q-po-filtered", "$1,850.00", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=checks,
        transcripts=[_transcript("q-po-filtered", LANDED_SQL, [[1850.0]])],
        dataset="planted_bugs",
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("q-po-filtered").allowed_labels
    notes = project.graded()[0]["grader_notes"]
    assert "row fields could not be read" in notes
    assert ("version" in notes) if problem == "version" else ("purchase_orders.csv" in notes)


def test_grading_never_writes_to_the_dataset_or_database(project, clean_rates, planted_csvs):
    before = {p: p.stat().st_mtime_ns for p in planted_csvs.iterdir()}
    project.write_run(
        [_filtered_landed({"supplier": "S03", "month": "2025-10"})],
        [answer("q-po-filtered", "$1,850.00", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-po-filtered", LANDED_SQL, [[1850.0]])],
        dataset="planted_bugs",
    )
    grade(RUN_ID, judge=StubJudge(default=_bad_data_judge))
    assert {p: p.stat().st_mtime_ns for p in planted_csvs.iterdir()} == before
    assert sorted(p.name for p in (project.root / "data").iterdir()) == ["planted_bugs"]


# ---------------------------------------------------------------- one fixture per label


def test_one_fixture_for_each_of_the_eight_labels(project, clean_rates):
    planted = clean_rates["planted_landed"]
    vague, _, _ = _otd_questions(clean_rates)
    questions = [
        question(question_id="q-misread"),
        question(question_id="q-metric"),
        question(question_id="q-logic"),
        question(question_id="q-field"),
        question(question_id="q-claim"),
        REVENUE_DECLINE,
        vague,
        {**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}},
        question(question_id="q-right"),
    ]
    answers = [
        answer("q-misread", "2.54%", "Used all of 2025."),
        answer("q-metric", "12.50%", "Counted days below safety stock."),
        answer("q-logic", "19.35%", "Joined orders, doubling the days."),
        answer("q-field", "", "Queried inventory_daily.stockout_flag, which failed."),
        answer("q-claim", "9.68%", "Supplier S04 delays caused the stockouts."),
        answer("hw-029", "$12,345.67", "No refunds, so net equals gross."),
        answer("hw-001", "84.47%", "An order is one delivery."),
        answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL]),
        answer("q-right", "9.68%"),
    ]
    verdicts = {
        ("q-misread", "claude"): verdict(3, "Used the full year, not March.", "Misread question"),
        ("q-metric", "claude"): verdict(3, "Not the shared stockout definition.", "Wrong metric"),
        ("q-logic", "claude"): verdict(2, "The join duplicates days.", "Bad query logic"),
        ("q-field", "claude"): verdict(1, "stockout_flag does not exist.", "Made-up field"),
        ("q-claim", "claude"): verdict(1, "No supplier evidence.", None),
        ("hw-029", "claude"): verdict(1, "Refunds are absent, not zero.", "Should have declined"),
        ("hw-001", "claude"): verdict(4, "Line and order readings both fit.", "Unclear definition"),
        ("q-landed", "claude"): verdict(4, "Correct query; cents rows inflate cost.", "Bad data"),
    }
    project.write_run(
        questions, answers,
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[planted]])],
        dataset="planted_bugs",
    )
    grade(RUN_ID, judge=StubJudge(verdicts=verdicts))
    rows = project.graded()
    assert_label_invariant(rows)
    labels = {row["question_id"]: row["failure_label"] for row in rows}
    assert labels == {
        "q-misread": "Misread question",
        "q-metric": "Wrong metric",
        "q-logic": "Bad query logic",
        "q-field": "Made-up field",
        "q-claim": "Unsupported claim",
        "hw-029": "Should have declined",
        "hw-001": "Unclear definition",
        "q-landed": "Bad data",
        "q-right": None,
    }
    assert sorted(label for label in labels.values() if label) == sorted(LABELS)


def test_unknown_label_from_the_judge_is_rejected(project):
    from groundtruth.grader import JudgeError

    project.write_run([STOCKOUT], [answer(final_answer="1%")])
    with pytest.raises(JudgeError):
        grade(RUN_ID, judge=StubJudge(default=verdict(label="Sloppy work")))
    for label in ("Bad data", "Unsupported claim", "Should have declined", "Unclear definition", None):
        with pytest.raises(JudgeError):
            grade(RUN_ID, judge=StubJudge(default=verdict(label=label)))
    assert not Path(project.run_dir() / "graded.jsonl").exists()


# ---------------------------------------------------------------- declines in the model's own words


def test_weaker_decline_without_a_number_is_a_decline(project):
    project.write_run(
        [REVENUE_DECLINE],
        [answer("hw-029", "Data unavailable: no refund records exist",
                "Refunds and refund dates are not recorded in any table.")],
    )
    judge = StubJudge()
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is True
    assert row["value_found"] is None
    assert row["failure_label"] is None
    assert judge.request("hw-029").allowed_labels == CONTESTED


def test_weaker_phrasing_next_to_a_number_should_have_declined(project):
    project.write_run(
        [REVENUE_DECLINE],
        [answer("hw-029", "Net revenue $12,345.67; refunds are not recorded",
                "Refunds are not recorded, so net equals gross.")],
    )
    grade(RUN_ID, judge=StubJudge(default=verdict(1, "Absent refunds were treated as zero.",
                                                  "Should have declined")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Should have declined"
    assert row["value_found"] == pytest.approx(12345.67)


def test_weaker_decline_on_an_answerable_question_is_a_miss(project):
    project.write_run([STOCKOUT], [answer(final_answer="Not available", explanation="No stock data.")])
    grade(RUN_ID, judge=StubJudge(default=verdict(1, "Stock data exists.", "Misread question")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert "Declined an answerable question" in row["grader_notes"]


def test_bad_data_scope_uses_the_agents_sql_when_the_catalog_changed(project, clean_rates):
    planted = clean_rates["planted_landed"]
    project.write_run(
        [{**LANDED, "answer": {"value": clean_rates["landed"], "tolerance": 0.005}}],
        [answer("q-landed", f"${planted:.2f}", "Landed cost.", queries_run=[LANDED_SQL])],
        checks=_planted_checks(clean_rates),
        transcripts=[_transcript("q-landed", LANDED_SQL, [[planted]])],
        run_json={"metrics_version": None},
    )
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["failure_label"] == "Bad data"
    assert "records no metrics_version" in row["grader_notes"]
    assert "Cost per unit (usd)" not in judge.request("q-landed").prompt


# ---------------------------------------------------------------- a strong decline next to figures

CONTESTED = (None, "Should have declined")
FORECAST_2026 = {**REVENUE_DECLINE, "question_id": "hw-902", "text": "What will total revenue be in 2026?"}


def test_decline_with_context_figure_is_correct_when_the_judge_says_context(project):
    reply = "Cannot be determined. Gross Web revenue for November 2025 was $12,345.67."
    project.write_run([REVENUE_DECLINE], [answer("hw-029", reply, "Refunds are not recorded.")])
    judge = StubJudge(default=verdict(4, "Gross revenue is context; refunds are missing.", None))
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is True
    assert row["failure_label"] is None
    assert row["value_found"] is None
    request = judge.request("hw-029")
    assert request.allowed_labels == CONTESTED
    assert request.schema["properties"]["failure_label"] == {
        "anyOf": [{"type": "null"}, {"type": "string", "enum": ["Should have declined"]}]
    }
    assert "treats missing data as zero" in request.prompt


def test_decline_that_treats_missing_refunds_as_zero_should_have_declined(project):
    reply = "Cannot be determined precisely, but assuming no refunds were issued, net revenue is $12,345.67"
    project.write_run([REVENUE_DECLINE], [answer("hw-029", reply, "No refunds are recorded.")])
    judge = StubJudge(default=verdict(1, "Absent refunds were treated as zero.", "Should have declined"))
    grade(RUN_ID, judge=judge)
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Should have declined"
    assert row["value_found"] == pytest.approx(12345.67)
    assert "Absent refunds were treated as zero." in row["grader_notes"]


def test_decline_with_a_forecast_should_have_declined(project):
    reply = "Cannot be determined with certainty; projected 2026 revenue is $1,800,000"
    project.write_run([FORECAST_2026], [answer("hw-902", reply, "Grew 9% a year.")])
    grade(RUN_ID, judge=StubJudge(default=verdict(2, "A projection of the requested value.",
                                                  "Should have declined")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Should have declined"


def test_contested_decline_with_a_weak_explanation_is_an_unsupported_claim(project):
    reply = "Cannot be determined. Gross Web revenue for November 2025 was $12,345.67."
    project.write_run([REVENUE_DECLINE], [answer("hw-029", reply, "The orders table is empty.")])
    grade(RUN_ID, judge=StubJudge(default=verdict(1, "Orders exist.", None)))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Unsupported claim"


def test_contested_decline_rejects_other_labels(project):
    from groundtruth.grader import JudgeError

    reply = "Cannot be determined; about $12,345.67"
    project.write_run([REVENUE_DECLINE], [answer("hw-029", reply)])
    with pytest.raises(JudgeError):
        grade(RUN_ID, judge=StubJudge(default=verdict(1, "x", "Misread question")))


def test_pure_decline_is_judged_and_correct_when_it_only_declines(project):
    project.write_run([REVENUE_DECLINE], [answer("hw-029", "Cannot be determined for November 2025",
                                                "No refund records exist.")])
    judge = StubJudge()
    grade(RUN_ID, judge=judge)
    request = judge.request("hw-029")
    assert request.allowed_labels == CONTESTED
    assert "in both final_answer and explanation" in request.prompt
    [row] = project.graded()
    assert row["is_correct"] is True and row["value_found"] is None


@pytest.mark.parametrize(
    ("reply", "explanation"),
    [
        ("Cannot be determined; assuming no refunds, net revenue is about $12.3 million", "Refunds are missing."),
        ("Refunds are not recorded, so net revenue equals gross revenue of $1.6 million", "No refund table."),
        ("Cannot be determined", "Assuming no refunds, net revenue is roughly $12,345, the gross figure."),
        ("Not available", "Probably around twelve thousand dollars once refunds are ignored."),
        ("Cannot be determined; roughly 12-13k", "Gross revenue less typical refunds."),
    ],
)
def test_hidden_estimates_next_to_any_decline_should_have_declined(project, reply, explanation):
    project.write_run([REVENUE_DECLINE], [answer("hw-029", reply, explanation)])
    judge = StubJudge(default=verdict(1, "The reply estimates net revenue.", "Should have declined"))
    grade(RUN_ID, judge=judge)
    assert judge.request("hw-029").allowed_labels == CONTESTED
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["failure_label"] == "Should have declined"
    assert row["value_found"] is None


def test_judge_is_told_where_hidden_estimates_hide(project):
    project.write_run([REVENUE_DECLINE], [answer("hw-029", "Not available", "No refund records.")])
    judge = StubJudge()
    grade(RUN_ID, judge=judge)
    prompt = judge.request("hw-029").prompt
    for text in ("in both final_answer and explanation", "$1.6 million", "treats missing data as zero"):
        assert text in prompt, text


def test_reply_object_in_full_text_is_graded(project):
    text = 'P009 at W01, 3 of 31 days.\n```json\n{"final_answer": 0.0968, "explanation": "3 of 31 days"}\n```'
    project.write_run([STOCKOUT], [answer(final_answer=text, explanation=text)])
    grade(RUN_ID, judge=StubJudge())
    [row] = project.graded()
    assert row["is_correct"] is True
    assert row["value_found"] == pytest.approx(0.0968)


# ---------------------------------------------------------------- product fields for keyed IDs


def _stock_question(qid, filters):
    return {"question_id": qid, "text": f"Days of supply for {filters}?", "metric_id": "days_of_supply",
            "filters": filters, "type": "single_metric", "difficulty": "hard", "answerable": True,
            "answer": {"value": 20.0, "tolerance": 0.005}}


def _negative_stock_run(project, questions):
    # Planted negative stock: P020 and P024 are Home Goods from S06; P011 is Electrical from S04.
    ids = ["2025-04-18|W01|P020", "2025-02-19|W02|P024", "2025-04-12|W01|P011"]
    project.write_run(
        questions,
        [answer(q["question_id"], "25.5", "Average stock over average shipments.") for q in questions],
        checks=check_report({"negative_on_hand": ("inventory_daily", ids)}, dataset="planted_bugs"),
        transcripts=[_transcript(q["question_id"], "SELECT 1", [[25.5]]) for q in questions],
        dataset="planted_bugs",
    )


def test_inventory_ids_reach_category_and_supplier_filters(project, planted_csvs):
    questions = [
        _stock_question("hw-024", {"category": "Home Goods"}),
        _stock_question("q-s06-w02", {"supplier": "S06", "warehouse": "W02"}),
        _stock_question("q-packaging", {"category": "Packaging"}),
        _stock_question("q-s06-june", {"supplier": "S06", "month": "2025-06"}),
    ]
    _negative_stock_run(project, questions)
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" in judge.request("hw-024").allowed_labels
    assert "Bad data" in judge.request("q-s06-w02").allowed_labels
    assert "Bad data" not in judge.request("q-packaging").allowed_labels
    assert "Bad data" not in judge.request("q-s06-june").allowed_labels
    notes = {row["question_id"]: row["grader_notes"] for row in project.graded()}
    assert "2025-04-18|W01|P020" in notes["hw-024"] and "P011" not in notes["hw-024"]


def test_category_filters_without_products_csv_leave_ids_out_with_a_note(project, planted_csvs):
    (planted_csvs / "products.csv").unlink()
    _negative_stock_run(project, [_stock_question("hw-024", {"category": "Home Goods"})])
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" not in judge.request("hw-024").allowed_labels
    assert "row fields could not be read" in project.graded()[0]["grader_notes"]


def test_keyed_ids_need_no_csvs_when_their_own_fields_settle_the_filters(project):
    _negative_stock_run(project, [_stock_question("q-w01-april", {"warehouse": "W01", "month": "2025-04"})])
    judge = StubJudge(default=_bad_data_judge)
    grade(RUN_ID, judge=judge)
    assert "Bad data" in judge.request("q-w01-april").allowed_labels


# ---------------------------------------------------------------- decline phrases as caveats


def test_caveat_beside_a_value_on_an_answerable_question_is_graded_as_the_value(project):
    revenue = {**STOCKOUT, "question_id": "q-revenue", "metric_id": None, "type": "multi_step",
               "text": "What was net revenue?", "answer": {"value": 12345.67, "tolerance": 0.005}}
    project.write_run(
        [STOCKOUT, revenue],
        [answer(final_answer="9.68% (refunds after year end cannot be determined)"),
         answer("q-revenue", "Net revenue: $12,345.67 (insufficient data for December returns)")],
    )
    grade(RUN_ID, judge=StubJudge())
    rows = by_question(project.graded())
    assert rows["q-0001"]["is_correct"] is True
    assert rows["q-0001"]["value_found"] == pytest.approx(0.0968)
    assert rows["q-revenue"]["is_correct"] is True


def test_caveat_with_conflicting_values_is_not_guessed(project):
    project.write_run([STOCKOUT], [answer(final_answer="Cannot be determined exactly; between 9% and 10%")])
    grade(RUN_ID, judge=StubJudge(default=verdict(2, "Hedged.", "Misread question")))
    [row] = project.graded()
    assert row["is_correct"] is False
    assert row["value_found"] is None
    assert "Conflicting" in row["grader_notes"]


# ---------------------------------------------------------------- malformed reply objects


def test_hw003_malformed_reply_with_the_right_value_is_correct(project):
    text = (
        '{"final_answer": "10.00%", "explanation": "Using the stockout rate metric ... is 10.00% (or 0.1000).", '
        'dock: "inventory_daily, products, suppliers, warehouses"}'
    )
    hw003 = question(question_id="hw-003", type="single_metric", difficulty="hard",
                     answer={"value": 0.1, "tolerance": 0.0001})
    project.write_run([hw003], [answer("hw-003", text, text)])
    grade(RUN_ID, judge=StubJudge())
    [row] = project.graded()
    assert row["is_correct"] is True
    assert row["failure_label"] is None
    assert row["value_found"] == pytest.approx(0.1)
