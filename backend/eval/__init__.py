"""Offline evaluation suite for the contract analyzer.

- ``metrics.py``  — deterministic scoring (fairness / issue detection / law
  citation grounding), pure functions of (gold, prediction).
- ``harness.py``  — prediction adapters that run the real analyzer (or an
  offline mock for plumbing checks).
- ``run_eval.py`` — CLI entry: ``python -m eval.run_eval [--mock]``.
- ``datasets/``   — golden sets (jsonl, one sample per line).
"""
