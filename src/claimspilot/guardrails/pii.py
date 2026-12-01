"""Reversible PII pseudonymisation.

Personal identifiers are replaced with stable placeholders before any text leaves the
process for a model provider. The mapping stays in memory in a `PiiVault`, so model
output that mentions a placeholder can be restored locally for the adjuster, and the
provider never sees the raw value. Detection is pattern-based: it is precise for
structured identifiers (SSN, phone, email, card numbers) and deliberately does not
attempt names, which the model needs in order to reason about who did what.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("CARD", re.compile(r"\b\d(?:[ -]?\d){12,15}\b")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)")),
]


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total, alt = total + d, not alt
    return total % 10 == 0


@dataclass
class PiiVault:
    forward: dict[str, str] = field(default_factory=dict)   # raw -> placeholder
    reverse: dict[str, str] = field(default_factory=dict)   # placeholder -> raw
    counts: dict[str, int] = field(default_factory=dict)

    def placeholder(self, kind: str, raw: str) -> str:
        if raw not in self.forward:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            token = f"[{kind}_{self.counts[kind]}]"
            self.forward[raw], self.reverse[token] = token, raw
        return self.forward[raw]

    def mask(self, text: str) -> str:
        for kind, pattern in PATTERNS:
            def repl(match: re.Match[str], kind: str = kind) -> str:
                raw = match.group(0)
                if kind == "CARD" and not _luhn_ok(re.sub(r"\D", "", raw)):
                    return raw
                return self.placeholder(kind, raw)
            text = pattern.sub(repl, text)
        return text

    def unmask(self, text: str) -> str:
        for token, raw in self.reverse.items():
            text = text.replace(token, raw)
        return text

    @property
    def total(self) -> int:
        return len(self.forward)
