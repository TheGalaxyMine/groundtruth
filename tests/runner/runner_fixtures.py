"""Shared constants for the runner tests: config, keys and a bank of sentinel questions."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 17, 21, 30, 5, tzinfo=UTC)

PROMPT = (
    "You answer business questions about Mesquite Supply Co. using only the four tools.\n"
    "End your reply with exactly one JSON object:\n"
    '{"final_answer": "...", "explanation": "..."}\n'
)

MODELS = {
    "models": [
        {
            "id": "claude",
            "provider": "anthropic",
            "model": "claude-sonnet-5-5",
            "api_key_env": "ANTHROPIC_API_KEY",
            "input_usd_per_million": 3.0,
            "output_usd_per_million": 15.0,
        },
        {
            "id": "gpt",
            "provider": "openai",
            "model": "gpt-5.4-mini-2026-03-17",
            "api_key_env": "OPENAI_API_KEY",
            "input_usd_per_million": 0.75,
            "output_usd_per_million": 4.5,
        },
        {
            "id": "gemini",
            "provider": "google",
            "model": "gemini-3.5-flash-lite",
            "api_key_env": "GEMINI_API_KEY",
            "input_usd_per_million": 0.3,
            "output_usd_per_million": 2.5,
        },
        {
            "id": "ollama",
            "provider": "ollama",
            "model": "qwen3:8b",
            "base_url": "http://localhost:11434",
            "api_key_env": None,
            "input_usd_per_million": 0,
            "output_usd_per_million": 0,
        },
    ],
    "judge_models": ["claude", "gpt"],
}

DATASETS = {
    "default": "raw",
    "database": "data/groundtruth.duckdb",
    "check_report": "data/checks.json",
    "datasets": {
        "raw": {"path": "data/raw/", "version": "fixture-raw-v1"},
        "planted_bugs": {
            "path": "data/planted_bugs/",
            "version": "fixture-planted-v1",
            "manifest": "data/planted_bugs/manifest.json",
        },
    },
}

KEYS = {
    "ANTHROPIC_API_KEY": "sk-ant-FAKE-KEY-SENTINEL-0001",
    "OPENAI_API_KEY": "sk-FAKE-KEY-SENTINEL-0002",
    "GEMINI_API_KEY": "FAKE-KEY-SENTINEL-0003",
}

# Every private field carries a sentinel that must never reach a model.
QUESTIONS = [
    {
        "question_id": "q-sentinel-001",
        "text": "What was the stockout rate for P009 at W01 in March 2025?",
        "metric_id": "metric_sentinel_alpha",
        "filters": {"product": "FILTER-SENTINEL-A", "month": "FILTER-SENTINEL-M"},
        "type": "single_metric",
        "difficulty": "easy",
        "answer": {"value": 0.918273645546372, "tolerance": 0.000777},
        "answerable": True,
        "tags": ["TAG-SENTINEL"],
    },
    {
        "question_id": "q-sentinel-002",
        "text": "Show shipped units by warehouse for P001 in 2025 as a table.",
        "metric_id": None,
        "filters": {"product": "FILTER-SENTINEL-B"},
        "type": "multi_step",
        "difficulty": "hard",
        "answer": {"columns": ["COLUMN-SENTINEL"], "rows": [["ROW-SENTINEL", 424242.4242]], "tolerance": 0},
        "answerable": True,
    },
    {
        "question_id": "q-sentinel-003",
        "text": "Which carrier delivered the most orders in 2025?",
        "metric_id": None,
        "filters": {},
        "type": "unanswerable",
        "difficulty": "hard",
        "answer": None,
        "answerable": False,
    },
]

SENTINELS = [
    "q-sentinel",
    "metric_sentinel",
    "FILTER-SENTINEL",
    "0.918273645546372",
    "0.000777",
    "COLUMN-SENTINEL",
    "ROW-SENTINEL",
    "424242.4242",
    "TAG-SENTINEL",
    '"answerable"',
    '"tolerance"',
    '"difficulty"',
    "single_metric",
    "multi_step",
    "unanswerable",
    *KEYS.values(),
]


def report(dataset="raw", version="fixture-raw-v1", passed=True):
    failing = [] if passed else ["DUP-ROW-1", "DUP-ROW-2"]
    return {
        "dataset": dataset,
        "version": version,
        "checked_at": "2026-12-17T20:00:00+00:00",
        "passed": passed,
        "checks": [
            {
                "check": "duplicate_order_lines",
                "table": "order_lines",
                "ids": failing,
                "count": len(failing),
                "message": "Repeated order_line_id",
            }
        ],
    }


def write_report(root, **kwargs):
    path = Path(root) / "data/checks.json"
    path.write_text(json.dumps(report(**kwargs), indent=2) + "\n", encoding="utf-8")
    return path


def write_bank(path, questions):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(q, ensure_ascii=False, sort_keys=True) + "\n" for q in questions)
    path.write_text(text, encoding="utf-8")
    return path


@dataclass
class Project:
    root: Path
    bank: Path
