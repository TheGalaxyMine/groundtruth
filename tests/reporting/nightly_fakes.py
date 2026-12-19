"""Fakes for the nightly job: data load, bank build, runner, judge and a local git remote."""

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml
from reporting_helpers import MODELS_CONFIG, ROOT, check_report, question

from groundtruth.runner import RunError

CLEAN_SQL = {m["id"]: m["sql"] for m in yaml.safe_load((ROOT / "config/metrics.yaml").read_text())}

# Five fill-rate questions, so breaking order_fill_rate drops accuracy by half.
NIGHTLY_BANK = [
    *(question(f"q-fill-{n}", metric_id="order_fill_rate", filters={"product": "P001"}, value=0.9 + n / 100)
      for n in range(1, 6)),
    *(question(f"q-stock-{n}", metric_id="stockout_rate", filters={"product": "P002"}, value=n / 50)
      for n in range(1, 4)),
    question("hw-010", metric_id=None, type="multi_step", difficulty="hard",
             answer={"columns": ["supplier_id", "open_pos"], "rows": [["S01", 3], ["S04", 5]], "tolerance": 0}),
    question("hw-029", metric_id=None, type="unanswerable", difficulty="hard", answer=None,
             text="What was net revenue after refunds on Web orders in November 2025?"),
]


def sha256(data) -> str:
    """The digest of bytes, or of a file's bytes."""
    if isinstance(data, Path):
        data = data.read_bytes()
    return hashlib.sha256(data).hexdigest()


class Calls(list):
    """The order in which the nightly job used each step."""


class FakeLoad:
    def __init__(self, calls, failures=None):
        self.calls = calls
        self.failures = failures

    def __call__(self, name):
        self.calls.append(("load_dataset", name))
        report = check_report(self.failures)
        Path("data/checks.json").write_text(json.dumps(report), encoding="utf-8")
        return Path("data/groundtruth.duckdb").resolve()


