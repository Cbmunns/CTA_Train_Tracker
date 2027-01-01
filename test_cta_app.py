"""Synchronized validation test suite entrypoint for the CTA Active Train Map app.

Delegates discovery to the focused test modules under ``tests/`` so both:
    python -m unittest -v test_cta_app.py
and:
    python -m unittest discover -s tests -v
run the complete validation suite identically.

IMPORTANT: Always update the test modules under ``tests/`` in parity with
production code and keep ``EXPECTED_*_SPEC_VERSION`` synchronized in
``tests/test_config_and_rules.py``.
"""

from __future__ import annotations

from pathlib import Path
import unittest


def load_tests(loader: unittest.TestLoader, _tests: unittest.TestSuite, _pattern: str) -> unittest.TestSuite:
    root = Path(__file__).resolve().parent
    tests_dir = root / "tests"
    return loader.discover(start_dir=str(tests_dir), pattern="test_*.py", top_level_dir=str(root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
