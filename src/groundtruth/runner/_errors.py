"""Errors raised before a run starts, inside one question, and when a run ends incomplete."""

TRANSIENT = "transient"  # rate limit, 5xx or network failure: retry with backoff
FATAL = "fatal"  # credentials, permission or unknown model: stop the run
FAILED = "failed"  # anything else: this question and model get no answer


class UnknownModelError(ValueError):
    """A requested model ID is not in config/models.yaml."""


class MissingCredentialsError(RuntimeError):
    """A selected hosted model has no API key in the environment."""


class DataCheckError(RuntimeError):
    """The active dataset's check report is missing, stale or failing."""


class ModelUnavailableError(RuntimeError):
    """A local model's server is unreachable or lacks the configured model."""


class RunError(RuntimeError):
    """A started run ended without an answer for every question and model."""

    def __init__(self, run_id: str, message: str):
        super().__init__(f"Run {run_id} is incomplete: {message}")
        self.run_id = run_id


class RunInterrupted(KeyboardInterrupt):
    """Ctrl-C stopped a started run; it is saved as incomplete."""

    def __init__(self, run_id: str):
        super().__init__(f"Run {run_id} interrupted")
        self.run_id = run_id


class ProviderError(Exception):
    """A model request failed; `kind` decides whether to retry, skip or stop."""

    def __init__(self, message: str, kind: str, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


class ToolServerError(Exception):
    """The MCP server could not start (fatal) or a session broke (this pair only)."""

    def __init__(self, message: str, fatal: bool = False):
        super().__init__(message)
        self.fatal = fatal


class TraceMismatch(Exception):
    """The server's call log disagrees with the runner's transcript."""
