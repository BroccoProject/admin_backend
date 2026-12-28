"""Calculations that decide what the app shows."""
from types import SimpleNamespace

import pytest

from domain.exceptions import InvalidInputError
from domain.recipes.allergens import unlisted
from domain.recipes.rules import Food, calculate, publish_checks
from domain.recipes.skills import skills_of
from domain.recipes.units import to_grams, to_stored
from domain.recipes.british import british
from domain.recipes.matching import Names, dish_words, tokens, without_amount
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
    ("1 cup Corn/potato flour", "cornflour"), ("4 potato buns", None), ("2 cups red enchilada sauce", "enchilada sauce"), ("1 tbsp white vinegar", "white vinegar"), ("1 tsp garlic salt", "garlic salt"), ("1 tsp cajun seasoning", "cajun seasoning"), ("Salt and pepper", None),
])
def test_lines_of_real_recipes_find_the_right_ingredient(line, name):
    assert Names.build((i.name, i.name, i.aliases) for i in starting_ingredients()).find(without_amount(line)) == name


@pytest.mark.parametrize("american, ours", [
    ("Cook the shrimp in a skillet.", "Cook the prawns in a frying pan."), ("Shrimp salad", "Prawn salad"), ("Put each shrimp on a stick.", "Put each prawn on a stick."),
    ("Line a baking sheet with a paper towel.", "Line a baking tray with kitchen paper."), ("Heat the grill (broiler).", "Heat the grill."), ("Put it under a broiler.", "Put it under an oven grill."),
    ("Brown the ground beef.", "Brown the beef mince."), ("Add ground pepper and bell pepper.", "Add ground pepper and bell pepper."), ("Scallions and cilantro (coriander).", "Spring onions and coriander."),
    ("Add the red pepper flakes, corn starch and broth.", "Add the chilli flakes, cornflour and stock."), ("Make the chili with green chilies.", "Make the chilli with green chillies.")])
def test_cards_have_british_words(american, ours):
    assert british(american) == ours and british(ours) == ours


def test_the_name_of_a_dish_is_british_and_the_same_dish_stays_the_same():
    assert british("Sheet pan shrimp", name=True) == "Sheet pan prawns" and british("Ground beef tacos", name=True) == "Beef mince tacos"
    assert dish_words("Ground beef tacos") == dish_words("Beef mince tacos") and dish_words("Cilantro lime chicken") == dish_words("Coriander lime chicken")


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
    ([], "Lentil soup", "main", [], "Chop the onion. Add chili powder and simmer.", ["soups", "knife_work"]),
    ([], "Cheese plate", "snack", [], "Put the cheese on a plate.", ["seasoning"]),
    # What AI or a person chose stays. Only the skill that is named after the air fryer is added.
    (["searing", "sauces"], "Lentil soup", "main", [], "Chop the onion.", ["searing", "sauces"]),
    (["knife_work", "sauces", "seasoning"], "Chicken wings", "main", ["air_fryer"], "", ["roasting", "knife_work", "sauces"]),
])
def test_every_recipe_gets_a_skill(chosen, title, meal, methods, steps, expected):
    assert skills_of(chosen, title, meal, methods, steps) == expected


def failing(*steps, library=Names(), foods=(CHICKEN,), kcal=500, minutes=30, origin="own") -> dict[str, str]:
    """The problems of a recipe that is fine apart from these steps. A step is its text, and maybe its cue and its timer in minutes."""
    lines = [Food(**{"amount": 300, "unit": "g", **food}) for food in foods]
    rows = [SimpleNamespace(ingredient=SimpleNamespace(name=food.name)) for food in lines]
    made = [SimpleNamespace(step_number=n, title="Cook", instruction=text, done_when=done, duration_seconds=timer and timer * 60, ingredients=rows if n == 1 else [])
            for n, (text, done, timer) in enumerate([(*step, None, None)[:3] if isinstance(step, tuple) else (step, None, None) for step in steps], 1)]
    recipe = SimpleNamespace(title="A dish", description="Good.", duration_minutes=minutes, servings=2, difficulty_level="Beginner", meal_type="main", cuisine="no_cuisine", dish_type="with_sides", skills=[], kcal=kcal,
                             steps=made[::-1], ingredients=[], image_url="/media/a.jpg", image_source_url=None, source_url=None, origin=origin)
    return {c["key"]: c["problem"] for c in publish_checks(recipe, lines, [], {food.name for food in lines}, library) if not c["ok"]}


