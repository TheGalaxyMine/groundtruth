"""Shared offline helpers: run-directory builder, sample records and a stub judge."""

import copy
import hashlib
import json
import threading
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RUN_ID = "2026-12-17"

# The tests pin their own models config, so changing the repo's models or judge
# order cannot change what they expect. It mirrors config/models.yaml on main as
# of 2026-12-18. test_config.py checks the repo's real file separately.
MODELS_CONFIG = {
    "models": [
        {"id": "claude", "provider": "anthropic", "model": "claude-sonnet-5-5",
         "api_key_env": "ANTHROPIC_API_KEY", "input_usd_per_million": 2.0, "output_usd_per_million": 10.0},
        {"id": "gpt", "provider": "openai", "model": "gpt-5.4-mini-2026-03-17",
         "api_key_env": "OPENAI_API_KEY", "input_usd_per_million": 0.75, "output_usd_per_million": 4.5},
        {"id": "gemini", "provider": "google", "model": "gemini-3.5-flash-lite",
         "api_key_env": "GEMINI_API_KEY", "input_usd_per_million": 0.3, "output_usd_per_million": 2.5},
        {"id": "ollama", "provider": "ollama", "model": "qwen3:8b", "base_url": "http://localhost:11434",
         "api_key_env": None, "input_usd_per_million": 0, "output_usd_per_million": 0},
    ],
    "judge_models": ["claude", "gpt"],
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

STOCKOUT = {
    "question_id": "q-0001",
    "text": "What was the stockout rate for P009 at W01 in March 2025?",
    "metric_id": "stockout_rate",
    "filters": {"product": "P009", "warehouse": "W01", "month": "2025-03"},
    "type": "single_metric",
    "difficulty": "easy",
    "answer": {"value": 0.0967741935483871, "tolerance": 0.0001},
    "answerable": True,
}

REVENUE_DECLINE = {
    "question_id": "hw-029",
    "text": (
        "What was net revenue on Web orders placed in November 2025 after subtracting "
        "all refunds issued for those orders through December 31, 2025? Give the amount in dollars."
    ),
    "metric_id": None,
    "filters": {},
    "type": "unanswerable",
    "difficulty": "hard",
    "answer": None,
    "answerable": False,
}

TABLE = {
    "question_id": "hw-020",
    "text": "Which suppliers still had open purchase orders at the end of 2025?",
    "metric_id": None,
    "filters": {},
    "type": "multi_step",
    "difficulty": "hard",
    "answer": {
        "columns": ["supplier_id", "open_pos", "units_on_order"],
        "rows": [["S01", 3, 420], ["S04", 5, 610]],
        "tolerance": 0,
    },
    "answerable": True,
}


def question(**changes):
    return {**STOCKOUT, **changes}


def answer(question_id="q-0001", final_answer="9.68%", explanation=None, model_id="claude", **extra):
    record = {
        "run_id": RUN_ID,
        "question_id": question_id,
        "model_id": model_id,
        "final_answer": final_answer,
        "explanation": (
            "P009 ended 3 of 31 March days at W01 with zero stock."
            if explanation is None
            else explanation
        ),
        "queries_run": [
            "SELECT AVG(CASE WHEN on_hand_units = 0 THEN 1 ELSE 0 END) FROM inventory_daily "
            "WHERE product_id = 'P009' AND warehouse_id = 'W01' "
            "AND date >= DATE '2025-03-01' AND date < DATE '2025-04-01'"
        ],
        "tool_calls": 1,
        "tokens_in": 2100,
        "tokens_out": 180,
        "seconds": 4.2,
        "cost_usd": 0.006,
    }
    record.update(extra)
    return record


def check_report(failures=None, dataset="raw"):
    """A complete report. `failures` maps check name to (table, ids)."""
    failures = failures or {}
    names = {
        "duplicate_order_lines": "order_lines",
        "missing_product_id": "order_lines",
        "negative_on_hand": "inventory_daily",
        "received_before_ordered": "purchase_orders",
        "unit_cost_in_cents": "purchase_orders",
    }
    names.update({name: table for name, (table, _) in failures.items()})
    checks = []
    for name, table in names.items():
        ids = sorted(failures[name][1]) if name in failures else []
        checks.append(
            {"check": name, "table": table, "ids": ids, "count": len(ids), "message": f"{name} check."}
        )
    return {
        "dataset": dataset,
        "version": "mesquite-2025-v1" if dataset == "raw" else "mesquite-2025-v1-planted",
        "checked_at": "2026-12-17T01:00:00+00:00",
        "passed": not any(check["count"] for check in checks),
        "checks": checks,
    }


def write_jsonl(path, records):
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )


