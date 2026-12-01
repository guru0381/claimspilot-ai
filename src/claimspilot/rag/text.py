"""Tokenisation and the claim-language -> policy-language lexicon."""
from __future__ import annotations

import re

WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")

STOPWORDS = frozenset("""
a an and are as at be been but by for from had has have he her his i if in into is it its
of on or our she so than that the their them then there these they this to was we were which
while who will with would you your not no any all also such may can do does did being other
""".split())

# How people describe a loss vs. how a form words it. Used to expand queries in offline
# mode; with a model provider the same job is done by the `policy_language_query` field
# the model writes during fact extraction. Kept deliberately small and auditable.
LEXICON: dict[str, str] = {
    "deer": "contact with bird or animal",
    "elk": "contact with bird or animal",
    "rideshare": "transportation network platform public or livery conveyance",
    "ride-hailing": "transportation network platform public or livery conveyance",
    "fare": "passenger transportation network platform",
    "rider": "passenger transportation network platform",
    "courier": "deliver food parcels goods for a fee livery conveyance",
    "drop-off": "deliver food parcels goods for a fee",
    "lapping": "racing facility track days timed laps high-performance driving",
    "raceway": "facility designed for racing speed contest",
    "tremor": "earthquake earth movement land shock waves",
    "seismic": "earthquake earth movement",
    "crested": "flood overflow of a body of water surface water",
    "river": "flood overflow of a body of water surface water",
    "wastewater": "water backs up through sewers or drains",
    "surcharged": "water backs up through sewers or drains",
    "sump": "sump pump overflow discharged water backup",
    "dripping": "constant or repeated seepage or leakage",
    "drip": "constant or repeated seepage or leakage over a period",
    "fungal": "mold fungus wet rot",
    "blackened": "mold fungus wet rot deterioration",
    "burglar": "theft attempted theft",
    "stolen": "theft larceny",
    "taken": "theft larceny",
    "missing": "mysterious disappearance misplacement",
    "gusts": "windstorm hail",
    "winds": "windstorm",
    "bolt": "lightning artificially generated electrical current",
    "spike": "sudden accidental damage artificially generated electrical current",
    "seized": "mechanical breakdown failure lack of lubricant",
    "locked": "mechanical breakdown failure",
    "oil": "lack of lubricant mechanical breakdown wear and tear",
    "aftermarket": "custom furnishings or equipment not installed by manufacturer",
    "subwoofer": "custom equipment audio video systems",
    "cabin": "vacant unoccupied dwelling",
    "furnace": "maintain heat in the building freezing",
    "split": "freezing discharge leakage plumbing",
    "flashing": "faulty inadequate defective workmanship construction materials",
    "roofer": "faulty workmanship repair construction",
    "cancellation": "cancel non-payment of premium policy period",
    "border": "policy territory Mexico",
    "bit": "bodily injury animal owned by insured medical expenses",
    "children": "home day care services compensation",
    "weekly": "home day care services monetary compensation",
    "hotel": "loss of use increase in living expenses not fit to live in",
    "oak": "falling trees objects windstorm debris removal fallen tree",
    "shed": "other structures detached fence",
    "fence": "other structures detached fence",
    "itemised": "scheduled items described in the schedule",
    "ring": "jewelry watches precious stones special limits theft",
    "son": "family member excluded driver",
    "rental": "rental reimbursement substitute vehicle",
    "fob": "theft stolen notify police",
}


def _stem(token: str) -> str:
    """Light suffix stripping so that pipe/pipes, damage/damaged, stop/stopped share a term.
    Deliberately simple and deterministic; it only has to be consistent between query and corpus."""
    t = token
    if len(t) <= 3:
        return t
    if t.endswith("ies") and len(t) > 4:
        t = t[:-3] + "y"
    elif t.endswith(("sses", "shes", "ches", "xes", "zes")):
        t = t[:-2]
    elif t.endswith("s") and not t.endswith(("ss", "us", "is")):
        t = t[:-1]
    for suffix in ("ing", "ed"):
        if t.endswith(suffix) and len(t) - len(suffix) >= 3:
            t = t[: -len(suffix)]
            if len(t) > 3 and t[-1] == t[-2] and t[-1] not in "lsz":
                t = t[:-1]
            break
    if len(t) > 3 and t.endswith("e"):
        t = t[:-1]
    if len(t) > 3 and t.endswith("y"):
        t = t[:-1] + "i"
    return t


def tokenize(text: str) -> list[str]:
    return [_stem(t) for t in WORD.findall(text.lower()) if t not in STOPWORDS and len(t) > 1]


def expand_query(text: str) -> str:
    """Append policy-form vocabulary for any lexicon term present in the text."""
    lowered = text.lower()
    additions = [phrase for term, phrase in LEXICON.items() if re.search(rf"\b{re.escape(term)}", lowered)]
    return text if not additions else f"{text} {' '.join(additions)}"


def split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.;:])\s+(?=[A-Z(\"$])", text.strip())
    return [p.strip() for p in parts if p.strip()]
