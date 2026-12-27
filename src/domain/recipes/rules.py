"""Everything the panel calculates about a recipe. No AI and no database, only code."""
import re
from dataclasses import dataclass, field

from domain.recipes.card_amounts import Food as Measured, convert
from domain.recipes.units import to_grams
from domain.taxonomy import ALLERGENS, METHODS, OCCASIONS, OPTIONS

HIGH_PROTEIN_GRAMS = 30
HIGH_PROTEIN_SHARE = 0.20  # of the energy, so a huge fatty meal does not count
FEW_INGREDIENTS = 6
# These may be listed without an amount ("salt to taste").
WITHOUT_AMOUNT = {"spice", "fat"}
# So may a lemon wedge next to the plate. It is too little to count.
ON_THE_SIDE = re.compile(r"\b(to serve|for serving|garnish|optional|to taste|for (?:mopping|dipping|drizzling|sprinkling))\b", re.I)

PROTEIN_NAMES = {
    "poultry": [("turkey", "turkey"), ("", "chicken")],
    "meat": [("lamb", "lamb"), ("beef", "beef"), ("steak", "beef"), ("", "pork")],
    "pulse": [("tofu", "tofu"), ("tempeh", "tofu"), ("", "pulses")],
    "fish": [("", "fish")], "seafood": [("", "seafood")], "egg": [("", "eggs")], "dairy": [("", "dairy")], "nut_seed": [("", "nuts")],
}


@dataclass
class Food:
    """One line of the ingredient list, together with what is known about the ingredient."""
    name: str
    amount: float | None = None
    unit: str | None = None
    prep_note: str | None = None
    kcal: float | None = None
    protein_g: float | None = None
    carbs_g: float | None = None
    fat_g: float | None = None
    grams_per_piece: float | None = None
    grams_per_ml: float | None = None
    food_group: str | None = None
    allergens: list[str] = field(default_factory=list)
    contains_meat: bool = False
    is_pantry: bool = False
    confirmed: bool = False

    @property
    def grams(self) -> float | None:
        if self.amount is None:
            return 0 if self.is_pantry or self.food_group in WITHOUT_AMOUNT or ON_THE_SIDE.search(self.prep_note or "") else None
        return to_grams(float(self.amount), self.unit, self.grams_per_piece, self.grams_per_ml)

    @property
    def has_values(self) -> bool:
        return None not in (self.kcal, self.protein_g, self.carbs_g, self.fat_g)


@dataclass
class Calculated:
    kcal: int | None
    protein_g: int | None
    carbs_g: int | None
    fat_g: int | None
    options: list[str]
    allergens: list[str]
    main_protein: str
    problems: list[str]


def main_protein(foods: list[Food]) -> str:
    """The kind of food that brings the most protein."""
    totals: dict[str, float] = {}
    for food in foods:
        for word, kind in PROTEIN_NAMES.get(food.food_group or "", []):
            if word in food.name.lower():
                totals[kind] = totals.get(kind, 0) + (food.grams or 0) * float(food.protein_g or 0)
                break
    return max(totals, key=lambda kind: totals[kind]) if totals and max(totals.values()) else "other"


def calculate(foods: list[Food], servings: int | None, minutes: int | None, methods: list[str], occasions: list[str]) -> Calculated:
    problems = []
    for food in foods:
        if food.grams is None:
            what = "has no amount" if food.amount is None else f"has no weight for {food.unit or 'piece'}"
            problems.append(f"{food.name} {what}")
        elif not food.has_values:
            problems.append(f"{food.name} has no nutrition values")
    if not foods:
        problems.append("There are no ingredients")
    if not servings:
        problems.append("The number of portions is missing")

    values: dict[str, int | None] = dict.fromkeys(("kcal", "protein_g", "carbs_g", "fat_g"))
    if not problems:
        for key in values:
            values[key] = round(sum(food.grams * float(getattr(food, key)) / 100 for food in foods) / servings)

    protein, kcal = values["protein_g"], values["kcal"]
    fits = {
        "under_20": bool(minutes) and minutes <= 20,
        "under_30": bool(minutes) and minutes <= 30,
        "few_ingredients": 0 < sum(not food.is_pantry and "optional" not in (food.prep_note or "") for food in foods) <= FEW_INGREDIENTS,
        "high_protein": bool(kcal) and protein >= HIGH_PROTEIN_GRAMS and protein * 4 >= kcal * HIGH_PROTEIN_SHARE,
        "meat_free": bool(foods) and not any(food.contains_meat for food in foods),
        **{key: key in methods for key in METHODS},
        **{key: key in occasions for key in OCCASIONS},
    }
    return Calculated(
        **values, options=[key for key in OPTIONS if fits[key]],
        allergens=sorted({a for food in foods for a in food.allergens}), main_protein=main_protein(foods), problems=problems,
    )


