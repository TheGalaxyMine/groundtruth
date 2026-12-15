"""Public data loading and validation interface."""

from ._checks import CheckReport
from ._loader import load_dataset, run_checks

__all__ = ["CheckReport", "load_dataset", "run_checks"]
