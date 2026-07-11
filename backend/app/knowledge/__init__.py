"""Curated domain knowledge for the contract analyzer.

- ``regulations.json`` + :mod:`app.knowledge.regulation_index` — 法律条文要点库
  with deterministic retrieval, used to ground each finding's ``legal_basis``
  to a real statute article instead of a free-text citation the LLM may have
  hallucinated.
- ``kg.json`` + :mod:`app.knowledge.kg_index` — 合同风险知识图谱 (contract type
  → risk clause → consequence / measure), traversed per finding into a hit
  subgraph so the graph genuinely participates in the analysis.
"""