class Project:
    def __init__(self, root):
        self.root = root

    def run_dir(self, run_id=RUN_ID):
        return self.root / "results" / "runs" / run_id

    def write_run(
        self,
        questions,
        answers,
        *,
        run_id=RUN_ID,
        models=("claude",),
        status="complete",
        checks="default",
        tool_calls=None,
        transcripts=None,
        errors=None,
        run_json=None,
        dataset="raw",
    ):
        run = self.run_dir(run_id)
        run.mkdir(parents=True, exist_ok=True)
        write_jsonl(run / "questions.jsonl", questions)
        digest = hashlib.sha256((run / "questions.jsonl").read_bytes()).hexdigest()
        config = {m["id"]: m for m in _models_config()["models"]}
        record = {
            "run_id": run_id,
            "started_at": "2026-12-17T02:00:00+00:00",
            "completed_at": "2026-12-17T03:00:00+00:00",
            "status": status,
            "dataset": dataset,
            "dataset_version": "mesquite-2025-v1",
            "prompt_version": "sha256:prompt",
            # Lowercase SHA-256 hex of the catalog bytes, as the runner records it.
            "metrics_version": hashlib.sha256(
                (self.root / "config/metrics.yaml").read_bytes()
            ).hexdigest(),
            "questions_sha256": digest,
            "limits": {"max_turns": 20},
            "models": [config[m] for m in models],
        }
        record.update(run_json or {})
        (run / "run.json").write_text(json.dumps(record), encoding="utf-8")
        write_jsonl(run / "answers.jsonl", answers)
        if checks == "default":
            checks = check_report()
        if checks is not None:
            (run / "checks.json").write_text(json.dumps(checks), encoding="utf-8")
        if tool_calls is None:
            tool_calls = [
                {
                    "run_id": run_id,
                    "question_id": a["question_id"],
                    "model_id": a["model_id"],
                    "agent": a["model_id"],
                    "tool": "run_query",
                    "input": {"sql": sql},
                    "started_at": "2026-12-17T02:00:01+00:00",
                    "elapsed_ms": 12.5,
                    "status": "ok",
                    "error": None,
                }
                for a in answers
                for sql in a.get("queries_run", [])
            ]
        write_jsonl(run / "tool_calls.jsonl", tool_calls)
        if transcripts is not None:
            write_jsonl(run / "transcripts.jsonl", transcripts)
        if errors is not None:
            write_jsonl(run / "errors.jsonl", errors)
        return run

    def graded(self, run_id=RUN_ID):
        path = self.run_dir(run_id) / "graded.jsonl"
        lines = path.read_text(encoding="utf-8").split("\n")
        return [json.loads(line) for line in lines if line]


def _models_config():
    return copy.deepcopy(MODELS_CONFIG)


def write_models_config(root):
    """Write the pinned models config into a fixture project."""
    (root / "config/models.yaml").write_text(yaml.safe_dump(MODELS_CONFIG, sort_keys=False), encoding="utf-8")


def verdict(score=4, reason="The explanation matches the evidence.", label=None):
    return {"score": score, "reason": reason, "failure_label": label}


class StubJudge:
    """Return canned verdicts keyed by (question_id, model_id).

    A value may be a verdict dict, raw reply text, an exception to raise, or a
    callable taking the request. Unkeyed cases get a score of 4 and the first
    permitted label, which keeps the stub inside the request's own rules.
    """

    def __init__(self, verdicts=None, default=None):
        self.verdicts = dict(verdicts or {})
        self.default = default
        self.requests = []
        self._lock = threading.Lock()

    def __call__(self, request):
        with self._lock:
            self.requests.append(request)
        value = self.verdicts.get((request.question_id, request.model_id), self.default)
        if value is None:
            value = verdict(label=request.allowed_labels[0] if request.allowed_labels else None)
        if callable(value):
            value = value(request)
        if isinstance(value, BaseException):
            raise value
        return value if isinstance(value, str) else json.dumps(value)

    def request(self, question_id, model_id="claude"):
        matches = [
            r for r in self.requests if (r.question_id, r.model_id) == (question_id, model_id)
        ]
        assert len(matches) == 1, matches
        return matches[0]