class FakeBank:
    def __init__(self, calls, bank=None):
        self.calls = calls
        self.bank = NIGHTLY_BANK if bank is None else bank

    def __call__(self):
        self.calls.append(("build_testbank",))
        report = json.loads(Path("data/checks.json").read_text())
        assert report["dataset"] == "raw" and report["passed"], "the bank must be built on checked raw data"
        path = Path("questions/generated/questions.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(q, sort_keys=True) + "\n" for q in self.bank), encoding="utf-8")
        return path.resolve()


class FakeRunner:
    """Write a run directory as the runner would. Agents follow whatever definition the catalog holds."""

    def __init__(self, calls, day, *, fail=False, error=None, minute=0):
        self.calls = calls
        self.day = day
        self.fail = fail
        self.error = error
        self.minute = minute
        self.seen = []

    def __call__(self, models, questions):
        bank_bytes = Path(questions).read_bytes()
        catalog = Path("config/metrics.yaml").read_bytes()
        sql = {m["id"]: m["sql"] for m in yaml.safe_load(catalog)}
        self.calls.append(("run", tuple(models)))
        self.seen.append({"models": list(models), "questions": Path(questions).resolve(),
                          "bank_sha": sha256(bank_bytes), "catalog_sha": sha256(catalog), "sql": sql})
        if self.error is not None:
            raise self.error
        runs = Path("results/runs")
        runs.mkdir(parents=True, exist_ok=True)
        number = 1
        while (runs / (self.day if number == 1 else f"{self.day}-{number:02d}")).exists():
            number += 1
        run_id = self.day if number == 1 else f"{self.day}-{number:02d}"
        directory = runs / run_id
        directory.mkdir()
        (directory / "questions.jsonl").write_bytes(bank_bytes)
        shutil.copyfile("data/checks.json", directory / "checks.json")
        (directory / "prompt.md").write_text("Answer with the tools.\n", encoding="utf-8")
        bank = [json.loads(line) for line in bank_bytes.decode().splitlines() if line]
        config = {m["id"]: m for m in MODELS_CONFIG["models"]}
        answers, calls = [], []
        for q in bank:
            for model in models:
                answers.append(self._answer(run_id, q, model, sql))
                calls.append({"run_id": run_id, "question_id": q["question_id"], "model_id": model,
                              "agent": model, "tool": "run_query", "input": {"sql": "SELECT 1"},
                              "started_at": f"{self.day}T09:00:01+00:00", "elapsed_ms": 3.0, "status": "ok",
                              "error": None})
        errors = []
        if self.fail:
            lost = answers.pop()
            errors.append({"run_id": run_id, "question_id": lost["question_id"], "model_id": lost["model_id"],
                           "error": "provider timed out after 5 attempts", "failed_at": f"{self.day}T09:30:00+00:00"})
        started = f"{self.day}T09:{self.minute + number:02d}:00+00:00"
        record = {
            "run_id": run_id,
            "status": "incomplete" if self.fail else "complete",
            "started_at": started,
            "completed_at": None if self.fail else started.replace("T09:", "T10:"),
            "dataset": "raw",
            "dataset_version": "mesquite-2025-v1",
            "prompt_version": "b" * 64,
            "metrics_version": sha256(catalog),
            "questions_sha256": sha256(bank_bytes),
            "models": [{**config[m], "resolved_versions": [config[m]["model"]]} for m in models],
            "limits": {"max_tool_calls": 20},
        }
        (directory / "run.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        for name, records in (("answers.jsonl", answers), ("tool_calls.jsonl", calls), ("errors.jsonl", errors)):
            (directory / name).write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        if self.fail:
            raise RunError(run_id, f"{len(answers)} of {len(answers) + 1} question-model pairs answered")
        return run_id

    @staticmethod
    def _answer(run_id, q, model, sql):
        key = q["answer"]
        if not q["answerable"]:
            final = "Cannot be determined: the tables record no refunds."
        elif "columns" in key:
            final = json.dumps({"columns": key["columns"], "rows": key["rows"]})
        else:
            value = key["value"]
            # An agent that runs a changed shared definition reports what it returns.
            if q["metric_id"] and sql.get(q["metric_id"]) != CLEAN_SQL[q["metric_id"]]:
                value *= 0.9
            final = repr(value)
        return {
            "run_id": run_id, "question_id": q["question_id"], "model_id": model, "final_answer": final,
            "explanation": "Computed with the shared metric definition.", "queries_run": ["SELECT 1"],
            "tool_calls": 1, "tokens_in": 1000, "tokens_out": 100, "seconds": 1.5, "cost_usd": 0.001,
        }


def stub_judge(request):
    """Score every explanation 4 and pick the first permitted label for a miss."""
    allowed = request.allowed_labels
    label = None if not allowed or None in allowed else allowed[0]
    return json.dumps({"score": 4, "reason": "Stub verdict.", "failure_label": label})


def git(args, env, cwd=None, check=True):
    result = subprocess.run(["git", *map(str, args)], cwd=cwd, env=env, capture_output=True, text=True)
    if check and result.returncode:
        raise AssertionError(f"git {' '.join(map(str, args))} failed: {result.stderr}")
    return result


@dataclass
class Remote:
    """A bare repository standing in for GitHub, with one commit on main."""

    bare: Path
    base: Path
    env: dict
    main: str

    @property
    def url(self):
        return self.bare.as_uri()

    def head(self, branch="nightly-results"):
        result = git(["--git-dir", self.bare, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                     self.env, check=False)
        return result.stdout.strip() or None

    def files(self, branch="nightly-results"):
        out = git(["--git-dir", self.bare, "ls-tree", "-r", "--name-only", branch], self.env).stdout
        return set(out.split())

    def read(self, path, branch="nightly-results"):
        result = subprocess.run(["git", "--git-dir", str(self.bare), "show", f"{branch}:{path}"],
                                env=self.env, capture_output=True, check=True)
        return result.stdout

    def blob(self, path, branch="nightly-results"):
        return git(["--git-dir", self.bare, "rev-parse", f"{branch}:{path}"], self.env).stdout.strip()

    def parents(self, branch="nightly-results"):
        out = git(["--git-dir", self.bare, "rev-list", "--parents", "-n", "1", branch], self.env).stdout.split()
        return out[1:]


def make_remote(base, env):
    bare = base / "origin.git"
    git(["init", "--bare", "--initial-branch=main", bare], env)
    seed = base / "seed"
    git(["clone", bare.as_uri(), seed], env)
    (seed / "README.md").write_text("GroundTruth main\n", encoding="utf-8")
    git(["-C", seed, "add", "README.md"], env)
    git(["-C", seed, "commit", "-m", "Seed main"], env)
    git(["-C", seed, "push", "origin", "HEAD:main"], env)
    main = git(["-C", seed, "rev-parse", "HEAD"], env).stdout.strip()
    return Remote(bare=bare, base=base, env=env, main=main)


def clone_job(remote, name, project_root):
    """A fresh CI checkout: the repository plus this test's config and tiny dataset."""
    job = remote.base / name
    git(["clone", "--depth=1", remote.url, job], remote.env)
    for folder in ("config", "data"):
        shutil.copytree(project_root / folder, job / folder, dirs_exist_ok=True)
    return job
