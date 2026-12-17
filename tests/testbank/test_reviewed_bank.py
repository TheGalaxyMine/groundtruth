"""Gate 2 verification with the author's cases and independent SQL bindings."""

import json
import re
from collections import Counter
from pathlib import Path
from shutil import copy2

import duckdb
import pytest
import yaml

from groundtruth import metrics
from groundtruth.testbank import build_testbank


def metric_result(db, question):
    sql = metrics.get_metric(question["metric_id"])["sql"]
    params = []

    def predicates(marker):
        clauses = []
        for key, value in question["filters"].items():
            if key == "month":
                clauses.append(f"AND strftime({marker[1]}, '%Y-%m') = ?")
            else:
                column = "category" if key == "category" else key + "_id"
                clauses.append(f"AND {column} = ?")
            params.append(value)
        return " ".join(clauses)

    bound = re.sub(r"/\* filters:(\w+) \*/", predicates, sql)
    return db.execute(bound, params).fetchone()[0]


def test_reviewed_bank_reproduces_every_answer_in_sql(project):
    source = Path(__file__).resolve().parents[2] / "questions/handwritten.yaml"
    copy2(source, "questions")
    authored = {
        case["question_id"]: case for case in yaml.safe_load(source.read_text(encoding="utf-8"))
    }
    assert set(authored) == {f"hw-{n:03}" for n in range(1, 31)}
    path = build_testbank()
    original = path.read_bytes()
    assert build_testbank().read_bytes() == original
    questions = [json.loads(line) for line in original.splitlines()]
    assert len(questions) == len({q["question_id"] for q in questions}) == 230
    assert len({q["text"].casefold() for q in questions}) == 230
    assert all("sql" not in q and "tolerance" not in q for q in questions)
    assert Counter(q["type"] for q in questions) == {
        "single_metric": 206, "vague": 4, "multi_step": 14, "unanswerable": 6,
    }
    assert {q["question_id"] for q in questions if not q["answerable"]} == {
        f"hw-{n:03}" for n in range(25, 31)
    }
    with duckdb.connect("data/groundtruth.duckdb", read_only=True) as db:
        for question in questions:
            case = authored.get(question["question_id"])
            key = question["answer"]
            if case:
                for field in case.keys() - {"sql", "tolerance"}:
                    assert question[field] == case[field]
            if not question["answerable"]:
                assert question["type"] == "unanswerable" and key is None
                continue
            if case:
                assert key["tolerance"] == case["tolerance"]
            if not case or "sql" not in case:
                expected = metric_result(db, question)
                assert key["value"] == pytest.approx(expected, abs=1e-12)
                continue
            result = db.execute(case["sql"])
            rows = result.fetchall()
            if len(rows) == len(rows[0]) == 1:
                assert key["value"] == pytest.approx(float(rows[0][0]), abs=1e-12)
            else:
                assert key["columns"] == [column[0] for column in result.description]
                assert key["rows"] == json.loads(json.dumps(rows, default=float))
