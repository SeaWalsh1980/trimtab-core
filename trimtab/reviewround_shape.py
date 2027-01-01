"""The shape of a review-loop finding (ADR 0104): one source for the round findings block
(`trimtab.reviewround`) and the ledger that holds it (`trimtab.reviewround_ledger`), so the two cannot drift
(ENG-4). Constants only: no I/O and no imports beyond the standard library, so the pure decisions can depend on
it without depending on the ledger's storage (ARC-3).
"""

from __future__ import annotations

import re

SEVERITIES = ("critical", "high", "medium", "low")
# Where the pass that raised a finding says it came from (ADR 0112): the change caused it, made it worse, or the
# merge-base has it and the change does not make it worse; `unknown` when the pass cannot tell or did not say.
PRE_EXISTING = "pre-existing"
ORIGINS = ("introduced", "worsened", PRE_EXISTING, "unknown")
CATEGORY = re.compile(r"[a-z0-9-]{1,64}")
MAX_RULE = 64  # characters in a rule ID
# A rule ID, or `-` for none: a base rule's (`ENG-7.2`) or a project's, whose prefix may have several parts
# (`CT-LOGGING-AND-PII-3`, ADR 0114).
RULE = re.compile(rf"(?=.{{1,{MAX_RULE}}}\Z)(?:-|[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-[0-9]+(?:\.[0-9]+)?)")
PRINTABLE = re.compile(r"[\x20-\x7e]*")
MAX_ITEMS = 200  # rows in one findings submission, as `reviewfindings.MAX_ROWS`; one file per pass keeps it in bounds
MAX_TEXT = 500  # characters in a finding's text or its recommended fix
MAX_ROUNDS = 10  # RVL-1
