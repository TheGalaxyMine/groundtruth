"""The eight scorecard measures, the contracted scoreboard and judge agreement."""

import json

import pytest
from reporting_helpers import BANK, bank_of, graded, outcomes

from groundtruth.reporting import ReportingError, export

# BANK holds one single-metric scalar pair, a multi-step table, a vague and an unanswerable question.
MIXED = {
    "q-0001": dict(correct=True, cost=0.02, seconds=1.0),
    "q-0002": dict(correct=False, label="Wrong metric", cost=0.03, seconds=4.0),
    "hw-010": dict(correct=False, label="Unsupported claim", cost=0.05, seconds=9.0),
    "hw-020": dict(correct=True, cost=0.04, seconds=3.0),
    "hw-025": dict(correct=True, cost=0.01, seconds=2.0, value_found=None, final_answer="Cannot be determined"),
}


def mixed_rows(run_id, model_id="gemini"):
    return [graded(run_id, qid, model_id, **row) for qid, row in MIXED.items()]


def test_accuracy_by_type_declines_unsupported_claims_cost_and_time(project):
    project.write_run("2026-12-17", mixed_rows("2026-12-17"))
    export("2026-12-17")
    card = project.scorecard("2026-12-17")
    assert (card["answers"], card["correct"]) == (5, 3)
    assert card["accuracy"] == pytest.approx(3 / 5)
    assert card["accuracy_single_metric"] == pytest.approx(1 / 2)
    assert card["accuracy_multi_step"] == 0
    assert card["accuracy_vague"] == 1
    assert card["accuracy_unanswerable"] == 1
    assert card["correct_decline_rate"] == 1
    assert card["unsupported_claim_rate"] == pytest.approx(1 / 5)
    # Total cost over every answer, divided by the correct answers only.
    assert card["total_cost_usd"] == pytest.approx(0.15)
    assert card["cost_per_correct_usd"] == pytest.approx(0.15 / 3)
    assert card["median_seconds"] == 3.0
    # Wrong metric and Unsupported claim tie at one miss each; the taxonomy order breaks the tie.
    assert card["most_common_failure_label"] == "Wrong metric"
    assert card["consistency"] is None
    assert card["previous_run_id"] is None
    assert card["accuracy_change"] is None

    _, board = project.scoreboard()
    assert len(board) == 1
    row = board[0]
    assert (row["run_id"], row["model_id"]) == ("2026-12-17", "gemini")
    assert float(row["accuracy"]) == pytest.approx(0.6)
    assert float(row["cost_per_correct_usd"]) == pytest.approx(0.05)
    assert float(row["median_seconds"]) == 3.0
    assert row["most_common_failure_label"] == "Wrong metric"


def test_most_common_failure_label_counts_before_taxonomy_order(project):
    wrong = {"q-0001": "Bad data", "q-0002": "Bad data", "hw-010": "Misread question"}
    project.write_run("2026-12-17", outcomes("2026-12-17", BANK, wrong=wrong))
    export("2026-12-17")
    assert project.scorecard("2026-12-17")["most_common_failure_label"] == "Bad data"


def test_scoreboard_lists_each_clean_baseline_model(project):
    project.write_run("2026-12-17", mixed_rows("2026-12-17") + mixed_rows("2026-12-17", "claude"),
                      models=("gemini", "claude"))
    project.write_run(
        "2026-12-18",
        outcomes("2026-12-18", BANK, wrong={"q-0001": "Wrong metric"}),
        experiment={"kind": "regression", "metric_id": "stockout_rate"},
    )
    project.write_run("2026-12-19", outcomes("2026-12-19", BANK), dataset="planted_bugs")
    project.write_run("2026-12-20", outcomes("2026-12-20", BANK, cost=0.01, seconds=2.5))
    for run_id in ("2026-12-17", "2026-12-18", "2026-12-19", "2026-12-20"):
        export(run_id)
    columns, board = project.scoreboard()
    assert columns == ["run_id", "model_id", "accuracy", "cost_per_correct_usd", "median_seconds",
                       "most_common_failure_label"]
    # Experiments stay out of the model showdown; dim_run keeps them distinct.
    assert [(r["run_id"], r["model_id"]) for r in board] == [
        ("2026-12-17", "claude"), ("2026-12-17", "gemini"), ("2026-12-20", "gemini")
    ]
    latest = board[-1]
    assert float(latest["accuracy"]) == 1
    assert float(latest["cost_per_correct_usd"]) == pytest.approx(0.01)
    assert float(latest["median_seconds"]) == 2.5
    assert latest["most_common_failure_label"] == ""

    _, runs = project.csv("dim_run.csv")
    kinds = {r["run_id"]: (r["kind"], r["broken_metric"], r["baseline_number"]) for r in runs}
    assert kinds == {
        "2026-12-17": ("baseline", "", "1"),
        "2026-12-18": ("regression_experiment", "stockout_rate", ""),
        "2026-12-19": ("planted_experiment", "", ""),
        "2026-12-20": ("baseline", "", "2"),
    }
    # The change compares with the previous clean baseline, never an experiment.
    card = project.scorecard("2026-12-20")
    assert card["previous_run_id"] == "2026-12-17"
    assert card["accuracy_change"] == pytest.approx(1 - 3 / 5)


