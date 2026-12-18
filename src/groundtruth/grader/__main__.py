"""python -m groundtruth.grader RUN_ID | --agreement RUN_ID"""

import argparse
import sys

from ._agreement import compare_hand_labels
from ._errors import GradingError
from ._grade import grade


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m groundtruth.grader",
        description="Grade a completed run, or compare its graded answers with the owner's hand labels.",
    )
    parser.add_argument("run_id", help="Run directory name under results/runs/, such as 2026-12-17.")
    parser.add_argument(
        "--agreement",
        action="store_true",
        help="Compare hand_labels.jsonl with graded.jsonl and write agreement.json.",
    )
    args = parser.parse_args(argv)
    try:
        path = compare_hand_labels(args.run_id) if args.agreement else grade(args.run_id)
    except (GradingError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
