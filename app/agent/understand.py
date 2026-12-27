"""Deterministic reading of a user message.

Used in two places: to derive the hard limits that code enforces whichever brain is
running, and as the whole "brain" when no LLM is configured.
"""
import re
from dataclasses import dataclass, field

from ..guardrails import normalise_allergen

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10, "a couple of": 2, "ek": 1, "teen": 3, "char": 4, "paanch": 5}
CUISINES = {"chinese": "Chinese", "north indian": "North Indian", "south indian": "South Indian",
            "seafood": "Seafood", "street food": "Street Food", "healthy": "Healthy"}

_AFFIRM = re.compile(
    r"(yes|yes please|yep|yeah|y|ok yes|confirm|confirmed|place it|place (the )?order|yes,? place (it|the order)|"
    r"go ahead|yes,? go ahead|yes,? confirm( it)?|haan|haan ji|ha|haan,? order kar ?do)", re.I)
_DENY = re.compile(r"(no|no thanks|nope|cancel|don'?t|stop|not now|nahi|mat karo)", re.I)
_ALLERGEN_WORD = (r"(?:tree ?-?nuts?|shell ?-?fish|ground ?nuts?|peanuts?|nuts?|dairy|milk|lactose|gluten|wheat|"
                  r"soya?|eggs?|prawns?|crabs?|seafood|cashews?|almonds?|paneer)")
_LIST = rf"{_ALLERGEN_WORD}(?:\s*(?:,|and|or|&)\s*{_ALLERGEN_WORD})*"
_ALLERGY_PATTERNS = (
    rf"allerg(?:ic|y) to ({_LIST})", rf"\b({_LIST}) allerg(?:y|ies)",
    rf"\b(?:no|without|avoid|bina) ({_LIST})\b", rf"\b({_LIST})[ -](?:free\b|nahi\b)",
)
# Any sign that someone cannot eat something. Every allergen named in that sentence is then
# excluded: blocking one dish too many is a far smaller mistake than serving an allergen.
_CANNOT = re.compile(r"allerg|intoleran|sick|\breact|can(?:'|’)?t (?:have|eat|take)|cannot|do(?:n'|n’| no)t (?:eat|have|want)|"
                     r"\bavoid|\bwithout\b|\bbina\b|\bnahi\b|[ -]free\b")
_BUDGET = re.compile(
    r"(?:under|below|within|less than|max(?:imum)?|(?:no|not) more than|at most|budget(?: of| is)?|upto|up to)\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})"
    r"(?!\s*(?:min|minute))|(?:₹|rs\.?\s*)(\d{2,6})\s*(?:max|budget|or less)|(\d{2,6})\s*(?:se kam|ke under|ke andar)",
    re.I)
_ETA = re.compile(r"(\d{1,3})\s*(?:min(?:ute)?s?)\b", re.I)


@dataclass
class Limits:
    """Things the user said that code then enforces."""
    allergens: set[str] = field(default_factory=set)
    diet: str | None = None
    max_total: int | None = None
    max_eta: int | None = None


def limits(text: str) -> Limits:
    t = text.lower()
    out = Limits()
    for pattern in _ALLERGY_PATTERNS:
        for found in re.findall(pattern, t):
            for word in re.split(r"\s*(?:,|\band\b|\bor\b|&)\s*", found):
                out.allergens.update(normalise_allergen(word.replace("-", " ").replace("shell fish", "shellfish")))
    for sentence in re.split(r"[.;!?]", t):
        if _CANNOT.search(sentence):
            for word in re.findall(rf"\b{_ALLERGEN_WORD}\b", sentence):
                out.allergens.update(normalise_allergen(word))
    if re.search(r"\bjain\b", t):
        out.diet = "jain"
    elif re.search(r"\beggetarian\b", t):
        out.diet = "eggetarian"
    elif re.search(r"(?<!non)(?<!non-)(?<!non )\b(vegetarian|veg|vegan)\b", t) and not re.search(r"\bnon[ -]?veg", t):
        out.diet = "veg"
    if m := _BUDGET.search(t):
        out.max_total = int(next(g for g in m.groups() if g))
    if m := _ETA.search(t):
        out.max_eta = int(m.group(1))
    return out


def is_yes(text: str) -> bool:
    """Only a bare confirmation counts. "yes but make it two" is not one."""
    return bool(_AFFIRM.fullmatch(text.strip().rstrip(".! ")))


def is_no(text: str) -> bool:
    return bool(_DENY.fullmatch(text.strip().rstrip(".! ")))


def quantity(text: str) -> int | None:
    t = _ETA.sub(" ", _BUDGET.sub(" ", text.lower()))
    t = re.sub(r"spice house \d+|restaurant \d+|from [a-z ]+ \d+", " ", t)
    if m := re.search(r"\b([1-9]|[1-4]\d|50)\b", t):
        return int(m.group(1))
    for word, n in NUMBERS.items():
        if word == "one" and re.search(r"(less|more|the|another) (spicy )?one\b", t):
            continue
        if re.search(rf"\b{word}\b", t):
            return n
    if re.search(r"\bdo (plate|portion)", t):
        return 2
    return None


def cuisine(text: str) -> str | None:
    t = text.lower()
    return next((v for k, v in CUISINES.items() if k in t), None)


def category(text: str) -> str | None:
    t = text.lower()
    if re.search(r"\b(dessert|sweet|meetha)", t):
        return "dessert"
    if re.search(r"\blight\b", t):
        return "light"
    if re.search(r"\b(snack|chaat)\b", t):
        return "snack"
    if re.search(r"\b(lunch|dinner|meal|food|breakfast|khana|something (spicy|filling))\b", t):
        return "main"
    return None


def spice(text: str) -> tuple[int | None, int | None]:
    t = text.lower()
    if re.search(r"\b(not spicy|mild|no spice)\b", t):
        return None, 2
    if re.search(r"\b(spicy|teekha|tikha)\b", t):
        return 3, None
    return None, None


_STOP = {"veg", "jain", "non", "food", "the", "a", "an", "for", "with", "and", "please", "order", "get", "me",
         "want", "some", "something", "of", "in", "free", "light", "lunch", "dinner", "spicy", "house"}


def dish_query(text: str, dish_names: set[str]) -> str | None:
    """Longest run of the user's words that names a dish, e.g. "paneer biryani"."""
    t = text.lower()
    avoided = limits(text).allergens
    if avoided:  # "peanuts make me sick" is not a request for peanuts
        t = re.sub(rf"\b{_ALLERGEN_WORD}\b(?!\s+(?:fried|biryani|curry|butter|tikka|masala))",
                   lambda m: " . " if set(normalise_allergen(m.group(0))) & avoided else m.group(0), t)
    for pattern in _ALLERGY_PATTERNS:  # "no peanuts" is not a request for peanuts
        t = re.sub(pattern, " . ", t)
    for chunk_size in (4, 3, 2, 1):
        for chunk in re.split(r"[.,;!?]", t):
            words = [w[:-1] if w.endswith("s") and len(w) > 4 else w for w in re.findall(r"[a-z]+", chunk)]
            for i in range(len(words) - chunk_size + 1):
                gram = words[i:i + chunk_size]
                if gram[0] in _STOP or gram[-1] in _STOP:
                    continue
                phrase = " ".join(gram)
                if any(re.search(rf"\b{re.escape(phrase)}s?\b", name) for name in dish_names):
                    return phrase
    return None
