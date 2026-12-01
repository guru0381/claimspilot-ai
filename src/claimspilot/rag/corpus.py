"""Clause-aware parsing of policy forms.

Policy forms are not prose: a coverage answer lives in one clause and changes meaning
if the clause is split or merged with its neighbour. So instead of fixed-size windows
the corpus is chunked on the form's own structure, one clause per chunk, and each
chunk keeps the metadata an adjuster would use to read it: which form it belongs to,
whether it grants, excludes, limits or conditions coverage, which coverages it applies
to, and which clause an endorsement modifies.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

HEADING = re.compile(r"^###\s+(\S+)\s+(.*)$")
SECTION = re.compile(r"^#\s+(.*)$")
META = re.compile(r"^<!--\s*(.*?)\s*-->$")


@dataclass(frozen=True)
class Clause:
    id: str                 # e.g. "HO-300:I.X3"
    form: str               # e.g. "HO-300"
    number: str             # e.g. "I.X3"
    title: str
    section: str
    text: str
    type: str = "condition"  # definition|insuring_agreement|exclusion|limit|condition|guideline
    coverage: tuple[str, ...] = ()
    modifies: tuple[str, ...] = ()
    line: str = "all"
    form_title: str = ""
    extra: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def searchable(self) -> str:
        return f"{self.title}. {self.text}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("extra", None)
        return d


def _parse_meta(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split("|"):
        if ":" in part:
            key, value = part.split(":", 1)
            out[key.strip()] = value.strip()
    return out


def _split_list(value: str | None) -> tuple[str, ...]:
    return tuple(v.strip() for v in value.split(",") if v.strip()) if value else ()


def parse_form(path: Path) -> list[Clause]:
    lines = path.read_text(encoding="utf-8").splitlines()
    front: dict[str, str] = {}
    i = 0
    if lines and lines[0].strip() == "---":
        i = 1
        while i < len(lines) and lines[i].strip() != "---":
            if ":" in lines[i]:
                key, value = lines[i].split(":", 1)
                front[key.strip()] = value.strip()
            i += 1
        i += 1

    form, line, form_title = front.get("form", path.stem), front.get("line", "all"), front.get("title", "")
    section = ""
    clauses: list[Clause] = []
    current: dict | None = None

    def flush() -> None:
        nonlocal current
        if current and current["body"]:
            meta = current["meta"]
            clauses.append(Clause(
                id=f"{current['form']}:{current['number']}", form=current["form"], number=current["number"],
                title=current["title"], section=current["section"], text=" ".join(current["body"]).strip(),
                type=meta.get("type", "condition"), coverage=_split_list(meta.get("coverage")),
                modifies=_split_list(meta.get("modifies")), line=current["line"],
                form_title=current["form_title"],
                extra={k: v for k, v in meta.items() if k not in {"type", "coverage", "modifies"}},
            ))
        current = None

    while i < len(lines):
        raw = lines[i].strip()
        i += 1
        if not raw:
            continue
        if m := SECTION.match(raw):
            flush()
            section = m.group(1).strip()
            # An endorsement library declares a new form under each top-level heading.
            if i < len(lines) and (mm := META.match(lines[i].strip())):
                meta = _parse_meta(mm.group(1))
                if "form" in meta:
                    form, line = meta["form"], meta.get("line", line)
                    form_title = section.removeprefix(form).strip().title()
                    i += 1
            continue
        if m := HEADING.match(raw):
            flush()
            current = {"form": form, "number": m.group(1), "title": m.group(2).strip(), "section": section,
                       "line": line, "form_title": form_title, "meta": {}, "body": []}
            continue
        if current is None:
            continue
        if m := META.match(raw):
            current["meta"].update(_parse_meta(m.group(1)))
            continue
        current["body"].append(raw)
    flush()
    return clauses


def load_corpus(data_dir: Path) -> list[Clause]:
    clauses: list[Clause] = []
    for folder in ("policies", "guidelines"):
        for path in sorted((data_dir / folder).glob("*.md")):
            clauses.extend(parse_form(path))
    ids = [c.id for c in clauses]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate clause ids in corpus: {sorted(dupes)}")
    return clauses
