"""compare_hand_labels(run_id): owner labels versus the grader on the Gate 3 sample."""

import json

import pytest

from groundtruth.grader import GradingError, compare_hand_labels, grade

from grader_helpers import REVENUE_DECLINE, RUN_ID, StubJudge, answer, verdict, write_jsonl

HW = [f"hw-{n:03d}" for n in range(1, 31)]


def gate3_run(project, model_id="claude"):
    questions, answers, verdicts = [], [], {}
    for qid in HW:
        if qid >= "hw-025":
            questions.append({**REVENUE_DECLINE, "question_id": qid})
            reply = "Cannot be determined" if qid != "hw-029" else "$12,345.67"
            answers.append(answer(qid, reply, "The tables do not record this.", model_id=model_id))
            if qid == "hw-029":
                verdicts[(qid, model_id)] = verdict(1, "Refunds are absent, not zero.", "Should have declined")
        else:
            questions.append({
                "question_id": qid, "text": f"Question {qid}?", "metric_id": "stockout_rate",
                "filters": {}, "type": "single_metric", "difficulty": "hard",
                "answer": {"value": 0.5, "tolerance": 0.0001}, "answerable": True,
            })
            wrong = qid in ("hw-003", "hw-007")
            answers.append(answer(qid, "52%" if wrong else "50%", "Computed from SQL.", model_id=model_id))
            if wrong:
                verdicts[(qid, model_id)] = verdict(2, "The filter dropped Houston.", "Bad query logic")
    project.write_run(questions, answers, models=(model_id,))
    grade(RUN_ID, judge=StubJudge(verdicts=verdicts))
    return {row["question_id"]: row for row in project.graded()}


def owner_labels(graded, overrides=None, model_id="claude"):
    labels = []
    for qid in HW:
        row = graded[qid]
        record = {"question_id": qid, "model_id": model_id, "is_correct": row["is_correct"],
                  "failure_label": row["failure_label"], "notes": ""}
        record.update((overrides or {}).get(qid, {}))
        labels.append(record)
    return labels


def test_agreement_on_thirty_owner_labels(project):
    graded = gate3_run(project)
    labels = owner_labels(graded, {
        # Correctness disagreement: the owner accepts the near miss.
        "hw-003": {"is_correct": True, "failure_label": None, "notes": "52% is within my reading."},
        # Same correctness, different cause.
        "hw-007": {"failure_label": "Misread question", "notes": "Answered for Dallas only."},
    })
    write_jsonl(project.run_dir() / "hand_labels.jsonl", labels)
    path = compare_hand_labels(RUN_ID)
    assert path == project.run_dir() / "agreement.json"
    report = json.loads(path.read_text())
    assert report["run_id"] == RUN_ID
    assert report["labeled"] == 30
    assert report["correctness"] == {"agree": 29, "total": 30, "rate": pytest.approx(29 / 30)}
    assert report["label"] == {"agree": 28, "total": 30, "rate": pytest.approx(28 / 30)}
    assert report["gate3_sample"]["complete_for"] == ["claude"]
    assert report["gate3_sample"]["missing"] == {"claude": []}

    disagreements = {d["question_id"]: d for d in report["disagreements"]}
    assert set(disagreements) == {"hw-003", "hw-007"}
    first = disagreements["hw-003"]
    assert first["model_id"] == "claude"
    assert first["disagree_on"] == ["is_correct", "failure_label"]
    assert first["owner"] == {"is_correct": True, "failure_label": None, "notes": "52% is within my reading."}
    grader = first["grader"]
    assert grader["is_correct"] is False
    assert grader["failure_label"] == "Bad query logic"
    assert grader["judge_id"] == "gpt"
    assert grader["judge_score"] == 2
    assert grader["value_found"] == pytest.approx(0.52)
    assert "The filter dropped Houston." in grader["grader_notes"]
    evidence = first["evidence"]
    assert evidence["question"] == "Question hw-003?"
    assert evidence["answer_key"] == {"value": 0.5, "tolerance": 0.0001}
    assert evidence["final_answer"] == "52%"
    assert evidence["explanation"] == "Computed from SQL."
    assert evidence["queries_run"]
    assert disagreements["hw-007"]["disagree_on"] == ["failure_label"]


def test_full_agreement_has_no_disagreements(project):
    graded = gate3_run(project)
    write_jsonl(project.run_dir() / "hand_labels.jsonl", owner_labels(graded))
    report = json.loads(compare_hand_labels(RUN_ID).read_text())
    assert report["correctness"]["agree"] == report["label"]["agree"] == 30
    assert report["disagreements"] == []


def test_partial_sample_reports_missing_gate3_questions(project):
    graded = gate3_run(project)
    write_jsonl(project.run_dir() / "hand_labels.jsonl", owner_labels(graded)[:5])
    report = json.loads(compare_hand_labels(RUN_ID).read_text())
    assert report["labeled"] == 5
    assert report["gate3_sample"]["complete_for"] == []
    assert report["gate3_sample"]["missing"]["claude"] == HW[5:]


def test_requires_a_graded_run(project):
    project.write_run([{**REVENUE_DECLINE}], [answer("hw-029", "Cannot be determined")])
    write_jsonl(project.run_dir() / "hand_labels.jsonl", [
        {"question_id": "hw-029", "model_id": "claude", "is_correct": True, "failure_label": None, "notes": ""},
    ])
    with pytest.raises(GradingError, match="graded"):
        compare_hand_labels(RUN_ID)
    assert not (project.run_dir() / "agreement.json").exists()


def test_requires_hand_labels(project):
    gate3_run(project)
    with pytest.raises(GradingError, match="hand_labels"):
        compare_hand_labels(RUN_ID)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"is_correct": True, "failure_label": "Bad query logic"}, "null exactly when"),
        ({"is_correct": False, "failure_label": None}, "null exactly when"),
        ({"is_correct": False, "failure_label": "Typo"}, "label"),
        ({"is_correct": "yes"}, "is_correct"),
        ({"notes": None}, "notes"),
        ({"model_id": "gpt"}, "graded"),
        ({"question_id": "hw-999"}, "graded"),
    ],
)
def test_invalid_hand_labels_are_rejected(project, change, match):
    graded = gate3_run(project)
    labels = owner_labels(graded)
    labels[0].update(change)
    write_jsonl(project.run_dir() / "hand_labels.jsonl", labels)
    with pytest.raises(GradingError, match=match):
        compare_hand_labels(RUN_ID)


def test_duplicate_and_empty_hand_labels_are_rejected(project):
    graded = gate3_run(project)
    labels = owner_labels(graded)
    write_jsonl(project.run_dir() / "hand_labels.jsonl", labels + labels[:1])
    with pytest.raises(GradingError, match="duplicate"):
        compare_hand_labels(RUN_ID)
    write_jsonl(project.run_dir() / "hand_labels.jsonl", [])
    with pytest.raises(GradingError, match="no hand labels"):
        compare_hand_labels(RUN_ID)
    (project.run_dir() / "hand_labels.jsonl").write_text("{not json}\n")
    with pytest.raises(GradingError, match="hand_labels.jsonl line 1"):
        compare_hand_labels(RUN_ID)
