"""The id a request is logged under on both sides: its header, its shape, and a keyed write's own (#1867)."""
from __future__ import annotations

import hashlib
import re

HEADER = "X-Steering-Request"
REQUEST_ID = re.compile(r"[A-Za-z0-9-]{16,64}")


def of_key(key: str) -> str:
    """The name a keyed door write travels, is logged and is recorded under. The key itself is a
    bearer secret — a resent `enroll:` is reissued its credential on it alone (#1122) — so what
    is written down is its digest, and one digest greps across the client, the request log, the
    ledger and the journal."""
    return hashlib.sha256(key.encode()).hexdigest()[:32]
