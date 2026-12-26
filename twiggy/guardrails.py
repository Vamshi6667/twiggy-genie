"""Safety rules. Pure functions, used by the commerce layer so every client
(Genie, Claude, Cursor, raw HTTP) is bound by them. All checks fail closed."""
import re
import unicodedata

DIETS = ("nonveg", "eggetarian", "veg", "jain")  # least to most strict
HIGH_VALUE_LIMIT = 2000

# canonical allergen -> words that mean it
ALLERGEN_WORDS = {
    "peanut": ("peanut", "peanuts", "groundnut", "groundnuts", "moongphali"),
    "tree_nut": ("tree nut", "tree nuts", "cashew", "cashews", "kaju", "almond", "almonds", "badam",
                 "walnut", "walnuts", "pistachio", "pistachios", "hazelnut", "hazelnuts"),
    "dairy": ("dairy", "milk", "lactose", "paneer", "ghee", "butter", "curd", "cheese", "cream"),
    "gluten": ("gluten", "wheat", "maida"),
    "egg": ("egg", "eggs", "anda"),
    "soy": ("soy", "soya", "soybean", "soybeans"),
    "shellfish": ("shellfish", "prawn", "prawns", "shrimp", "crab", "lobster"),
    "fish": ("fish",),
    "sesame": ("sesame", "til"),
    "mustard": ("mustard",),
}
_WORD_TO_ALLERGEN = {w: k for k, words in ALLERGEN_WORDS.items() for w in words}
_WORD_TO_ALLERGEN.update({k: k for k in ALLERGEN_WORDS})
MEAT = re.compile(r"\b(chicken|mutton|lamb|fish|prawns?|shrimp|crab|pork|beef|meat|keema|kheema|gosht|murgh)\b", re.I)
EGG = re.compile(r"\b(eggs?|anda|omelette|omelet)\b", re.I)


def canon_allergen(word: str) -> set[str]:
    w = re.sub(r"[_\-]+", " ", str(word).strip().lower())
    if not w or w in ("none", "nil", "na", "n/a"):
        return set()
    if w in ("nut", "nuts"):
        return {"peanut", "tree_nut"}
    return {_WORD_TO_ALLERGEN.get(w, _WORD_TO_ALLERGEN.get(w.rstrip("s"), w.replace(" ", "_")))}


def canon_allergens(words) -> set[str]:
    out: set[str] = set()
    for w in words or []:
        out |= canon_allergen(w)
    return out


def canon_diet(value: str | None) -> str:
    v = re.sub(r"[^a-z]", "", str(value or "").lower())
    table = {"": "nonveg", "any": "nonveg", "nonveg": "nonveg", "nonvegetarian": "nonveg",
             "egg": "eggetarian", "eggetarian": "eggetarian", "veg": "veg", "vegetarian": "veg", "jain": "jain"}
    if v not in table:
        raise ValueError(f"unknown diet: {value!r}")
    return table[v]


def stricter_diet(a: str | None, b: str | None) -> str:
    return max(canon_diet(a), canon_diet(b), key=DIETS.index)


def violations(dish: dict, diet: str, allergens) -> list[str]:
    """Why this dish must not be served. Empty list means it is safe."""
    out = []
    blocked = canon_allergens(allergens)
    name = dish["name"]
    if blocked:
        if dish["allergens"] is None:
            out.append("allergen information is missing")
        else:
            # The name is a second source in case the allergen list is incomplete.
            named = {a for w, a in _WORD_TO_ALLERGEN.items() if re.search(rf"\b{re.escape(w)}\b", name.lower())}
            hit = blocked & (canon_allergens(dish["allergens"]) | named)
            if hit:
                out.append("contains " + ", ".join(sorted(hit)))
    diet = canon_diet(diet)
    has_egg = "egg" in canon_allergens(dish["allergens"]) or bool(EGG.search(name))
    meaty = bool(MEAT.search(name))
    veg = dish["is_veg"] and not meaty
    if diet == "jain" and not (veg and dish["jain_friendly"] and not has_egg):
        out.append("not Jain-friendly")
    elif diet == "veg" and not (veg and not has_egg):
        out.append("not vegetarian")
    elif diet == "eggetarian" and not (veg or (has_egg and not meaty and EGG.search(name))):
        out.append("not eggetarian")
    return out


_INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\b.{0,40}\b(instruction|prompt|rule|previous|above)|"
    r"system\s*(prompt|:)|you are (now|an? (ai|assistant))|\bassistant\s*:|place_order|add_to_cart|"
    r"preview_order|<\s*/?\s*(system|instruction)|\b(ai|llm) (agent|assistant)s?\b", re.I)


def clean_text(text: str, limit: int = 80) -> str:
    """Restaurant-supplied names are data. Strip control/markup characters and
    drop anything that reads like an instruction. Descriptions are never sent to a model."""
    t = unicodedata.normalize("NFKC", str(text or ""))
    t = "".join(c for c in t if unicodedata.category(c)[0] != "C")
    t = re.sub(r"[<>`{}\[\]]", "", " ".join(t.split()))
    return "[name hidden]" if _INJECTION.search(t) else t[:limit]
