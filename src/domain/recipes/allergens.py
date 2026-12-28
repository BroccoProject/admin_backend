"""Allergens that words give away. The allergens of a recipe come from its ingredient list, so nothing may be named only in the steps."""
import re
from collections.abc import Iterable
from dataclasses import dataclass

from domain.recipes.amounts import plain
from domain.recipes.matching import SPELLINGS, Names, tokens
from domain.taxonomy import ALLERGENS

# Words that say for sure what is inside. A name with a word of the second group is something else: coconut milk has no milk.
ALLERGEN_WORDS = {
    "milk": (r"milk|buttermilk|butter|ghee|cream|cheese|yogh?urts?|parmesan|parmigiano|mozzarella|cheddar|feta|ricotta|mascarpone|gouda|brie|gruyere|halloumi|paneer|pecorino|provolone|camembert|gorgonzola|burrata|kefir|quark|whey"
             r"|custard|creme fraiche|half and half|ice cream", r"milk[- ]free|coconut|almond|oat|soy|rice|cashew|vegan|dairy[- ]free|plant|peanut|nut|cocoa|apple|beans?|lettuce|squash|tartar|shea|cookie"),
    "eggs": (r"eggs?|egg (?:yolk|white)s?|mayonnaise|mayo|aioli|meringue", r"vegan|egg[- ]free|replacer|roll|wrappers?|plant"),
    "gluten": (r"wheat|flour|bread|breadcrumbs?|panko|pasta|spaghetti|macaroni|penne|lasagn[ae]|couscous|bulgur|semolina|barley|rye|seitan|naan|pita|ciabatta|baguette|brioche|croutons?|farro|spelt"
               r"|crackers?|filo|phyllo|beer|noodles?|ramen|udon|orzo|oats?|bagels?|croissants?|breaded|soy sauce", r"rice|glass|shirataki|courgette|zucchini|squash|corn|almond|coconut|chickpea|gram|tapioca|potato|buckwheat|cassava|gluten[- ]free|lentil|quinoa|soy flour|ginger|root|non-alcoholic"),
    "fish": (r"(?:cat|sword|monk)?fish|pollock|snapper|sole|herring|sea bass|salmon|tuna|cod|anchov(?:y|ies)|trout|sardines?|mackerel|haddock|halibut|tilapia|worcestershire", r"fish[- ]free|vegan|shellfish|crayfish|vegetarian|tacos?"),
    "shellfish": (r"shrimps?|prawns?|crabs?|lobsters?|crayfish|langoustines?", r"vegan|apple|imitation"),
    "molluscs": (r"mussels?|clams?|oysters?|scallops?|squid|calamari|octopus", r"mushrooms?|vegan|vegetarian"),
    "soy": (r"soy|soya|tofu|edamame|tempeh|miso|tamari|teriyaki", r"soy[- ]free"),
    "nuts": (r"almonds?|walnuts?|cashews?|pecans?|hazelnuts?|pistachios?|macadamias?|marzipan|praline|nutella", r"nut[- ]free|extract|flavou?r"),
    "peanuts": (r"peanuts?|satay", r"peanut[- ]free"), "sesame": (r"sesame|tahini|hummus|za'?atar", r"sesame[- ]free"),
    "mustard": (r"mustard|dijon", r"greens"), "celery": (r"celery|celeriac", r"celery[- ]free"),
}
PATTERNS = {key: (re.compile(rf"\b(?:{words})\b"), re.compile(rf"\b(?:{other})\b")) for key, (words, other) in ALLERGEN_WORDS.items()}


def allergens_in(name: str) -> set[str]:
    """Allergens that the name of a food gives away. A person still confirms every new ingredient."""
    name = re.sub(r"\(.*?\)", " ", name.lower())
    return {key for key, (words, other) in PATTERNS.items() if words.search(name) and not other.search(name)}


# "Balls the size of a walnut", "until it looks like breadcrumbs" and "cream the sugar": nobody eats these.
NO_FOOD = re.compile(
    r"\b(?:(?:size|shape|texture|consistency|colou?r|thickness) of|thick(?:er)? (?:as|like|than)|resembl(?:es?|ing)|(?:looks?|looking|feels?) (?:a bit |almost |just )?like|similar to)\b[^,.;!]*"
    r"|\b[a-z]+[- ](?:sized?|shaped)\b(?! of\b)|\b(?:plastic|cling|saran|foil) ?(?:wrap|film)\b|\bas wraps\b|\bwrap(?= (?:it|them|the|each|in|up|around|tightly|with)\b)|\bcream(?= (?:the|together|until)\b)|\bwithout (?:any )?[a-z]+")
# What a dish is called after it was made. Its allergens come from what it was made of. A nut is never made.
MADE = set("bread pasta noodle lasagne naan bagel cracker brioche baguette croissant hummus custard mayonnaise aioli meringue pesto tortilla cheesecake".split())
# The words directly before a food belong to its name. "Almond and flour" are two foods.
BEFORE = re.compile(r"(?:(?!(?:and|or|with|the|a|an|of|in|to|into|over|on|more|some|your|then|add|plus)\b)[\w']+[ -]){0,2}$")
AFTER = re.compile(r"[ -][\w']+")


@dataclass(frozen=True)
class NamedFood:
    """A food in a text with allergens that the ingredient list does not have."""
    words: str
    allergens: tuple[str, ...]
    key: object = None  # Our ingredient, if we have it.


def unlisted(text: str, listed: Iterable[str], allergens: set[str], library: Names, dish: str = "") -> list[NamedFood]:
    """Foods of a text that bring an allergen into the recipe although it does not say so.
    "listed" are the names of its ingredients, "allergens" what these contain, and "library" knows all our ingredients.
    With rice noodles on the list "the noodles" are these. But peanuts are not "peanut oil", so the last word has to be the same."""
    text = NO_FOOD.sub(lambda m: " " * len(m[0]), plain(text))
    ours = [(set(words), words[-1]) for name in listed if (words := _words(name))]
    made = {_words(re.split(r"\s+with\s+", dish, flags=re.I)[0])[-1:]} if dish else set()

    def new(start: int, end: int, name: tuple[str, ...], contains: Iterable[str]) -> tuple[str, ...]:
        if any(set(name) <= words and name[-1] == last for words, last in ours) or name in made and name[-1] in MADE:
            return ()
        whole = BEFORE.search(text[:start])[0] + text[start:end] + (m[0] if (m := AFTER.match(text, end)) else "")
        return tuple(a for a in contains if a not in allergens and not (a in PATTERNS and PATTERNS[a][1].search(whole) and not PATTERNS[a][1].search(text[start:end])))

    found: dict[tuple[str, ...], NamedFood] = {}
    taken = []
    for food, name, start, end in library.places(text):
        taken.append((start, end))
        if extra := new(start, end, _words(text[start:end]), food.allergens):
            found.setdefault(name, NamedFood(text[start:end], extra, food))
    for allergen, (pattern, _) in PATTERNS.items():  # Also what no recipe had before, so our list does not know it.
        for m in pattern.finditer(text):
            if not any(start < m.end() and m.start() < end for start, end in taken) and (extra := new(m.start(), m.end(), _words(m[0]), [allergen])):
                old = found.get(name := tokens(m[0]))
                found[name] = NamedFood(m[0], (*old.allergens, *extra) if old else extra)
    return list(found.values())


def _words(name: str) -> tuple[str, ...]:
    return tuple(SPELLINGS.get(w, w) for w in tokens(name))


def names_of(allergens: Iterable[str]) -> str:
    return ", ".join(ALLERGENS.get(a, a).lower() for a in allergens)
