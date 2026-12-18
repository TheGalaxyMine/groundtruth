"""Run models over a question bank: `python -m groundtruth.runner --models claude`."""

import argparse
import sys
from pathlib import Path

from ._errors import RunError, RunInterrupted
from ._run import run

DEFAULT_BANK = Path("questions/generated/questions.jsonl")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m groundtruth.runner",
        description="Ask each model every question through the MCP tools and print the run ID.",
    )
    parser.add_argument(
        "--models", nargs="+", required=True, metavar="ID", help="model IDs from config/models.yaml, space or comma separated"
    )
    parser.add_argument("--questions", type=Path, default=DEFAULT_BANK, help=f"question bank (default: {DEFAULT_BANK})")
    parser.add_argument("--max-workers", type=int, default=1, help="question-model pairs to run at once (default: 1)")
    args = parser.parse_args(argv)
    models = [part.strip() for value in args.models for part in value.split(",") if part.strip()]
    try:
        run_id = run(models, args.questions, max_workers=args.max_workers)
    except RunInterrupted as error:
        print(f"groundtruth.runner: {error}", file=sys.stderr)
        return 130  # the shell's code for a SIGINT exit
    except KeyboardInterrupt:
        print("groundtruth.runner: interrupted before a run started", file=sys.stderr)
        return 130
    except RunError as error:
        print(f"groundtruth.runner: {error}", file=sys.stderr)
        return 1
    except (ValueError, TypeError, RuntimeError, OSError) as error:
        print(f"groundtruth.runner: {error}", file=sys.stderr)
        return 2
    print(run_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
