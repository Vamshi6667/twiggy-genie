"""Read hard limits out of the user's own words, so they are enforced even if the model forgets.
Only ever tightens diet and allergens. Phrase matching, not full language understanding."""
import re

from twiggy import guardrails as g

_NUM = r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*)"
_YES = re.compile(
    r"(yes|y|yep|yeah|yes please|yes,? (place|order) (it|the order)|confirm|confirmed|place (it|the order)|"
    r"go ahead|ok(ay)? (place|order) (it|the order)|haan|ha|haan ji|haan,? kar do|order kar do)[\s.!]*", re.I)
_NO = re.compile(r"(no|nope|nah|cancel|stop|don'?t|nahi)[\s.!]*", re.I)


def is_yes(text: str) -> bool:
    return bool(_YES.fullmatch(text.strip()))


def is_no(text: str) -> bool:
    return bool(_NO.fullmatch(text.strip()))


def extract(text: str) -> dict:
    t = text.lower()
    out: dict = {}
    if re.search(r"\bjain\b", t):
        out["diet"] = "jain"
    elif re.search(r"\b(vegetarian|i'?m veg|i am veg|pure veg|veg only|only veg)\b", t):
        out["diet"] = "veg"
    elif re.search(r"\beggetarian\b", t):
        out["diet"] = "eggetarian"
    blocked: set[str] = set()
    words = "|".join(sorted((re.escape(w) for ws in g.ALLERGEN_WORDS.values() for w in ws), key=len, reverse=True))
    words = f"(?:{words}|nuts?)"
    listed = rf"{words}(?:(?:\s*,\s*|\s+(?:and|or|nor)\s+(?:no\s+)?){words})*"
    for m in re.finditer(rf"\b(?:no|without|avoid|allergic to|allergy to)\s+({listed})\b|\b({words})[\s-]+(?:free|allergy)\b|"
                         rf"\b({words})\s+(?:nahi|mat)\b", t):
        for w in re.findall(words, next(x for x in m.groups() if x)):
            blocked |= g.canon_allergen(w)
    if blocked:
        out["exclude_allergens"] = sorted(blocked)
    m = re.search(rf"\b(?:under|below|less than|within|max(?:imum)?|budget(?: of| is)?)\s+{_NUM}(?!\s*(?:min|hour|km|\d))", t) \
        or re.search(rf"{_NUM}\s*(?:ke andar|se kam|tak)\b", t)
    if m:
        out["max_total"] = int(m.group(1).replace(",", ""))
    m = re.search(r"\b(?:in|within|under|less than)\s+(\d+)\s*min", t) or re.search(r"\b(\d+)\s*min(?:ute)?s?\s*(?:mein|me|max)\b", t)
    if m:
        out["max_eta_mins"] = int(m.group(1))
    return out