SALMON, BEEF = ({**CHICKEN, "name": name, "food_group": group} for name, group in (("salmon", "fish"), ("ground beef", "meat")))


def test_a_recipe_has_to_be_possible():
    done = ("Fry the chicken.", "74 °C inside.")
    assert failing(done, "Serve it.") == {}, "The skills are filled in by code, so nobody has to check them"
    assert failing((*done, 60), "Serve it.", minutes=10)["time"] == "Step 1 has a timer for 60 minutes, but the recipe takes 10 minutes"
    assert failing((*done, 20), ("Boil the rice.", None, 15)) == {}, "They can cook at the same time"
    assert failing(done, "Serve it.", kcal=15360)["energy"] == "A portion has 15360 kcal. Check the amounts and the number of portions"


@pytest.mark.parametrize("food, step, origin, safe", [
    (CHICKEN, "Fry the chicken for a while.", "own", False),
    (CHICKEN, "Fry the chicken until it is 74 °C inside.", "own", True), (CHICKEN, "Fry the chicken at 180 °C until it is 165 °F inside.", "own", True),
    (CHICKEN, "Fry the chicken until it is no longer pink.", "own", True), (CHICKEN, "Fry the chicken until it is 60 °C inside.", "own", False),
    (CHICKEN, "Bake the chicken at 200 °C.", "import", False), ({**CHICKEN, "prep_note": "cooked, shredded"}, "Warm the chicken in the pan.", "own", True),
    (CHICKEN, "Put the chicken on the salad.", "own", False), (CHICKEN, "Put the chicken on the salad.", "import", True),  # For imports Review already asked.
    (SALMON, "Slice the salmon and put it on the rice.", "own", True), (SALMON, "Fry the salmon.", "own", False), (SALMON, "Fry the salmon until it flakes.", "own", True),
    (BEEF, "Season the ground beef.", "own", False), (RICE, "Boil the rice.", "own", True)])
def test_the_steps_say_when_meat_is_safe(food, step, origin, safe):
    problem = failing(step, "Serve it.", foods=[{**food, "confirmed": True}], origin=origin).get("safe")
    assert (problem is None) == safe, problem
    if food is CHICKEN and problem:
        assert problem == "No step says when the chicken breast is safe to eat. Add to 'Done when': Check the chicken breast: 74 °C in the thickest part, with no pink left."


@pytest.mark.parametrize("food, free", [
    ({"food_group": "fish"}, False), ({"food_group": "poultry"}, False), ({"food_group": "vegetable", "allergens": ["fish"]}, False),  # Kimchi has fish sauce.
    ({"food_group": "liquid", "contains_meat": True}, False), ({"food_group": "dairy", "allergens": ["milk"]}, True)])
def test_meat_counts_without_its_mark(food, free):
    assert ("meat_free" in calculate([Food(**{**RICE, "contains_meat": False, **food, "amount": 100, "unit": "g"})], 2, 30, [], []).options) == free


FRY = "Fry the chicken for 10 minutes."


