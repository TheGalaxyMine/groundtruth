"""The provider-neutral turn shapes shared by every adapter."""

import json
from collections.abc import Mapping
from dataclasses import dataclass

from .._errors import FAILED, FATAL, TRANSIENT


@dataclass(frozen=True)
class ToolCall:
    id: str  # the provider's call ID, or "" when it gives none
    name: str
    arguments: dict | None  # None when the model sent something other than a JSON object


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    output: str
    is_error: bool


@dataclass(frozen=True)
class Turn:
    """One model response: visible text only, never hidden reasoning."""

    text: str
    tool_calls: tuple[ToolCall, ...]
    tokens_in: int
    tokens_out: int
    model_version: str | None
    stop: str | None = None  # why the turn ended, unless it ended normally or to call tools
    retry: bool = False  # the reply was unusable and was kept out of the history; ask once more


def kind_for_status(status: int) -> str:
    if status in (401, 402, 403, 404):  # bad key, billing, permission, unknown model
        return FATAL
    if status in (408, 429) or status >= 500:
        return TRANSIENT
    return FAILED


# Account problems no retry can fix. They arrive with ordinary statuses
# (Google's bad key and Anthropic's empty balance as 400, OpenAI's exhausted
# quota as 429), so only the error body identifies them.
_ACCOUNT_MARKERS = ("api_key_invalid", "api key not valid", "credit balance", "insufficient_quota")


def account_problem(*details: object) -> bool:
    text = " ".join(
        detail if isinstance(detail, str) else json.dumps(detail, default=str) for detail in details if detail
    ).lower()
    return any(marker in text for marker in _ACCOUNT_MARKERS)


def classify(status: int, *details: object) -> str:
    """The error kind from the status, unless the body names an account problem."""
    return FATAL if account_problem(*details) else kind_for_status(status)


def retry_after(headers: Mapping[str, str] | None) -> float | None:
    """Seconds from a numeric Retry-After header, if any."""
    if not headers:
        return None
    try:
        value = float(headers.get("retry-after") or headers.get("Retry-After") or "")
    except ValueError:
        return None
    return value if value > 0 else None


def parse_arguments(value: object) -> dict | None:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value) if value.strip() else {}
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    if value is None:
        return {}
    return None


def count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def error_text(output: str) -> str:
    """Mark a failed tool result for providers without an error flag."""
    return f"Error: {output}"
