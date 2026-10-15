"""Safety guardrails: read-only SQL sanitizer, injection blocker, and step budget checks."""

from __future__ import annotations

import re

from ops_agent.config import MAX_SQL_ROWS

FORBIDDEN_SQL_KEYWORDS = (
    "DROP",
    "DELETE",
    "UPDATE",
    "INSERT",
    "ALTER",
    "CREATE",
    "REPLACE",
    "TRUNCATE",
    "ATTACH",
    "DETACH",
    "PRAGMA",
    "VACUUM",
    "REINDEX",
)

_FORBIDDEN_RE = re.compile(
    r"\b(" + "|".join(FORBIDDEN_SQL_KEYWORDS) + r")\b",
    flags=re.IGNORECASE,
)


class GuardrailViolation(ValueError):
    """Raised whenever an agent tool call violates security or budget guardrails."""


def sanitize_readonly_sql(query: str) -> str:
    """Validate that a SQL query is strictly single-statement read-only SELECT/WITH."""
    cleaned = query.strip()
    if not cleaned:
        raise GuardrailViolation("Empty SQL query rejected.")

    # Block SQL comments and stacked statements
    if "--" in cleaned or "/*" in cleaned or "*/" in cleaned:
        raise GuardrailViolation("SQL comments ('--', '/*') are blocked by read-only guardrail.")

    # Strip single trailing semicolon, reject any internal semicolon (stacked injection)
    if cleaned.endswith(";"):
        cleaned = cleaned[:-1].strip()
    if ";" in cleaned:
        raise GuardrailViolation("Stacked multi-statement SQL is blocked by read-only guardrail.")

    upper_start = cleaned.lstrip().upper()
    if not (upper_start.startswith("SELECT ") or upper_start.startswith("WITH ")):
        raise GuardrailViolation("Only read-only SELECT / WITH queries are permitted.")

    match = _FORBIDDEN_RE.search(cleaned)
    if match:
        raise GuardrailViolation(
            f"Forbidden SQL keyword '{match.group(1).upper()}' blocked by read-only guardrail."
        )

    # Enforce row limit cap if none provided
    if not re.search(r"\bLIMIT\s+\d+\b", cleaned, flags=re.IGNORECASE):
        cleaned = f"{cleaned} LIMIT {MAX_SQL_ROWS}"

    return cleaned
