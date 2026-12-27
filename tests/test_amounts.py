import pytest

from domain.recipes.amounts import in_centimetres, numbers, piece_weight, read_amount, read_other, read_temperature, read_time
from domain.recipes.matching import Names, dish_words, same_name, without_amount
from domain.recipes.safety import add_cue, mentions, rule_for


@pytest.mark.parametrize("line, expected", [
    ("300 g chicken breast", (300, "g")), ("300g chicken breast", (300, "g")), ("1.5 kg potatoes", (1500, "g")),
    ("1 1/2 cups milk", (360, "ml")), ("1 cup plus 2 tablespoons milk", (270, "ml")), ("2 tbsp + 1 tbsp oil", (3, "tbsp")), ("1 lb plus 4 oz beef", (567, "g")), ("1½ cups milk", (360, "ml")), ("½ tsp salt", (0.5, "tsp")), ("2-3 cloves garlic", (2, "piece")),
    ("2 to 3 tablespoons olive oil", (2, "tbsp")), ("1 lb ground beef", (450, "g")), ("8 ounces spaghetti", (230, "g")),
    ("1 cup (200 g) rice", (200, "g")), ("8 oz/225g pasta", (225, "g")), ("200g/7oz spaghetti", (200, "g")),
    ("1 (14-ounce) can chickpeas, drained", (400, "g")), ("1 14 oz can coconut milk", (400, "g")), ("2 x 400g tins chopped tomatoes", (800, "g")),
    ("1 can (400 g) black beans", (400, "g")), ("2 (15 oz) cans black beans", (850, "g")), ("1 can of black beans", None),
    ("2 chicken breasts (about 200 g each)", (400, "g")), ("2 large eggs", (2, "piece")), ("a pinch of salt", (0.06, "tsp")),
    ("an onion, diced", (1, "piece")), ("half a lemon", (0.5, "piece")), ("juice of 1 lemon", (1, "piece")), ("salt to taste", None),
    ("one 12-ounce package firm tofu", (340, "g")), ("1,5 dl cream", (150, "ml")), ("4 salmon fillets (6 oz each)", (4, "piece")),
    ("1 bunch coriander", (30, "g")), ("three eggs", (3, "piece")), ("A few tablespoons chopped fresh parsley", None),
    ("a few sprigs of thyme", None), ("a drizzle of olive oil", None), ("a couple of tomatoes", (2, "piece")), ("a handful of dill", (25, "g")),
])
def test_amounts(line, expected):
    assert read_amount(line) == expected


@pytest.mark.parametrize("text, expected", [
    ("12 minutes", (720, "12 minutes")), ("25 to 30 minutes", (1500, "25–30 minutes")), ("1 hour 15 minutes", (4500, "1 hour 15 minutes")),
    ("30 seconds", (30, "30 seconds")), ("45 minutes to 1 hour", (2700, "45 minutes")), ("an hour", (3600, "1 hour")),
    ("five minutes", (300, "5 minutes")), ("3-4 mins", (180, "3–4 minutes")), ("1 1/2 hours", (5400, "1 hour 30 minutes")), ("until soft", None),
])
def test_times(text, expected):
    assert read_time(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("400°F", (200, "200 °C")), ("180C/160C fan/gas 4", (180, "180 °C")), ("350 degrees F (175 degrees C)", (175, "175 °C")),
    ("165 F", (74, "74 °C")), ("medium heat", None), ("gas mark 6", (205, "200 °C")),
])
def test_temperatures(text, expected):
    assert read_temperature(text) == expected


def test_other_numbers():
    assert read_other("1-inch cubes") == "2.5 cm cubes"
    assert read_other("12 balls") == "12 balls"
    assert read_other("a 9 by 13 baking dish") == "a 23 x 33 cm baking dish" and read_other("9x13-inch pan") == "23 x 33 cm pan"
    assert read_other("9x13-inch (23x33 cm) pan") == "23 x 33 cm (23x33 cm) pan" and read_other("2 x 4 pieces") == "2 x 4 pieces"
    assert in_centimetres("1/2-inch thick") == "1.5 cm thick"
    assert read_other("8.5 x 4.5 inch") == "22 x 11 cm" and read_other("22.5 x 11 cm") == "22.5 x 11 cm"
    assert read_time("another minute") == (60, "1 minute") and read_time("a few minutes") is None
    assert numbers("Add 1½ cups, then two eggs and one onion") == {1.5, 2}


