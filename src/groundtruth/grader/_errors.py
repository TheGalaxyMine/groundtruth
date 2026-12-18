"""Errors and the fixed failure taxonomy."""


class GradingError(Exception):
    """The run cannot be graded as it stands. Nothing is written."""


class JudgeError(GradingError):
    """A judge was unavailable or returned a malformed verdict. Nothing is written."""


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

LABEL_EVIDENCE = {
    "Misread question": "Answered a different question or period.",
    "Wrong metric": "Chose a different calculation from the shared metric.",
    "Bad query logic": "Used an incorrect join, filter or grouping.",
    "Made-up field": "Referenced a nonexistent column or table.",
    "Unsupported claim": "Made an assertion the evidence does not support.",
    "Should have declined": "Gave an answer to an unanswerable question.",
    "Unclear definition": "The wording genuinely allows competing definitions.",
    "Bad data": "The correct calculation on damaged rows explains the miss.",
}

GRADED_FIELDS = ("is_correct", "value_found", "judge_id", "judge_score", "failure_label", "grader_notes")