def test_zero_correct_answers_leave_cost_per_correct_empty(project):
    rows = outcomes("2026-12-17", BANK, wrong={q["question_id"]: "Misread question" for q in BANK})
    project.write_run("2026-12-17", rows)
    export("2026-12-17")
    card = project.scorecard("2026-12-17")
    assert card["accuracy"] == 0
    assert card["cost_per_correct_usd"] is None
    assert card["total_cost_usd"] == pytest.approx(0.05)
    _, board = project.scoreboard()
    assert float(board[0]["accuracy"]) == 0
    assert board[0]["cost_per_correct_usd"] == ""
    assert board[0]["most_common_failure_label"] == "Misread question"


def test_types_without_questions_are_empty(project):
    bank = bank_of(4)
    project.write_run("2026-12-17", outcomes("2026-12-17", bank), bank=bank)
    export("2026-12-17")
    card = project.scorecard("2026-12-17")
    assert card["accuracy_single_metric"] == 1
    assert card["accuracy_multi_step"] is None
    assert card["accuracy_unanswerable"] is None
    assert card["correct_decline_rate"] is None


def test_consistency_over_three_same_day_repeats(project):
    bank = bank_of(4)

    def repeat(run_id, values):
        rows = []
        for q, value in zip(bank, values, strict=True):
            correct = abs(value - 0.5) <= 0.0001  # the grader accepts a value within tolerance
            rows.append(graded(run_id, q["question_id"], correct=correct, value_found=value,
                               label=None if correct else "Bad query logic"))
        project.write_run(run_id, rows, bank=bank)
        export(run_id)

    # q-0001 and q-0002 agree each time, q-0003 drifts in the last repeat, q-0004 differs
    # only inside the key's tolerance.
    repeat("2026-12-17", [0.5, 0.4, 0.5, 0.5])
    repeat("2026-12-17-02", [0.5, 0.4, 0.5, 0.50005])
    assert project.scorecard("2026-12-17-02")["consistency"] is None  # only two repeats so far
    repeat("2026-12-17-03", [0.5, 0.4, 0.3, 0.5])
    card = project.scorecard("2026-12-17-03")
    assert card["consistency"] == pytest.approx(3 / 4)
    assert json.loads(card["consistency_runs"]) == ["2026-12-17", "2026-12-17-02", "2026-12-17-03"]
    # A run on another day, or with another bank, starts a new trial.
    repeat("2026-12-18", [0.5, 0.4, 0.5, 0.5])
    assert project.scorecard("2026-12-18")["consistency"] is None


def test_judge_agreement_from_hand_labels(project):
    rows = mixed_rows("2026-12-17")
    labels = [
        # Agrees on both.
        {"question_id": "q-0001", "model_id": "gemini", "is_correct": True, "failure_label": None, "notes": ""},
        # Same correctness, different cause.
        {"question_id": "q-0002", "model_id": "gemini", "is_correct": False, "failure_label": "Misread question",
         "notes": "Answered for Dallas only."},
        # Disagrees on correctness.
        {"question_id": "hw-010", "model_id": "gemini", "is_correct": True, "failure_label": None,
         "notes": "The table is right."},
        {"question_id": "hw-025", "model_id": "gemini", "is_correct": True, "failure_label": None, "notes": ""},
    ]
    project.write_run("2026-12-17", rows, hand_labels=labels)
    export("2026-12-17")
    card = project.scorecard("2026-12-17")
    assert card["hand_labeled"] == 4
    assert card["judge_agreement_correctness"] == pytest.approx(3 / 4)
    assert card["judge_agreement_label"] == pytest.approx(2 / 4)

    _, runs = project.csv("dim_run.csv")
    assert runs[0]["hand_labeled"] == "4"
    assert float(runs[0]["judge_agreement_correctness"]) == pytest.approx(0.75)
    assert float(runs[0]["judge_agreement_label"]) == pytest.approx(0.5)

    _, answers = project.csv("fact_answers.csv")
    by_question = {r["question_id"]: r for r in answers}
    assert by_question["q-0002"]["hand_is_correct"] == "false"
    assert by_question["q-0002"]["hand_failure_label"] == "Misread question"
    assert by_question["hw-010"]["hand_is_correct"] == "true"
    assert by_question["hw-020"]["hand_is_correct"] == ""


def test_judge_agreement_falls_back_to_agreement_json(project):
    agreement = {
        "run_id": "2026-12-17",
        "labeled": 30,
        "correctness": {"agree": 30, "total": 30, "rate": 1.0},
        "label": {"agree": 29, "total": 30, "rate": 29 / 30},
        "disagreements": [],
    }
    project.write_run("2026-12-17", agreement=agreement)
    export("2026-12-17")
    card = project.scorecard("2026-12-17")
    assert card["hand_labeled"] == 30
    assert card["judge_agreement_correctness"] == 1
    assert card["judge_agreement_label"] == pytest.approx(29 / 30)
    _, runs = project.csv("dim_run.csv")
    assert runs[0]["hand_labeled"] == "30"


def test_no_hand_labels_means_no_agreement(project):
    project.write_run("2026-12-17")
    export("2026-12-17")
    card = project.scorecard("2026-12-17")
    assert card["hand_labeled"] is None
    assert card["judge_agreement_correctness"] is None
    assert card["judge_agreement_label"] is None


def test_malformed_hand_labels_are_refused(project):
    labels = [{"question_id": "q-0001", "model_id": "gemini", "is_correct": False, "failure_label": None,
               "notes": ""}]
    project.write_run("2026-12-17", hand_labels=labels)
    with pytest.raises(ReportingError, match="hand_labels.jsonl"):
        export("2026-12-17")
