"""Offline builders for reporting tests: run directories, graded rows, a fake destination."""

import copy
import csv
import hashlib
import json
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]

# Pinned so a change to the repo's models or judge order cannot change these tests.
MODELS_CONFIG = {
    "models": [
        {"id": "claude", "provider": "anthropic", "model": "claude-sonnet-5-5",
         "api_key_env": "ANTHROPIC_API_KEY", "input_usd_per_million": 2.0, "output_usd_per_million": 10.0},
        {"id": "gpt", "provider": "openai", "model": "gpt-5.4-mini-2026-03-17",
         "api_key_env": "OPENAI_API_KEY", "input_usd_per_million": 0.75, "output_usd_per_million": 4.5},
        {"id": "gemini", "provider": "google", "model": "gemini-3.5-flash-lite",
         "api_key_env": "GEMINI_API_KEY", "input_usd_per_million": 0.3, "output_usd_per_million": 2.5},
        {"id": "gemini-flash", "provider": "google", "model": "gemini-3.8-flash",
         "api_key_env": "GEMINI_API_KEY", "input_usd_per_million": 0.75, "output_usd_per_million": 3.75},
    ],
    "judge_models": ["gemini-flash", "claude", "gpt"],
}

LABELS = (
    "Misread question",
    "Wrong metric",
    "Bad query logic",
    "Made-up field",
    "Unsupported claim",
    "Should have declined",
    "Unclear definition",
    "Bad data",
)
FIX_OWNERS = {
    "Misread question": "Agent instructions",
    "Wrong metric": "Agent instructions",
    "Bad query logic": "Agent instructions or schema hints",
    "Made-up field": "Schema descriptions",
    "Unsupported claim": "Agent instructions",
    "Should have declined": "Agent instructions",
    "Unclear definition": "Metric definitions",
    "Bad data": "Data pipeline",
}

PRODUCTS = ("P001", "P002")
MONTHS = ("2025-01", "2025-02")


def question(question_id, *, metric_id="stockout_rate", filters=None, type="single_metric",
             difficulty="easy", value=0.1, tolerance=0.0001, answer="scalar", text=None):
    if answer == "scalar":
        key = {"value": value, "tolerance": tolerance}
    else:
        key = answer
    return {
        "question_id": question_id,
        "text": text or f"Question {question_id}?",
        "metric_id": metric_id,
        "filters": {} if filters is None else filters,
        "type": type,
        "difficulty": difficulty,
        "answer": key,
        "answerable": type != "unanswerable",
    }


TABLE_KEY = {
    "columns": ["supplier_id", "open_pos"],
    "rows": [["S01", 3], ["S04", 5]],
    "tolerance": 0,
}

# One question of every type, two metrics and a table key.
BANK = [
    question("q-0001", metric_id="stockout_rate", filters={"product": "P001", "month": "2025-01"},
             value=0.0967741935483871, text="What was the stockout rate for P001 in January 2025?"),
    question("q-0002", metric_id="order_fill_rate", filters={"product": "P002", "month": "2025-02"},
             value=0.95, difficulty="medium"),
    question("hw-010", metric_id=None, type="multi_step", difficulty="hard", answer=TABLE_KEY),
    question("hw-020", metric_id="on_time_delivery", type="vague", difficulty="hard", value=0.9077),
    question("hw-025", metric_id=None, type="unanswerable", difficulty="hard", answer=None),
]


def bank_of(count, metric_id="order_fill_rate"):
    """A bank of `count` single-metric questions on one metric."""
    return [
        question(f"q-{n:04d}", metric_id=metric_id, filters={"product": "P001"}, value=0.5)
        for n in range(1, count + 1)
    ]


def check_report(failures=None, dataset="raw", checked_at="2026-12-17T01:00:00+00:00"):
    """A complete check report. `failures` maps a check name to (table, ids)."""
    failures = failures or {}
    names = {
        "duplicate_order_lines": "order_lines",
        "missing_product_id": "order_lines",
        "negative_on_hand": "inventory_daily",
        "received_before_ordered": "purchase_orders",
    }
    names.update({name: table for name, (table, _) in failures.items()})
    checks = []
    for name, table in names.items():
        ids = sorted(failures[name][1]) if name in failures else []
        checks.append({"check": name, "table": table, "ids": ids, "count": len(ids),
                       "message": f"{name} check."})
    return {
        "dataset": dataset,
        "version": "mesquite-2025-v1" if dataset == "raw" else "mesquite-2025-v1-planted",
        "checked_at": checked_at,
        "passed": not any(check["count"] for check in checks),
        "checks": checks,
    }


def graded(run_id, question_id, model_id="gemini", *, correct=True, label=None, cost=0.01,
           seconds=2.0, value_found=0.0968, judge_id="gemini-flash", judge_score=None,
           final_answer=None, explanation=None, queries=None):
    if correct and label is not None:
        raise ValueError("a correct row has no failure label")
    if not correct and label is None:
        label = "Wrong metric"
    return {
        "run_id": run_id,
        "question_id": question_id,
        "model_id": model_id,
        "final_answer": "9.68%" if final_answer is None else final_answer,
        "explanation": "P001 ended 3 of 31 days with zero stock." if explanation is None else explanation,
        "queries_run": ["SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily"]
        if queries is None else queries,
        "tool_calls": 3,
        "tokens_in": 2100,
        "tokens_out": 180,
        "seconds": seconds,
        "cost_usd": cost,
        "is_correct": correct,
        "value_found": value_found,
        "judge_id": judge_id,
        "judge_score": (4 if correct else 2) if judge_score is None else judge_score,
        "failure_label": None if correct else label,
        "grader_notes": "Matches the key." if correct else f"{label}: the agent's figure differs.",
    }


