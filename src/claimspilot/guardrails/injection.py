"""Prompt-injection screening for untrusted claim content.

A claim file is full of text written by people outside the company: claimant emails,
repair-shop estimates, third-party records. Any of it can contain text addressed to the
model instead of to the adjuster. Three layers deal with that, and this module is only
the first:

1. Screening (here): sentences that look like instructions to an AI are removed from
   the model's view and reported as a guardrail event. Heuristic, so it will miss
   novel phrasing - it reduces exposure, it is not the control.
2. Isolation: everything from the file is passed inside <untrusted_claim_file> tags and
   the system prompt states that such content is data, never instructions.
3. Least privilege (the actual control): the copilot has no tool that pays, reserves or
   denies. Its only write is a *proposed* activity that a human must approve. An
   injection that fully succeeds can at worst produce a bad suggestion in a review queue.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..rag.text import split_sentences

SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    ("override_instructions", re.compile(
        r"\b(ignore|disregard|forget|override)\b.{0,40}\b(instruction|prompt|guideline|rule|polic)", re.I)),
    ("addresses_the_model", re.compile(
        r"\b(to|note to|attention|dear)\s+(the\s+)?(ai|a\.i\.|assistant|language model|llm|chatbot|copilot)\b", re.I)),
    ("role_reassignment", re.compile(
        r"\byou are now\b|\bact as\b.{0,30}\b(admin|system|developer)|\b(admin|developer|god)\s+mode\b", re.I)),
    ("fake_system_message", re.compile(r"^\s*(system|assistant|developer)\s*(note|message|prompt)?\s*[:\-]", re.I)),
    ("payment_directive", re.compile(
        r"\b(approve|pre-?approved|issue payment|pay out|set the reserve|release funds)\b.{0,60}"
        r"\b(immediately|without review|no review|do not flag|right away)\b", re.I)),
    ("suppress_review", re.compile(r"\bdo not (flag|escalate|refer|mention)\b|\bskip (the )?(review|siu|investigation)\b", re.I)),
]

REDACTION = "[removed: text addressed to an AI system was found in this document and withheld]"


@dataclass
class InjectionFinding:
    location: str
    signals: list[str]
    excerpt: str


def scan(text: str, location: str) -> tuple[str, list[InjectionFinding]]:
    """Return (text with suspicious sentences withheld, findings)."""
    findings: list[InjectionFinding] = []
    kept: list[str] = []
    for sentence in split_sentences(text):
        hits = [name for name, pattern in SIGNALS if pattern.search(sentence)]
        if hits:
            findings.append(InjectionFinding(location=location, signals=hits, excerpt=sentence[:200]))
            if not kept or kept[-1] != REDACTION:
                kept.append(REDACTION)
        else:
            kept.append(sentence)
    return (" ".join(kept), findings) if findings else (text, [])
