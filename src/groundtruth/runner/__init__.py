"""Ask every selected model every bank question through the GroundTruth MCP tools.

`run(models, questions)` writes `results/runs/<run_id>/` with `run.json`,
`questions.jsonl`, `checks.json`, `prompt.md`, `answers.jsonl`,
`transcripts.jsonl`, `errors.jsonl` and the server's `tool_calls.jsonl`.
"""

from ._errors import (
    DataCheckError,
    MissingCredentialsError,
    ModelUnavailableError,
    RunError,
    RunInterrupted,
    UnknownModelError,
)
from ._limits import limits
from ._run import run

__all__ = [
    "DataCheckError",
    "MissingCredentialsError",
    "ModelUnavailableError",
    "RunError",
    "RunInterrupted",
    "UnknownModelError",
    "limits",
    "run",
]
