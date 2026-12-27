"""The free US food database, reduced to what the panel needs. It comes with the code, so no key is needed."""
import csv
import gzip
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent.parent.parent / "data"


PREPARED = {"cooked", "breaded", "heated", "roasted", "deli", "dry", "imitation", "frozen", "sweetened", "canned", "rotisserie", "fried"}


@dataclass(frozen=True)
class FoodEntry:
    fdc_id: int
    name: str
    kcal: float
    protein: float
    carbs: float
    fat: float
    grams_per_ml: float | None


def words(text: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())}


@lru_cache
def all_foods() -> dict[str, FoodEntry]:
    with gzip.open(DATA / "foods.csv.gz", "rt", encoding="utf-8", newline="") as file:
        return {r["name"]: FoodEntry(int(r["fdc_id"]), r["name"], *(float(r[k]) for k in ("kcal", "protein", "carbs", "fat")),
                                     float(r["grams_per_ml"]) if r["grams_per_ml"] else None) for r in csv.DictReader(file)}


@lru_cache
def _index() -> list[tuple[FoodEntry, set[str], set[str]]]:
    return [(food, words(food.name), words(food.name.split(",")[0])) for food in all_foods().values()]


def search_foods(text: str, limit: int = 12) -> list[FoodEntry]:
    """Entries with the most matching words first. Raw and plain entries win, because recipes list raw food."""
    wanted = words(text)

    def score(entry: tuple[FoodEntry, set[str], set[str]]) -> float:
        _, name, first = entry
        found = len(wanted & name)
        if not found:
            return 0
        prepared = len(name & PREPARED - wanted)
        return found * 10 + len(wanted & first) * 3 + (6 if "raw" in name else 0) - prepared * 5 - len(name - wanted) * 0.4

    ranked = sorted(((score(e), e[0]) for e in _index()), key=lambda s: -s[0])
    return [food for points, food in ranked[:limit] if points > 0]


# Grams in a millilitre when the food database does not say it. Only an estimate, for recipes that measure in cups and spoons.
DENSITY = {"meat": 0.6, "poultry": 0.6, "fish": 0.6, "seafood": 0.6, "egg": 1, "dairy": 0.5, "grain": 0.6, "pulse": 0.75, "vegetable": 0.6,
           "fruit": 0.65, "nut_seed": 0.6, "fat": 0.92, "spice": 0.45, "condiment": 1.1, "sweet": 0.85, "liquid": 1, "other": 0.6}


def usual_density(name: str, group: str | None) -> float | None:
    for word, grams in (("yogurt", 1.03), ("pasta", 0.4), ("spaghetti", 0.4), ("noodle", 0.4), ("bread", 0.2), ("bun", 0.2), ("naan", 0.2)):
        if word in name:
            return grams
    return DENSITY.get(group or "")


# Words that say for sure what is inside. A name with a word of the second group is something else: coconut milk has no milk.
ALLERGEN_WORDS = {
    "milk": (r"milk|buttermilk|butter|ghee|cream|cheese|yogh?urts?|parmesan|parmigiano|mozzarella|cheddar|feta|ricotta|mascarpone|gouda|brie|gruyere|halloumi|paneer|pecorino|provolone|camembert|gorgonzola|burrata|kefir|quark|whey"
             r"|custard|creme fraiche|half and half|ice cream", r"coconut|almond|oat|soy|rice|cashew|vegan|dairy[- ]free|plant|peanut|nut|cocoa|apple|beans?|lettuce|squash|tartar|shea|cookie"),
    "eggs": (r"eggs?|egg (?:yolk|white)s?|mayonnaise|mayo|aioli|meringue", r"vegan|egg[- ]free|replacer|roll|wrappers?|plant"),
    "gluten": (r"wheat|flour|bread|breadcrumbs?|panko|pasta|spaghetti|macaroni|penne|lasagn[ae]|couscous|bulgur|semolina|barley|rye|seitan|naan|pita|ciabatta|baguette|brioche|croutons?|farro|spelt"
               r"|crackers?|filo|phyllo|beer|noodles?|ramen|udon|orzo|oats?|bagels?|croissants?|breaded|soy sauce", r"rice|glass|shirataki|courgette|zucchini|squash|corn|almond|coconut|chickpea|gram|tapioca|potato|buckwheat|cassava|gluten[- ]free|lentil|quinoa|soy flour|ginger|root|non-alcoholic"),
    "fish": (r"(?:cat|sword|monk)?fish|pollock|snapper|sole|herring|sea bass|salmon|tuna|cod|anchov(?:y|ies)|trout|sardines?|mackerel|haddock|halibut|tilapia|worcestershire", r"vegan|shellfish|crayfish|vegetarian|tacos?"),
    "shellfish": (r"shrimps?|prawns?|crabs?|lobsters?|crayfish|langoustines?", r"vegan|apple|imitation"),
    "molluscs": (r"mussels?|clams?|oysters?|scallops?|squid|calamari|octopus", r"mushrooms?|vegan|vegetarian"),
    "soy": (r"soy|soya|tofu|edamame|tempeh|miso|tamari|teriyaki", r"soy[- ]free"),
    "nuts": (r"almonds?|walnuts?|cashews?|pecans?|hazelnuts?|pistachios?|macadamias?|marzipan|praline|nutella", r"extract|flavou?r"),
    "peanuts": (r"peanuts?|satay", r"peanut[- ]free"), "sesame": (r"sesame|tahini|hummus|za'?atar", r"sesame[- ]free"),
    "mustard": (r"mustard|dijon", r"greens"), "celery": (r"celery|celeriac", r"celery[- ]free"),
}


def allergens_in(name: str) -> set[str]:
    """Allergens that the name of a food gives away. A person still confirms every new ingredient."""
    name = re.sub(r"\(.*?\)", " ", name.lower())
    return {key for key, (words, other) in ALLERGEN_WORDS.items() if re.search(rf"\b(?:{words})\b", name) and not re.search(rf"\b(?:{other})\b", name)}


@dataclass(frozen=True)
class StartingIngredient:
    name: str
    food: FoodEntry
    group: str
    allergens: list[str]
    grams_per_piece: float | None
    grams_per_ml: float | None
    contains_meat: bool
    is_pantry: bool
    exact: bool
    aliases: list[str]


@lru_cache
def starting_ingredients() -> list[StartingIngredient]:
    def split(text: str) -> list[str]:
        return [part.strip() for part in text.split(",") if part.strip()]

    result = []
    for line in (DATA / "ingredients.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, food, group, allergens, piece, flags, aliases = (part.strip() for part in line.split("|"))
        entry, flag = all_foods()[food], flags.split()
        density = next((float(f[1:]) for f in flag if f[0] == "d"), entry.grams_per_ml) or usual_density(name, group)
        result.append(StartingIngredient(name, entry, group, split(allergens), float(piece) if piece else None, density,
                                         "m" in flag, "p" in flag, "a" not in flag, split(aliases)))
    return result
