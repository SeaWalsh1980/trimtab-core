"""A review-triage config for tests: the table an instance would carry.

The package names no plugin (trimtab-core ADR 0085), so a test that selects a
row needs an instance's `review-triage.json`. This is one, with the skill names
and the item map of the table the move began from, checked against the 55 item
IDs of the base doctrine.
"""

from __future__ import annotations

import json

from trimtab import review_triage_config as config

HARNESS_IDS = frozenset("""
    AGW-1 AGW-2 AGW-3 AGW-4 APR-1 APR-2 ARC-1 ARC-2 ARC-3 ARC-4 ARC-5 CFG-1 CFG-2
    ENG-1 ENG-2 ENG-3 ENG-4 ENG-5 ENG-6 ENG-6.1 ENG-6.2 ENG-6.3 ENG-6.4 ENG-7
    ENG-7.1 ENG-7.2 ENG-7.3 NRM-1 NRM-2 NRM-3 REL-1 REL-2 REL-3 REL-4 REL-5
    SEC-1 SEC-2 SEC-2.1 SEC-2.2 SEC-2.3 SEC-2.4 SEC-2.5 SEC-3 SEC-4 SEC-4.1
    SEC-4.2 SEC-4.3 SEC-4.4 SEC-4.5 SEC-4.6 SEC-5 SEC-6 SEC-7 TST-1 TST-2 TST-3
    TST-4
""".split())

DOCUMENT = {
    "schema_version": 1,
    "rows": {
        "1a": {"alternatives": ["superpowers:requesting-code-review"]},
        "1b": {"recommended": ["mattpocock-skills:code-review"]},
        "5": {"recommended": ["trimtab-reviewer", "mattpocock-skills:codebase-design"],
              "alternatives": ["agent-skills:api-and-interface-design"]},
        "7": {"recommended": ["agent-skills:accessibility-auditor"],
              "alternatives": ["agent-skills:accessibility-engineering"]},
        "8": {"recommended": ["agent-skills:observability-and-instrumentation"],
              "alternatives": ["reliability-patterns", "trimtab-reviewer"]},
        "9": {"recommended": ["trimtab-reviewer"], "alternatives": ["reliability-patterns"]},
        "10": {"recommended": ["agent-skills:performance-optimization"],
               "alternatives": ["agent-skills:web-performance-auditor"]},
        "11": {"recommended": ["dependency-management"]},
        "12": {"recommended": ["agent-skills:api-and-interface-design"],
               "alternatives": ["trimtab-reviewer"]},
        "13": {"recommended": ["infrastructure-operations"],
               "alternatives": ["security-implementation", "agent-skills:ci-cd-and-automation"]},
        "14": {"recommended": ["agent-skills:documentation-and-adrs"]},
        "15": {"recommended": ["mattpocock-skills:writing-for-agents"]},
        "16": {"recommended": ["agent-skills:code-simplification"]},
    },
    "items": {
        "SEC": ["6"], "ARC": ["5"],
        "REL-1": ["9"], "REL-2": ["9"], "REL-3": ["9"], "REL-4": ["8"], "REL-5": ["4"],
        "ENG-1": [], "ENG-2": ["4"], "ENG-3": ["11"], "ENG-4": ["12"], "ENG-5": [],
        "ENG-6": ["10"], "ENG-7": [],
        "AGW": [], "APR": [], "CFG": [], "NRM": [], "TST": [],
    },
}


def text(**changes) -> str:
    """The document as JSON, with top-level keys replaced (a key set to None is removed)."""
    doc = {**DOCUMENT, **changes}
    return json.dumps({k: v for k, v in doc.items() if v is not None})


CONFIG = config.parse(text(), HARNESS_IDS)
