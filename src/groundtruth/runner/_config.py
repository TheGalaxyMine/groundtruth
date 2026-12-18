"""Read the lead-owned configuration: models, credentials, the metric catalog and the prompt."""

import hashlib
import math
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

from ._errors import MissingCredentialsError, UnknownModelError

# Relative to the working directory, which is the project root.
MODELS_PATH = Path("config/models.yaml")
DATASETS_PATH = Path("config/datasets.yaml")
METRICS_PATH = Path("config/metrics.yaml")
PROMPT_PATH = Path("config/prompt.md")

PROVIDERS = ("anthropic", "openai", "google", "ollama")
DEFAULT_OLLAMA_URL = "http://localhost:11434"
_RATES = ("input_usd_per_million", "output_usd_per_million")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def single_line(value: object) -> bool:
    """A nonempty string the MCP server accepts as a session identifier."""
    return isinstance(value, str) and bool(value.strip()) and not any(ord(c) < 32 for c in value)


def _model_record(entry: object, where: str) -> dict:
    if not isinstance(entry, dict):
        raise ValueError(f"{where} must be a mapping")
    for field in ("id", "provider", "model"):
        if not single_line(entry.get(field)):
            raise ValueError(f"{where} needs a nonempty single-line {field!r}")
    if entry["provider"] not in PROVIDERS:
        raise ValueError(f"{where} has unknown provider {entry['provider']!r}; use one of {', '.join(PROVIDERS)}")
    key = entry.get("api_key_env")
    if entry["provider"] == "ollama":
        if key is not None:
            raise ValueError(f"{where}: a local Ollama model uses api_key_env: null")
    elif not single_line(key):
        raise ValueError(f"{where} needs api_key_env naming an environment variable")
    for field in _RATES:
        rate = entry.get(field)
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate < 0:
            raise ValueError(f"{where} needs a nonnegative number for {field!r}")
    if entry.get("base_url") is not None and not single_line(entry["base_url"]):
        raise ValueError(f"{where} has an invalid base_url")
    return dict(entry)


def load_models(path: Path | None = None) -> list[dict]:
    """Return every configured model record, validated, in file order."""
    path = path or MODELS_PATH
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config.get("models"), list) or not config["models"]:
        raise ValueError(f"{path} must contain a nonempty models list")
    records: list[dict] = []
    for index, entry in enumerate(config["models"], start=1):
        record = _model_record(entry, f"{path} model {index}")
        if any(other["id"] == record["id"] for other in records):
            raise ValueError(f"Duplicate model id {record['id']!r} in {path}")
        records.append(record)
    return records


def select_models(ids: Sequence[str], configured: list[dict]) -> list[dict]:
    """Return the requested records in the requested order."""
    if isinstance(ids, (str, bytes)) or not isinstance(ids, Sequence):
        raise TypeError("models must be a sequence of model IDs, such as ['claude']")
    ids = list(ids)
    if not ids:
        raise ValueError("Select at least one model")
    if not all(isinstance(model_id, str) for model_id in ids):
        raise TypeError("Model IDs must be strings")
    if len(set(ids)) != len(ids):
        raise ValueError(f"Each model may be selected once: {ids}")
    by_id = {record["id"]: record for record in configured}
    if unknown := [model_id for model_id in ids if model_id not in by_id]:
        raise UnknownModelError(
            f"Unknown model ID(s) {', '.join(map(repr, unknown))}. Configured: {', '.join(by_id)}"
        )
    return [dict(by_id[model_id]) for model_id in ids]


def credential_names(configured: list[dict]) -> frozenset[str]:
    return frozenset(record["api_key_env"] for record in configured if record.get("api_key_env"))


def resolve_credentials(selected: list[dict], environ: Mapping[str, str]) -> dict[str, str | None]:
    """Read keys for the selected hosted models only; name, never print, what is missing."""
    keys: dict[str, str | None] = {}
    missing = []
    for record in selected:
        name = record.get("api_key_env")
        if name is None:
            keys[record["id"]] = None
            continue
        value = (environ.get(name) or "").strip()
        if not value:
            missing.append(f"{record['id']} needs {name}")
        keys[record["id"]] = value
    if missing:
        raise MissingCredentialsError(
            "Missing API keys: " + "; ".join(missing) + ". Set them in the environment (see .env.example)."
        )
    return keys


def read_prompt() -> tuple[bytes, str]:
    """Return the common instructions as saved bytes and the exact text sent to models."""
    path = PROMPT_PATH
    try:
        data = path.read_bytes()
    except FileNotFoundError as error:
        raise FileNotFoundError(f"No agent instructions at {path}; the lead maintains config/prompt.md") from error
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"{path} must be UTF-8") from error
    if not text.strip():
        raise ValueError(f"{path} is empty")
    return data, text
