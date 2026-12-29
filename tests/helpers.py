"""A small finished recipe that tests can change."""
from copy import deepcopy

FOOD = {"kcal": 100, "protein_g": 20, "carbs_g": 5, "fat_g": 2, "grams_per_piece": 150, "grams_per_ml": 1, "food_group": "other", "confirmed": True}


async def ingredient(api, name: str, **values) -> str:
    response = await api.post("/ingredients", json={"name": name, **FOOD, **values})
    assert response.status_code == 200, response.text
    return response.json()["id"]


async def save(api, recipe_id: str, data: dict):
    """Saves like somebody who opened the recipe a moment ago."""
    revision = (await api.get(f"/recipes/{recipe_id}")).json()["revision"]
    return await api.put(f"/recipes/{recipe_id}", json={"revision": revision, "data": data})


async def recipe(api, title: str = "Chicken pasta", **changes) -> dict:
    """Saves a recipe that passes all checks, and returns what the editor gets."""
    have = {i["name"]: i["id"] for i in (await api.get("/ingredients")).json()}
    chicken = have.get("chicken") or await ingredient(api, "chicken", food_group="poultry", contains_meat=True)
    pasta = have.get("pasta") or await ingredient(api, "pasta", food_group="grain", allergens=["gluten"], kcal=360, protein_g=12, carbs_g=70)
    data = {
        "title": title, "description": "Pasta with chicken.", "difficulty_level": "Beginner", "duration_minutes": 25, "servings": 2,
        "meal_type": "main", "cuisine": "italian", "dish_type": "pasta", "skills": ["grains"], "methods": ["one_pan"], "occasions": ["comfort_food"], "source_url": "https://example.com/a",
        "image_url": "https://example.com/a.jpg", "image_credit": "Ann", "image_license": "CC BY 4.0",
        "ingredients": [{"ingredient_id": chicken, "amount": 300, "unit": "g"}, {"ingredient_id": pasta, "amount": 200, "unit": "g"}],
        "steps": [{"title": "Boil", "instruction": "Boil the pasta.", "ingredients": [{"ingredient_id": pasta}]},
                  {"title": "Fry", "instruction": "Fry the chicken.", "done_when": "74 °C inside.", "ingredients": [{"ingredient_id": chicken}]}],
        **changes,
    }
    created = await api.post("/recipes", json={"title": title})
    saved = await save(api, created.json()["id"], data)
    assert saved.status_code == 200, saved.text
    return saved.json()


def changed(detail: dict, **changes) -> dict:
    return {**deepcopy(detail["data"]), **changes}