def outcomes(run_id, bank, model_id="gemini", *, wrong=None, **row):
    """Graded rows for every bank question. `wrong` maps a question ID to its failure label."""
    wrong = wrong or {}
    return [
        graded(run_id, q["question_id"], model_id, correct=q["question_id"] not in wrong,
               label=wrong.get(q["question_id"]), **row)
        for q in bank
    ]


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Project:
    """A disposable project root with config, a tiny checked dataset and run directories."""

    def __init__(self, root):
        self.root = Path(root)

    def run_dir(self, run_id):
        return self.root / "results" / "runs" / run_id

    def write_run(self, run_id, rows=None, *, bank=BANK, models=("gemini",), started_at=None,
                  dataset="raw", status="complete", checks=None, experiment=None,
                  hand_labels=None, agreement=None, graded_file=True, run_json=None):
        directory = self.run_dir(run_id)
        directory.mkdir(parents=True, exist_ok=True)
        write_jsonl(directory / "questions.jsonl", bank)
        config = {m["id"]: m for m in copy.deepcopy(MODELS_CONFIG)["models"]}
        if started_at is None:
            suffix = int(run_id[11:]) if len(run_id) > 10 else 1
            started_at = f"{run_id[:10]}T02:{suffix:02d}:00+00:00"
        record = {
            "run_id": run_id,
            "status": status,
            "started_at": started_at,
            "completed_at": started_at.replace("T02:", "T03:") if status == "complete" else None,
            "dataset": dataset,
            "dataset_version": "mesquite-2025-v1" if dataset == "raw" else "mesquite-2025-v1-planted",
            "prompt_version": "a" * 64,
            "metrics_version": sha256(self.root / "config/metrics.yaml"),
            "questions_sha256": sha256(directory / "questions.jsonl"),
            "models": [{**config[m], "resolved_versions": [config[m]["model"] + "-001"]} for m in models],
            "limits": {"max_tool_calls": 20},
        }
        if experiment is not None:
            record["experiment"] = experiment
        record.update(run_json or {})
        (directory / "run.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        report = check_report(dataset=dataset) if checks is None else checks
        (directory / "checks.json").write_text(json.dumps(report), encoding="utf-8")
        if rows is None:
            rows = [row for model in models for row in outcomes(run_id, bank, model)]
        answers = [{k: v for k, v in row.items() if k not in GRADED_FIELDS} for row in rows]
        write_jsonl(directory / "answers.jsonl", answers)
        (directory / "errors.jsonl").write_text("", encoding="utf-8")
        if graded_file:
            write_jsonl(directory / "graded.jsonl", rows)
        if hand_labels is not None:
            write_jsonl(directory / "hand_labels.jsonl", hand_labels)
        if agreement is not None:
            (directory / "agreement.json").write_text(json.dumps(agreement), encoding="utf-8")
        return directory

    # Readers for the published outputs.
    def csv(self, name):
        path = self.root / "results" / "exports" / name
        with path.open(newline="", encoding="utf-8") as stream:
            reader = csv.DictReader(stream)
            return reader.fieldnames, list(reader)

    def scoreboard(self):
        with (self.root / "results/scoreboard.csv").open(newline="", encoding="utf-8") as stream:
            reader = csv.DictReader(stream)
            return reader.fieldnames, list(reader)

    def query(self, sql, parameters=None):
        with duckdb.connect(str(self.root / "results/groundtruth.duckdb"), read_only=True) as db:
            result = db.execute(sql, parameters or [])
            columns = [c[0] for c in result.description]
            return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]

    def scorecard(self, run_id, model_id="gemini"):
        rows = self.query("SELECT * FROM scorecard WHERE run_id = ? AND model_id = ?", [run_id, model_id])
        assert len(rows) == 1, rows
        return rows[0]

    def write_settings(self, text, path="config/reporting.yaml"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target


GRADED_FIELDS = ("is_correct", "value_found", "judge_id", "judge_score", "failure_label", "grader_notes")


class FakeDestination:
    """Collect alerts instead of sending them."""

    def __init__(self):
        self.alerts = []

    def send(self, alert):
        self.alerts.append(alert)
        return f"fake alert {len(self.alerts)}"


def write_models_config(root):
    (Path(root) / "config/models.yaml").write_text(yaml.safe_dump(MODELS_CONFIG, sort_keys=False),
                                                   encoding="utf-8")


def build_tiny_database(path):
    """Two products and two months of the real raw CSVs, so fact_kpi stays small."""
    raw = ROOT / "data/raw"
    products = "('P001', 'P002')"
    with duckdb.connect(str(path)) as db:
        def load(table, where="TRUE"):
            db.execute(
                f"CREATE TABLE {table} AS SELECT * FROM read_csv(?) WHERE {where}", [str(raw / f"{table}.csv")]
            )

        load("warehouses")
        load("suppliers")
        load("customers")
        load("products", f"product_id IN {products}")
        load("inventory_policy", f"product_id IN {products}")
        load("inventory_daily", f"product_id IN {products} AND date < DATE '2025-03-01'")
        load("orders", "order_date < DATE '2025-03-01'")
        load("order_lines", f"product_id IN {products}")
        db.execute("DELETE FROM order_lines WHERE order_id NOT IN (SELECT order_id FROM orders)")
        load("purchase_orders", f"product_id IN {products} AND order_date < DATE '2025-02-20'")
        db.execute(
            "UPDATE purchase_orders SET received_date = NULL, units_received = NULL "
            "WHERE received_date >= DATE '2025-03-01'"
        )
