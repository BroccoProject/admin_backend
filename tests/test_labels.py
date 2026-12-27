"""The labels that roadmaps are made from: cuisine, kind of dish, main skill, difficulty and techniques."""
import json

import pytest

from domain.recipes.difficulty import EASY, HARD, MEDIUM, difficulty
from domain.recipes.skills import main_first
from domain.taxonomy import DIFFICULTIES, OPTIONS, SKILLS, as_response
from helpers import changed, recipe
from infrastructure.database.models import Recipe, Technique
from services.ingredients.foods import DATA
from services.pipeline.checks import hands_on
from services.pipeline.pipeline import technique_for
from services.recipes.recipe_service import as_input
from test_pipeline import FakeAI, cards, kitchen, work  # noqa: F401

LIST = [Technique(**t) for t in json.loads((DATA / "techniques.json").read_text(encoding="utf-8"))]


def test_the_new_labels_have_their_own_keys():
    """The panel keeps the names of all lists together, so another list with the same key would change the name."""
    lists = as_response()
    others = {option["key"] for name, options in lists.items() if name not in ("option_groups", "cuisines", "dish_types") for option in options} | set(OPTIONS)
    ours = [option["key"] for name in ("cuisines", "dish_types") for option in lists[name]]
    assert len(set(ours)) == len(ours) and not others & set(ours)


@pytest.mark.parametrize("chosen, expected", [
    (["stir_frying", "sauces", "knife_work"], ["stir_frying", "sauces", "knife_work"]),
    (["knife_work", "seasoning", "searing", "sauces"], ["searing", "sauces", "knife_work"]),
    (["seasoning", "knife_work"], ["seasoning", "knife_work"]), ([], [])])
def test_the_main_skill_comes_first(chosen, expected):
    assert main_first(chosen) == expected


def card(text, minutes=None, **more):
    return {"title": "Cook", "instruction": text, "duration_seconds": minutes and minutes * 60, **more}


def test_waiting_is_no_work():
    assert hands_on(200, [card("Simmer it.", 180), card("Fry it.", 5)]) == 20
    assert hands_on(40, [card("Stir it constantly.", 25)]) == 40
    assert hands_on(40, [card("While the rice cooks, bake the fish.", 20)]) == 40, "It happens during something else"
    assert hands_on(30, [card("Eat it now, or chill it.", 60, extra_time=True)]) == 30
    assert hands_on(20, [card("Bake it.", 30)]) == 0 and hands_on(None, []) == 0


@pytest.mark.parametrize("ingredients, steps, minutes, techniques, expected", [
    (6, 5, 20, {}, EASY), (14, 6, 30, {}, EASY), (6, 4, 15, {"Poach eggs": HARD}, MEDIUM), (10, 6, 30, {"Sear": MEDIUM}, EASY),
    (10, 9, 30, {"Sear": MEDIUM, "Deglaze": MEDIUM}, MEDIUM), (9, 9, 30, {"Knead dough": HARD}, HARD), (15, 12, 120, {"Knead dough": HARD}, HARD)])
def test_difficulty_counts_work_and_techniques(ingredients, steps, minutes, techniques, expected):
    assert difficulty(ingredients, steps, minutes, techniques) == expected


