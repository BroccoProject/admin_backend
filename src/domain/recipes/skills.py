"""Which skills a dish trains. AI names them, and code fills the gap, so no recipe ever waits for a skill."""
import re

from domain.taxonomy import SKILLS

MOST = 3
# The clearest signs first. A name such as "Lentil soup" counts before the words in the steps.
SIGNS = {key: re.compile(rf"\b(?:{words})", re.I) for key, words in {
    "stir_frying": r"stir[- ]?fr|wok\b|fried rice",
    "soups": r"soup|stew|chill?i\b(?! (?:powder|flakes|sauce|oil|pepper))|curry\b(?! (?:powder|paste))|brais",
    "eggs": r"omelett?e|frittata|scrambl|poach|fried egg|boiled egg|boil the eggs|shakshuka",
    "searing": r"sear|brown the|pan[- ]?fr|fry\b|skillet|fritter|steak",
    "baking": r"batter|dough|cake|pancake|cookie|muffin|bread\b|brownie|crepe|pie\b",
    "roasting": r"roast(?!ed)|oven|bake|air[- ]?fr|grill|broil",
    "grains": r"pasta|spaghetti|noodle|cook the rice|risotto|oats|oatmeal|porridge|couscous|quinoa",
    "sauces": r"gravy|sauce until|reduce|thicken|whisk the sauce",
    "knife_work": r"chop|slice|dice\b|mince\b|cut the|cut into",
    "seasoning": r"dressing|marinat|marinade|season|toss|spice",
}.items()}


def skills_of(chosen: list[str], title: str, meal_type: str | None, methods: list[str], steps: str) -> list[str]:
    """The chosen skills, or up to two that the recipe shows. Air fryer dishes always train the skill that is named after it."""
    skills = list(chosen)
    if "air_fryer" in methods and "roasting" not in skills:
        skills.insert(0, "roasting")
    if not skills and meal_type == "dessert":
        skills = ["baking"]
    if not skills:
        found = [key for text in (title, steps) for key, sign in SIGNS.items() if sign.search(text)]
        skills = list(dict.fromkeys(found))[:2] or ["seasoning"]
    return [key for key in SKILLS if key in skills[:MOST]]
