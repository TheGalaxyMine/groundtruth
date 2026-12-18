"""The repo's real config/models.yaml, which the other grader tests replace with a pinned copy."""

from shutil import copy2

import pytest
import yaml
from grader_helpers import MODELS_CONFIG, ROOT

from groundtruth.grader._run import judge_for, load_models_config

PROVIDERS = {"anthropic", "openai", "google", "ollama"}


@pytest.fixture
def real_config(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    copy2(ROOT / "config/models.yaml", tmp_path / "config/models.yaml")
    monkeypatch.chdir(tmp_path)
    return load_models_config()


def test_repo_models_config_loads_and_every_judge_is_configured(real_config):
    configured, judges = real_config
    assert judges, "judge_models must name at least one judge"
    assert len(set(judges)) == len(judges)
    for judge_id in judges:
        assert judge_id in configured, judge_id
        judge = configured[judge_id]
        assert judge["provider"] in PROVIDERS, judge_id
        if judge["provider"] != "ollama":
            assert judge.get("api_key_env"), f"hosted judge {judge_id} needs api_key_env"


def test_every_repo_model_has_an_independent_judge(real_config):
    configured, judges = real_config
    for model_id, record in configured.items():
        judge = judge_for(model_id, record, configured, judges)
        assert judge["id"] != model_id
        assert (judge["provider"], judge["model"]) != (record["provider"], record["model"])


def test_fixture_projects_use_the_pinned_config(project):
    written = yaml.safe_load((project.root / "config/models.yaml").read_text(encoding="utf-8"))
    assert written == MODELS_CONFIG
    assert written["judge_models"] == ["claude", "gpt"]