@pytest.mark.parametrize("steps, others, safe", [
    # A cue only counts for the food it is about.
    ([FRY, "Heat the soup until piping hot."], (), False), ([FRY, "Warm the milk to 80 °C."], (), False),
    (["Warm the milk to 80 °C. Fry the chicken."], (), False), ([FRY, "Boil the potatoes until they are cooked through."], (), False),
    ([FRY, "Fry the ground beef until it is no longer pink."], (BEEF,), False),
    # Nothing else is raw, so this can only be the chicken. Resting it and looking then is fine too.
    ([FRY, "Add the sauce. Simmer until the juices run clear."], (), True), ([FRY, "Rest it. The chicken has to be 74 °C inside."], (), True),
    ([FRY, ("Rest the chicken.", "74 °C inside.")], (), True), (["Fry the chicken until it is piping hot."], (), True),
])
def test_a_cue_counts_only_for_its_own_food(steps, others, safe):
    problem = failing(*steps, "Serve it.", foods=[{**food, "confirmed": True} for food in (CHICKEN, *others)]).get("safe", "")
    assert ("chicken breast" not in problem) == safe, problem


LIBRARY = Names.build((food, food.name, aliases) for food, aliases in [
    (Food("milk", allergens=["milk"]), []), (Food("peanuts", allergens=["peanuts"]), []), (Food("plain flour", allergens=["gluten"]), ["flour"]),
    (Food("pasta", allergens=["gluten"]), ["noodles"]), (Food("naan", allergens=["gluten", "milk"]), ["naan bread"]), (Food("coconut milk"), []),
    (Food("flour tortilla", allergens=["gluten"]), ["wrap", "tortilla wraps"]), (Food("bread", allergens=["gluten"]), []), (Food("walnuts", allergens=["nuts"]), [])])


@pytest.mark.parametrize("text, listed, dish, found", [
    ("Add cashews or peanuts if you like.", ["cashews"], "", {"peanuts": ("peanuts",)}),
    ("Serve with fresh naan bread.", ["chicken"], "", {"naan bread": ("gluten", "milk")}),
    ("Serve with tahini sauce.", ["chickpeas"], "", {"tahini": ("sesame",)}),  # Not one of our ingredients yet.
    # The words are short for something on the list. But peanut oil on the list does not explain peanuts.
    ("Stir in the milk.", ["coconut milk"], "", {}), ("Drain the noodles.", ["rice noodles"], "", {}), ("Whisk in the flour.", ["arrowroot", "arrowroot flour"], "", {}),
    ("Scatter the peanuts.", ["peanut oil"], "", {"peanuts": ("peanuts",)}),
    # Other foods with the same word, also when they are not on the list.
    ("Pour in coconut milk and rice flour.", [], "", {}), ("Mix the coconut milk and milk.", [], "", {"milk": ("milk",)}),
    # Nobody eats these.
    ("Cover it with plastic wrap.", [], "", {}), ("Wrap it in foil.", [], "", {}), ("Roll balls the size of a walnut.", [], "", {}), ("Rub it until it looks like breadcrumbs.", [], "", {}),
    ("Roll walnut-sized balls.", [], "", {}), ("Cream the sugar.", [], "", {}), ("Use dairy-free butter.", [], "", {}),
    # Bread is what was made here. Nuts are never made.
    ("Take the bread out of the tin.", ["bananas"], "Banana bread", {}), ("Eat the bread.", ["tomato"], "Tomato soup with bread", {"bread": ("gluten",)}),
    ("Toss the walnuts.", ["sugar"], "Candied walnuts", {"walnuts": ("nuts",)}),
])
def test_allergens_that_only_the_steps_name(text, listed, dish, found):
    assert {f.words: f.allergens for f in unlisted(text, listed, set(), LIBRARY, dish)} == found


def test_an_allergen_only_in_a_step_stops_publishing():
    done = ("Fry the chicken.", "74 °C inside.")
    assert failing(done, "Top it with peanuts.", library=LIBRARY) == {
        "allergens": "Step 2 names peanuts, but the ingredient list does not, so nobody is warned about peanuts. Add it to the list, for example as 'optional', or take it out of the step"}
    peanuts = {**CHICKEN, "name": "peanuts", "food_group": "nut_seed", "allergens": ["peanuts"], "amount": None, "unit": None, "prep_note": "optional"}
    assert failing(done, "Top it with peanuts.", foods=(CHICKEN, peanuts), library=LIBRARY) == {}
