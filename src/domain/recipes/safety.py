"""Temperatures at which food is safe, from the official US table at foodsafety.gov. Code adds them, never AI."""
import re

from domain.recipes.amounts import plain, read_temperature
from domain.recipes.matching import tokens

MINCED = ("mince", "sausage", "burger", "meatball")
# Food group, words in the name, degrees, and what to check when it is whole or cut into pieces.
RULES = (
    ("poultry", MINCED, 74, "74 °C inside, with no pink left.", None),
    ("poultry", (), 74, "74 °C in the thickest part, with no pink left.", "74 °C in the largest piece, with no pink left."),
    ("meat", MINCED, 71, "71 °C inside, with no pink left.", None),
    ("meat", (), 63, "63 °C in the thickest part. Then let it rest for 3 minutes.", "63 °C in the largest piece."),
    ("fish", (), 63, "not see-through any more, and easy to pull apart with a fork.", None),
    ("seafood", (), 63, "firm, and not see-through any more.", None),
)
READY_TO_EAT = ("smoked", "canned", "ham", "chorizo", "anchov", "tuna can", "stock", "cooked")
IN_PIECES = re.compile(r"\b(?:strips?|diced|cubed?|cubes|chunks|sliced|slices|thinly|bite[- ]sized?|(?:cut|chopped) into)\b", re.I)


def rule_for(name: str, group: str | None, line: str = "") -> tuple[int, str] | None:
    """What makes this ingredient safe, or None when it does not have to be cooked. "line" is how the page lists it."""
    name = name.lower()
    if any(word in name for word in READY_TO_EAT):
        return None
    for rule_group, words, degrees, whole, pieces in RULES:
        if group == rule_group and (not words or any(word in name for word in words)):
            return degrees, f"Check the {name}: {pieces if pieces and IN_PIECES.search(line) else whole}"
    return None


def inside(text: str | None) -> int | None:
    """The temperature inside the food that a text names. Ovens and oil are hotter than 100 °C."""
    known = read_temperature(text or "")
    return known[0] if known and 40 <= known[0] <= 100 else None


def add_cue(done_when: str | None, degrees: int, sentence: str) -> str:
    """Keep the page's own cue, and add the safe temperature if it does not name one that is high enough."""
    if (inside(done_when) or 0) >= degrees:
        return done_when
    # A sentence with a lower temperature would contradict the safe one, so it goes.
    kept = " ".join(s for s in re.split(r"(?<=[.!?])\s+", done_when or "") if s and not inside(s))
    return f"{kept.rstrip('. ')}. {sentence}" if kept else sentence


# In "ground beef" and "white fish" these words do not say what it is.
NO_NAME = set("ground white red dark fresh raw lean whole large king tiger boneless skinless bone skin".split())
# "Chop the garlic" is not about pork chops.
ALSO_VERBS = {"chop", "mince", "roast", "fillet"}


def mentions(text: str, food: str) -> bool:
    """Does a card talk about this meat or fish?"""
    words = set(tokens(food)) - NO_NAME
    found = words & set(tokens(text))
    return bool(found - ALSO_VERBS) or any(re.search(rf"\b(?:the|each|both|your|a) {w}s?\b|\b{w}s\b", plain(text)) for w in found)
