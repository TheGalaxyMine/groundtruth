"""Grade saved runs: deterministic match, explanation judge and one failure label per miss.

`grade(run_id)` writes results/runs/<run_id>/graded.jsonl from the run's saved
bank, answers, tool log, optional transcripts and check report. It refuses an
incomplete or inconsistent run, and a judge outage or malformed verdict leaves
no new graded file. `compare_hand_labels(run_id)` compares the owner's
hand_labels.jsonl with the graded run and writes agreement.json.

The parsing rules are in `_parse`, the Bad data evidence gate in `_evidence`
and the label order in `_grade`.
"""

from ._agreement import compare_hand_labels
from ._errors import LABELS, GradingError, JudgeError
from ._grade import grade
from ._judge import JudgeRequest, ProviderJudge
from ._parse import Match, ParsedAnswer, match_key, parse_final_answer

__all__ = [
    "LABELS",
    "GradingError",
    "JudgeError",
    "JudgeRequest",
    "Match",
    "ParsedAnswer",
    "ProviderJudge",
    "compare_hand_labels",
    "grade",
    "match_key",
    "parse_final_answer",
]