@pytest.mark.parametrize("text, expected", [
    # These were linked to the wrong technique.
    ("Reduce the heat and cover the pot.", None), ("Reduce the heat to low and simmer.", "Simmer"), ("Stir the garlic until fragrant.", None),
    ("Cook the pancakes until light and fluffy.", None), ("Beat the eggs until fluffy.", None), ("Stir the butter until softened.", None),
    ("Coat the chicken in the cornflour.", None), ("Fold in the sides and roll it up.", None), ("Secure the rolls with toothpicks.", None),
    ("Press them, so they do not fall apart.", None), ("Lay the bacon in a single layer.", None), ("Search the cupboard.", None),
    ("Rest the dough for an hour.", None), ("Let the lasagne rest.", None), ("Boil the potatoes until fork-tender.", None),
    # And these have to be found, in the words that cards use.
    ("Let the sauce bubble until reduced by half.", "Reduce a sauce"), ("Reduce the tomato sauce for 5 minutes.", "Reduce a sauce"),
    ("Chop the red onions.", "Dice an onion"), ("Cook the onions until soft.", "Soften onions"), ("Fry the onion until translucent.", "Soften onions"),
    ("Cook the basmati rice.", "Cook rice"), ("Fluff the rice with a fork.", "Cook rice"), ("Boil the pasta until al dente.", "Cook pasta"),
    ("Searing the steak takes 3 minutes.", "Sear"), ("Brown the beef in the pot.", "Sear"), ("Let the steak rest for 5 minutes.", "Rest meat"), ("Let it rest while you warm the rice.", "Rest meat"),
    ("Pour in the wine and scrape up the browned bits.", "Deglaze"), ("Toast the spices until fragrant.", "Toast spices"),
    ("Pour in the slurry.", "Thicken with starch"), ("Mix the cornflour with the cold water.", "Thicken with starch"), ("Gently fold in the berries.", "Fold in"),
    ("Beat the soft butter with the sugar.", "Cream butter and sugar"), ("Knead for 8 minutes.", "Knead dough"), ("Bake until a skewer comes out clean.", "Test a cake"),
    ("Marinating the chicken makes it soft.", "Marinate"), ("Braise it for 2 hours.", "Braise"), ("Roast the sweet potatoes.", "Roast vegetables"),
    ("Add salt to taste.", "Season to taste"), ("Poach the eggs.", "Poach eggs"), ("Scramble the eggs.", "Scrambled eggs"), ("Stir-fry the peppers.", "Stir-fry")])
def test_steps_link_to_the_right_technique(text, expected):
    found, _ = technique_for(LIST, "Next step", text, True)
    assert (found and found.name) == expected


async def test_an_import_brings_its_labels(kitchen):  # noqa: F811
    ai = FakeAI(dish=cards() | {"cuisine": "greek", "skills": ["knife_work", "seasoning", "sauces", "roasting"]})
    await kitchen.post("/imports", json={"lines": ["Chicken rice bake"]})
    await work(ai)
    row = (await kitchen.get("/recipes")).json()["items"][0]
    data = (await kitchen.get(f"/recipes/{row['id']}")).json()["data"]
    assert (data["cuisine"], data["dish_type"], data["difficulty_level"]) == ("greek", "bake", "Beginner")
    assert data["skills"] == ["sauces", "roasting", "knife_work"]


async def test_the_editor_keeps_the_order_of_skills_and_needs_both_labels(api):
    dish = await recipe(api, skills=["sauces", "grains", "knife_work"])
    assert dish["data"]["skills"] == ["sauces", "grains", "knife_work"]
    put = await api.put(f"/recipes/{dish['id']}", json=changed(dish, cuisine=None, dish_type=None))
    assert "cuisine, kind of dish" in next(c for c in put.json()["checks"] if c["key"] == "details")["problem"]
    assert (await api.put(f"/recipes/{dish['id']}", json=changed(dish, cuisine="Atlantis"))).status_code == 422


def test_a_recipe_of_the_first_app_still_opens():
    old = Recipe(title="Old", cuisine="Croatian", dish_type="Chicken", methods=[], occasions=[], skills=[], cooked_by_us=False, ingredients=[], steps=[], videos=[])
    assert (as_input(old).cuisine, as_input(old).dish_type) == (None, None)


async def test_a_technique_has_a_difficulty(api):
    await api.post("/techniques/starting-list")
    found = {t["name"]: t for t in (await api.get("/techniques")).json()}
    assert found["Poach eggs"]["difficulty"] == HARD and {t["difficulty"] for t in found.values()} == set(DIFFICULTIES) and {t["skill"] for t in found.values()} <= set(SKILLS)