NAMES = Names.build([(1, "chicken breast", ["chicken breasts", "chicken breast fillet"]), (2, "chicken stock", ["chicken broth"]), (3, "butter", []),
                     (4, "peanut butter", []), (5, "spring onion", ["scallions", "green onions"]), (6, "tomato", []), (7, "chilli flakes", ["red pepper flakes"]),
                     (8, "dried oregano", ["oregano"]), (9, "black pepper", ["pepper", "ground black pepper"]), (10, "olive oil", ["extra virgin olive oil"])])


@pytest.mark.parametrize("name, key", [
    ("boneless skinless chicken breasts", 1), ("low-sodium chicken broth", 2), ("Scallions, thinly sliced", 5), ("large ripe tomatoes", 6),
    ("freshly ground black pepper", 9), ("extra-virgin olive oil", 10), ("almond butter", None), ("chicken", None), ("chicken breast sausage", None),
    ("smoked butter", None), ("crushed red pepper flakes", 7), ("cold unsalted butter", 3), ("canola or olive oil", 10), ("tomatoes or chicken stock", 6),
])
def test_ingredient_names(name, key):
    assert NAMES.find(name) == key


def test_longest_name_in_a_text_wins():
    assert set(NAMES.in_text("Stir the peanut butter into the chicken broth.")) == {4, 2}


def test_dish_names():
    assert same_name("Creamy garlic chicken", "The BEST Creamy Garlic Chicken Recipe (30 minutes!)")
    assert same_name("Shakshuka with feta", "Easy Shakshuka") and same_name("Beef stir-fry", "Beef Stirfry")
    assert same_name("Vegetable lasagne", "Easy Veggie and Vegetable Lasagna")
    assert not same_name("Shakshuka", "Chicken tikka masala") and not same_name("Unicorn moon tacos", "Crispy Tacos")
    assert dish_words("Easy chicken rice bakes") == dish_words("The best chicken rice bake")
    assert without_amount("1 (14 oz) can chickpeas, drained") == "chickpeas, drained"


def test_safe_temperatures():
    assert rule_for("chicken breast", "poultry")[0] == 74
    assert rule_for("beef mince", "meat")[0] == 71 and rule_for("sirloin steak", "meat")[0] == 63
    assert rule_for("smoked salmon", "fish") is None and rule_for("tofu", "pulse") is None
    assert add_cue("The juices run clear.", 74, "Safe.") == "The juices run clear. Safe."
    assert add_cue("It has 75 °C inside.", 74, "Safe.") == "It has 75 °C inside."
    assert add_cue("Both sides are golden. It has 59 °C inside.", 63, "Safe.") == "Both sides are golden. Safe."
    assert add_cue("It reaches 59 °C.", 63, "Safe.") == "Safe."


def test_a_card_about_garlic_is_not_about_pork_chops():
    assert mentions("Cook the chops for 2 minutes.", "pork chop") and mentions("Turn each chop.", "pork chop") and mentions("Fry the pork.", "pork chop")
    assert not mentions("Chop the garlic very finely.", "pork chop") and not mentions("Pour in the white wine.", "white fish")


@pytest.mark.parametrize("line, expected", [
    ("2 bone-in pork chops (1 ¼ inches thick, 12 ounces each)", (2, 340, True)), ("4 (6-ounce) salmon fillets", (4, 170, True)),
    ("2 6-oz steaks", (2, 170, True)), ("2 chicken breasts (about 1 lb)", (2, 450, None)), ("4 chicken thighs, 600g total", (4, 600, False)),
    ("1 (3 lb) chicken", (1, 1360, True)), ("1 onion (chopped, about 1 cup)", None), ("2 (15 oz) cans black beans", None), ("300 g beef", None),
    ("4 thighs, each about 150 g", (4, 150, True)), ("4 salmon fillets (170g/6oz each)", (4, 170, True)),
])
def test_weight_of_pieces(line, expected):
    assert piece_weight(line) == expected
