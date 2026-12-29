"""How much of an ingredient every card shows."""
import pytest

from domain.recipes.card_amounts import Food, add, fit, named, share_out

OIL, BUTTER, EGGS = Food(["olive oil"], grams_per_ml=0.92), Food(["unsalted butter", "butter"], grams_per_ml=0.95), Food(["eggs", "egg"], grams_per_piece=50)


@pytest.mark.parametrize("step, food, others, expected", [
    ("Heat 1 tablespoon of the olive oil. Then add the remaining oil.", OIL, [], [(1, "tbsp"), None]),
    ("Heat half of the oil and butter in a pan.", BUTTER, ["olive oil"], [0.5]), ("Melt 1/2 of the butter.", BUTTER, [], [0.5]),
    ("Add 1 tbsp sesame oil.", OIL, ["sesame oil"], []), ("Add half of the peanut butter.", BUTTER, ["peanut butter"], []),
    ("Add half of the pasta to the butter.", BUTTER, [], []), ("Whisk 2 eggs and 1 egg yolk.", EGGS, [], [(2, "piece")]),
    ("Pour in 2 cups chicken broth.", Food(["chicken"]), ["chicken broth"], []), ("Add half of the sauce.", Food(["soy sauce"]), [], []),
    ("Cook for 5 minutes in butter.", BUTTER, [], []), ("Beat in 1/4 cup (50 g) of the butter.", BUTTER, [], [(60, "ml")]),
    ("Reserve 1 cup of the pasta cooking water.", Food(["pasta"]), [], []),
])
def test_what_a_step_says_about_a_food(step, food, others, expected):
    assert named(step, food, others) == expected


@pytest.mark.parametrize("total, line, food, cards, steps, expected", [
    # Named amounts, and the rest where the last step uses it.
    ((3, "tbsp"), "3 tbsp oil, divided", OIL, [[1], [2], [3]], ["Heat 1 tablespoon oil.", "Fry the onion.", "Whisk the oil with lemon."], [(1, "tbsp"), None, (2, "tbsp")]),
    ((5, "tbsp"), "5 tbsp butter", BUTTER, [[1], [2]], ["Heat half of the oil and butter.", "Add the rest of the butter."], [(2.5, "tbsp"), (2.5, "tbsp")]),
    ((60, "ml"), "1/4 cup oil", OIL, [[1], [2]], ["Heat 1 tbsp oil.", "Add the remaining oil."], [(1, "tbsp"), (3, "tbsp")]),
    # The page does not say how, so nobody may read a wrong number.
    ((60, "ml"), "1/4 cup oil, divided", OIL, [[1], [2]], ["Heat the oil.", "Add the oil."], [None, None]),
    ((1, "tbsp"), "1 tbsp oil", OIL, [[1], [2]], ["Heat 2 tbsp oil.", "Add oil."], [None, None]),
    ((5, "tbsp"), "5 tbsp butter, divided", BUTTER, [[1], [2]], ["Melt 2 tbsp butter, fry two fillets and repeat it with the others.", "Melt 1 tbsp of butter."], [None, None]),
    ((3, "tbsp"), "3 tbsp oil, divided", OIL, [[1], [2]], ["Heat 1 tbsp oil, then add the remaining oil.", "Serve."], [(3, "tbsp"), None]),
    ((450, "g"), "1 pound chicken wings (wingette and drummette separated)", Food(["chicken wings"]), [[1], [2]], ["Toss the wings.", "Fry the wings."], [(450, "g"), None]),
    # The first card needs all of it, the next ones only talk about it.
    ((600, "g"), "600 g chicken", Food(["chicken breast"]), [[1], [2]], ["Season the chicken.", "Fry the chicken."], [(600, "g"), None]),
    ((100, "g"), "100 g butter, plus more for the pan", BUTTER, [[1], [2]], ["Grease the pan with butter.", "Melt the butter."], [None, (100, "g")]),
    ((60, "ml"), "1/4 cup oil", OIL, [[1], [2]], ["Preheat the oven. Grease the pan.", "Mix the oats with the oil."], [None, (60, "ml")]),
    ((2, "tbsp"), "2 tbsp oil (plus additional for rubbing)", OIL, [[1], [2]], ["Rub a little oil on the fish.", "Heat the oil."], [None, (2, "tbsp")]),
    # The first batch needs all of it on the table. A cup of slices is never exactly the weight on the list.
    ((4, "piece"), "4 strips bacon", Food(["bacon"], 25), [[1], [2]], ["Put the bacon in the basket.", "Repeat with the remaining bacon."], [(4, "piece"), None]),
    ((1000, "g"), "1 kg apples", Food(["apples"], 180, 0.46), [[1], [2]], ["Slice 7 cups of apples.", "Add the apples."], [(1000, "g"), None]),
    ((40, "g"), "1/4 cup + 2 teaspoons cornstarch", Food(["cornstarch"], grams_per_ml=0.54), [[1], [2]], ["Toss it in 1/4 cup cornstarch.", "Stir in the cornstarch."], [(30, "g"), (8, "g")]),
    ((3, "tbsp"), "3 tbsp oil", OIL, [[1]], ["Heat 1 tablespoon oil."], [(3, "tbsp")]), (None, "oil", OIL, [[1], [2]], ["", ""], [None, None]),
])
def test_sharing_one_line_between_cards(total, line, food, cards, steps, expected):
    assert share_out(total, line, food, cards, steps, []) == expected


def test_amounts_follow_the_list():
    assert fit((2, "tbsp"), (150, "ml"), (300, "ml")) == (4, "tbsp") and fit((150, "ml"), (150, "ml"), (100, "g")) == (100, "g")
    assert fit((2, "tbsp"), (150, "ml"), (100, "g")) is None and fit((2, "tbsp"), (150, "ml"), None) is None
    assert add((2, "tbsp"), (120, "ml"), Food([])) == (150, "ml") and add((2, "piece"), (5, "ml"), Food([])) is None
