"""Calculations that decide what the app shows."""
import pytest

from domain.exceptions import InvalidInputError
from domain.recipes.rules import Food, calculate
from domain.recipes.skills import skills_of
from domain.recipes.units import to_grams, to_stored
from domain.recipes.matching import Names, tokens, without_amount
from services.ingredients.foods import all_foods, search_foods, starting_ingredients
from services.recipes.videos import read_link

CHICKEN = dict(name="chicken breast", kcal=120, protein_g=22.5, carbs_g=0, fat_g=2.6, grams_per_piece=175, food_group="poultry",
               contains_meat=True, confirmed=True)
RICE = dict(name="rice", kcal=360, protein_g=7, carbs_g=80, fat_g=1, food_group="grain")


def options(*foods, minutes=20, methods=(), servings=1):
    return calculate([Food(**f) for f in foods], servings, minutes, list(methods), []).options


def test_amounts():
    assert to_stored(1, "lb") == (453.6, "g")
    assert to_stored(2, "Tablespoons") == (2, "tbsp")
    assert to_stored(3, None) == (3, "piece")
    assert to_stored(1, "bucket") is None
    assert to_grams(2, "tbsp", None, 0.9) == 27
    assert to_grams(2, "piece", 150, None) == 300
    assert to_grams(1, "cup", 150, None) is None


def test_nutrition_per_portion():
    result = calculate([Food(**CHICKEN, amount=2, unit="piece"), Food(**RICE, amount=150, unit="g")], 2, 20, [], [])
    assert (result.kcal, result.protein_g, result.problems) == (480, 45, [])
    assert result.main_protein == "chicken"


def test_missing_facts_give_no_numbers():
    unknown = Food(name="magic dust", amount=10, unit="g")
    result = calculate([Food(**CHICKEN, amount=1, unit="cup"), unknown, Food(name="salt", is_pantry=True, kcal=0, protein_g=0,
                       carbs_g=0, fat_g=0)], None, None, [], [])
    assert result.kcal is None
    assert result.problems == ["chicken breast has no weight for cup", "magic dust has no nutrition values", "The number of portions is missing"]


def test_time_options():
    assert options({**CHICKEN, "amount": 1}, minutes=20)[:2] == ["under_20", "under_30"]
    assert "under_20" not in options({**CHICKEN, "amount": 1}, minutes=21)
    assert "under_30" not in options({**CHICKEN, "amount": 1}, minutes=None)


def test_high_protein_needs_grams_and_share():
    assert "high_protein" in options({**CHICKEN, "amount": 150, "unit": "g"})
    assert "high_protein" not in options({**CHICKEN, "amount": 120, "unit": "g"})
    # 30 g of protein, but in a meal of more than 1200 kcal
    assert "high_protein" not in options({**RICE, "amount": 430, "unit": "g"})


def test_few_ingredients_ignores_the_pantry():
    pantry = [dict(name=f"spice {i}", is_pantry=True) for i in range(5)]
    food = [{**RICE, "name": f"food {i}", "amount": 1} for i in range(7)]
    assert "few_ingredients" in options(*food[:6], *pantry)
    assert "few_ingredients" not in options(*food)


def test_meat_free():
    assert "meat_free" in options({**RICE, "amount": 1})
    assert "meat_free" not in options({**RICE, "amount": 1}, {**CHICKEN, "amount": 1})


def test_starting_list_is_complete_and_has_no_double_names():
    names = [words for i in starting_ingredients() for words in {tokens(n) for n in [i.name, *i.aliases]}]
    assert len(names) == len(set(names))
    assert len(starting_ingredients()) > 600 and len(all_foods()) > 6000


@pytest.mark.parametrize("line, name", [
    ("2 28 oz cans fire roasted tomatoes", "canned chopped tomatoes"), ("1 15-ounce can tomato sauce", "tomato sauce"), ("¾ cup + 2 tablespoons milk", "milk"),
    ("3 pieces boneless, skinless chicken breast", "chicken breast"), ("1 cup 2% milk", "semi-skimmed milk"), ("1 lb 93% lean ground beef", "lean beef mince"),
    ("Nonfat plain Greek yogurt", "fat-free greek yogurt"), ("250 g Boneless chicken thigh/breast", "chicken thigh"), ("1 tsp dry mustard", "mustard seeds"),
    ("1/2 cup dry black beans", "dried black beans"), ("1 cup semi-sweet chocolate chips", "semisweet chocolate"), ("2 cups whole wheat flour", "wholewheat flour"), ("1 whole chicken (3 to 4 pounds)", "whole chicken"), ("2 tbsp olive or vegetable oil", "olive oil"),
    ("juice of 1 lemon or lime", "lemon juice"), ("1 tbsp lemon or lime juice", "lemon juice"), ("rice or noodles", "white rice"), ("6 cups chicken or vegetable broth", "vegetable stock"),
    ("1 cup Corn/potato flour", "cornflour"), ("4 potato buns", None), ("Salt and pepper", None),
])
def test_lines_of_real_recipes_find_the_right_ingredient(line, name):
    assert Names.build((i.name, i.name, i.aliases) for i in starting_ingredients()).find(without_amount(line)) == name


def test_food_search_prefers_raw_food():
    assert search_foods("chicken breast")[0].name.endswith("raw")
    assert search_foods("xyzzy") == []


@pytest.mark.parametrize("link, expected", [
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1m30s", ("dQw4w9WgXcQ", 90)), ("youtu.be/dQw4w9WgXcQ?t=45", ("dQw4w9WgXcQ", 45)),
    ("https://m.youtube.com/shorts/dQw4w9WgXcQ", ("dQw4w9WgXcQ", 0)),
])
def test_video_links(link, expected):
    assert read_link(link) == expected


@pytest.mark.parametrize("link", ["https://vimeo.com/123", "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ", "hello"])
def test_other_links_are_refused(link):
    with pytest.raises(InvalidInputError):
        read_link(link)


def test_a_lemon_to_serve_needs_no_amount():
    chicken = Food("chicken", 300, "g", kcal=100, protein_g=20, carbs_g=0, fat_g=2)
    lemon = {"name": "lemon", "food_group": "fruit", "kcal": 29, "protein_g": 1, "carbs_g": 9, "fat_g": 0}
    assert calculate([chicken, Food(**lemon)], 2, 20, [], []).problems == ["lemon has no amount"]
    assert calculate([chicken, Food(**lemon, prep_note="wedges, to serve")], 2, 20, [], []).kcal == 150


@pytest.mark.parametrize("chosen, title, meal, methods, steps, expected", [
    ([], "Affogato", "dessert", [], "Pour the hot espresso over the ice cream.", ["baking"]),
    ([], "Caesar salad", "main", ["no_cook"], "Put the lettuce, roasted chickpeas and parmesan into a bowl. Add the dressing.", ["seasoning"]),
    ([], "Lentil soup", "main", [], "Chop the onion. Add chili powder and simmer.", ["knife_work", "soups"]),
    ([], "Cheese plate", "snack", [], "Put the cheese on a plate.", ["seasoning"]),
    # What AI or a person chose stays. Only the skill that is named after the air fryer is added.
    (["searing", "sauces"], "Lentil soup", "main", [], "Chop the onion.", ["searing", "sauces"]),
    (["knife_work", "sauces", "seasoning"], "Chicken wings", "main", ["air_fryer"], "", ["knife_work", "roasting", "sauces"]),
])
def test_every_recipe_gets_a_skill(chosen, title, meal, methods, steps, expected):
    assert skills_of(chosen, title, meal, methods, steps) == expected
