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
        density = next((float(f[1:]) for f in flag if f[0] == "d"), entry.grams_per_ml)
        result.append(StartingIngredient(name, entry, group, split(allergens), float(piece) if piece else None, density,
                                         "m" in flag, "p" in flag, "a" not in flag, split(aliases)))
    return result