def contains(allergens: list[str]) -> str:
    return f"contains {', '.join(ALLERGENS.get(a, a).lower() for a in allergens)}" if allergens else "no allergens"


def overused(recipe) -> list[str]:
    """Ingredients of which the cards together need more than the list has. A little more can come from rounding."""
    listed, found = {line.ingredient_id: line for line in recipe.ingredients}, []
    for key, line in listed.items():
        food = Measured([], *(float(value or 0) or None for value in (line.ingredient.grams_per_piece, line.ingredient.grams_per_ml)))
        parts = [(float(row.amount), row.unit) for step in recipe.steps for row in step.ingredients if row.ingredient_id == key and row.amount and row.unit]
        used = [convert(part, line.unit, food) for part in parts] if line.amount and line.unit else []
        if used and None not in used and sum(used) > 1.06 * float(line.amount):
            found.append(f"The steps use {sum(used):g} {line.unit} {line.ingredient.name}, but the list has {float(line.amount):g} {line.unit}")
    return found


def publish_checks(recipe, foods: list[Food], problems: list[str], used: set[str]) -> list[dict]:
    """What has to be right before people see the recipe. "used" holds the names of ingredients that a step mentions."""
    unconfirmed = [f"{f.name} ({float(f.kcal):.0f} kcal and {float(f.protein_g):.0f} g protein in 100 g, {contains(f.allergens)})" if f.has_values else f.name
                   for f in foods if not f.confirmed]
    unused = [f.name for f in foods if f.name not in used]
    own_photo = (recipe.image_url or "").startswith("/media/") and not recipe.image_source_url
    empty_steps = [str(i) for i, s in enumerate(recipe.steps, 1) if not (s.title and s.instruction)]
    missing = [name for name, value in (
        ("name", recipe.title), ("description", recipe.description), ("time", recipe.duration_minutes), ("portions", recipe.servings),
        ("difficulty", recipe.difficulty_level), ("kind of meal", recipe.meal_type), ("a skill", recipe.skills),
    ) if not value]
    checks = [
        ("details", "All details are filled in", f"Missing: {', '.join(missing)}" if missing else ""),
        ("steps", "At least 2 steps, each with a title and text",
         f"Step {', '.join(empty_steps)} is not finished" if empty_steps else "" if len(recipe.steps) > 1 else "There are too few steps"),
        ("nutrition", "Nutrition can be calculated", "; ".join(problems)),
        ("confirmed", "All ingredients are confirmed", f"Not confirmed: {', '.join(unconfirmed)}" if unconfirmed else ""),
        ("used", "Every ingredient is used in a step", f"Not used: {', '.join(unused)}" if unused else ""),
        ("amounts", "The steps use no more than the list has", "; ".join(overused(recipe))),
        ("photo", "There is a thumbnail with its source",
         "No thumbnail" if not recipe.image_url else "" if own_photo or (recipe.image_credit and recipe.image_license) else
         "The thumbnail needs a credit and a licence"),
        ("base", "The base recipe is known", "" if recipe.source_url or recipe.origin == "own" else "No link to the base recipe"),
    ]
    return [{"key": key, "text": text, "ok": not problem, "problem": problem} for key, text, problem in checks]
