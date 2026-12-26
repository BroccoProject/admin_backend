"""Every list of allowed values, in one place. The panel gets them from GET /taxonomy."""

OPTION_GROUPS = {
    "Time and effort": {
        "under_20": "Under 20 min",
        "under_30": "Under 30 min",
        "few_ingredients": "Few ingredients",
        "one_pan": "One pan",
        "air_fryer": "Air fryer",
        "no_cook": "No cook",
    },
    "Nutrition": {"high_protein": "High protein", "meat_free": "Meat-free"},
    "Occasions": {
        "date_night": "Date night",
        "friends_over": "Friends over",
        "comfort_food": "Comfort food",
        "something_sweet": "Something sweet",
    },
}
OPTIONS = {key: name for group in OPTION_GROUPS.values() for key, name in group.items()}

# People choose these two. All other options are calculated.
METHODS = {key: OPTIONS[key] for key in ("one_pan", "air_fryer", "no_cook")}
OCCASIONS = OPTION_GROUPS["Occasions"]

SKILLS = {
    "knife_work": "Knife work",
    "eggs": "Eggs",
    "searing": "Searing",
    "roasting": "Roasting and air-frying",
    "stir_frying": "Stir-frying",
    "grains": "Pasta, rice and grains",
    "sauces": "Sauces",
    "seasoning": "Marinades and seasoning",
    "soups": "Soups and braises",
    "baking": "Baking and desserts",
}

MEAL_TYPES = {"breakfast": "Breakfast", "main": "Main dish", "side": "Side dish", "snack": "Snack", "dessert": "Dessert"}

MAIN_PROTEINS = {
    "chicken": "Chicken", "turkey": "Turkey", "beef": "Beef", "pork": "Pork", "lamb": "Lamb", "fish": "Fish",
    "seafood": "Seafood", "eggs": "Eggs", "dairy": "Dairy", "tofu": "Tofu", "pulses": "Beans and lentils",
    "nuts": "Nuts and seeds", "other": "Other",
}

# The 14 allergens that must be named in the EU.
ALLERGENS = {
    "gluten": "Gluten", "milk": "Milk", "eggs": "Eggs", "fish": "Fish", "shellfish": "Shellfish", "molluscs": "Molluscs",
    "soy": "Soy", "nuts": "Nuts", "peanuts": "Peanuts", "sesame": "Sesame", "mustard": "Mustard", "celery": "Celery",
    "sulphites": "Sulphites", "lupin": "Lupin",
}

FOOD_GROUPS = {
    "meat": "Meat", "poultry": "Poultry", "fish": "Fish", "seafood": "Seafood", "egg": "Eggs", "dairy": "Dairy",
    "grain": "Grains", "pulse": "Beans and lentils", "vegetable": "Vegetables", "fruit": "Fruit", "nut_seed": "Nuts and seeds",
    "fat": "Fats and oils", "spice": "Herbs and spices", "condiment": "Sauces and condiments", "sweet": "Sweet things",
    "liquid": "Drinks and stock", "other": "Other",
}

# The app stores and shows these three names.
DIFFICULTIES = {"Beginner": "Easy", "Intermediate": "Medium", "Master Chef": "Hard"}


def as_response() -> dict:
    def pairs(values: dict) -> list[dict]:
        return [{"key": key, "name": name} for key, name in values.items()]

    return {
        "option_groups": [{"name": name, "options": pairs(values)} for name, values in OPTION_GROUPS.items()],
        "methods": pairs(METHODS),
        "occasions": pairs(OCCASIONS),
        "skills": pairs(SKILLS),
        "meal_types": pairs(MEAL_TYPES),
        "main_proteins": pairs(MAIN_PROTEINS),
        "allergens": pairs(ALLERGENS),
        "food_groups": pairs(FOOD_GROUPS),
        "difficulties": pairs(DIFFICULTIES),
    }
