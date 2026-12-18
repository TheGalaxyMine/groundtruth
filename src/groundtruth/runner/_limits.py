"""Budgets applied identically to every question and model, saved in run.json."""

MAX_TOOL_CALLS = 20  # model-requested calls per question, then one request without tools
BUSY_RETRIES = 3  # extra attempts when run_query reports a busy server
BUSY_RETRY_SECONDS = 2
PROVIDER_ATTEMPTS = 5  # total attempts per model request on transient errors
PROVIDER_BACKOFF_SECONDS = 2  # doubles after each failed attempt
PROVIDER_MAX_BACKOFF_SECONDS = 60
PROVIDER_TIMEOUT_SECONDS = 300
MAX_OUTPUT_TOKENS = 16384  # per model request, including any reasoning tokens
TOOL_CALL_TIMEOUT_SECONDS = 60  # client-side guard; the server cancels queries at 10 s
SERVER_START_TIMEOUT_SECONDS = 60
OLLAMA_PREFLIGHT_TIMEOUT_SECONDS = 10
TRANSCRIPT_OUTPUT_CHARS = 20_000
OLLAMA_CONTEXT_TOKENS = 32768  # Ollama's small default window would cut tool results


def limits() -> dict:
    return {
        "max_tool_calls": MAX_TOOL_CALLS,
        "busy_retries": BUSY_RETRIES,
        "busy_retry_seconds": BUSY_RETRY_SECONDS,
        "provider_attempts": PROVIDER_ATTEMPTS,
        "provider_backoff_seconds": PROVIDER_BACKOFF_SECONDS,
        "provider_max_backoff_seconds": PROVIDER_MAX_BACKOFF_SECONDS,
        "provider_timeout_seconds": PROVIDER_TIMEOUT_SECONDS,
        "max_output_tokens": MAX_OUTPUT_TOKENS,
        "tool_call_timeout_seconds": TOOL_CALL_TIMEOUT_SECONDS,
        "transcript_output_chars": TRANSCRIPT_OUTPUT_CHARS,
        "ollama_context_tokens": OLLAMA_CONTEXT_TOKENS,
    }


def backoff(attempt: int, retry_after: float | None = None) -> float:
    """Seconds to wait after failed attempt `attempt` (1-based): 2, 4, 8, 16."""
    delay = min(PROVIDER_MAX_BACKOFF_SECONDS, PROVIDER_BACKOFF_SECONDS * 2 ** (attempt - 1))
    if retry_after:
        delay = max(delay, min(retry_after, PROVIDER_MAX_BACKOFF_SECONDS))
    return delay
