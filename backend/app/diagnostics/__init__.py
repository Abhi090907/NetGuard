"""Deterministic, explainable diagnostics.

The package is split so that each part can be tested in isolation:

* `context`   — loads the windowed evidence once, immutably.
* `rules`     — device- and service-level rules, pure functions of that context.
* `correlation` — network-level hypotheses across devices.
* `engine`    — runs both, orders the result, summarises it honestly.

Nothing here calls an external service, an LLM or the network. No rule writes to
the database.
"""

from __future__ import annotations

from app.diagnostics.context import EvidenceContext, load_context
from app.diagnostics.engine import Investigation, investigate
from app.diagnostics.thresholds import DiagnosticThresholds
from app.diagnostics.types import RULES_VERSION, EvidenceRef, Finding

__all__ = [
    "RULES_VERSION",
    "DiagnosticThresholds",
    "EvidenceContext",
    "EvidenceRef",
    "Finding",
    "Investigation",
    "investigate",
    "load_context",
]
