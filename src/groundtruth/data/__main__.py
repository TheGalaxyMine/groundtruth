"""Build and check the selected dataset from the repository root."""

import argparse
import sys

import duckdb
import yaml

from ._loader import _load


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset", required=True, help="Dataset name in config/datasets.yaml"
    )
    args = parser.parse_args()
    try:
        _, path, report = _load(args.dataset)
    except (OSError, ValueError, KeyError, duckdb.Error, yaml.YAMLError) as error:
        print(f"Could not load {args.dataset!r}: {error}", file=sys.stderr)
        return 2

    print(f"Check report: {path}")
    failures = [check["check"] for check in report["checks"] if check["count"]]
    if failures:
        print("Failed checks: " + ", ".join(dict.fromkeys(failures)))
        return 1
    print("All checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
