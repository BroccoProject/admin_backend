import pytest

from domain.recipes.amounts import in_centimetres, numbers, piece_weight, read_amount, read_other, read_temperature, read_time, usual_scale
from domain.recipes.matching import Names, dish_words, same_name, without_amount
from domain.recipes.safety import add_cue, cooking_cards, mentions, raise_low, rule_for, stays_raw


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
    # From translated Polish recipes. A "szklanka" has 250 ml and a "dag" is 10 g.
    ("1.5 metric cups plain flour", (375, "ml")), ("half a metric cup milk", (125, "ml")), ("20 dag plain flour", (200, "g")), ("half a block butter", (100, "g")), ("1 block (250 g) butter", (250, "g")),
    ("one and a half cups flour", (360, "ml")), ("2 heaped tablespoons flour", (2, "tbsp")), ("2 large eggs", (2, "piece")),
    # The second amount of a line counts too, but only if it is the same food.
    ("2 teaspoons oil (plus 2 tablespoons, divided)", (40, "ml")), ("⅓ cup sugar, plus 1 tablespoon for sprinkling", (95, "ml")), ("¼ cup, plus 2 tablespoons breadcrumbs", (90, "ml")),
    ("1 egg (+ 1 Tbsp water, for egg wash)", (1, "piece")), ("1 cup blueberries (plus 1 tablespoon flour)", (240, "ml")), ("⅓ cup pesto (plus ¼ cup for serving)", (80, "ml")),
    ("18 tablespoons (2 sticks + 2 tablespoons) butter", (18, "tbsp")),
    # A head of garlic is no clove, a wedge is no lemon, and a bunch of kale is heavier than a bunch of herbs.
    ("1 head of garlic (about 12 large cloves)", (12, "piece")), ("2 garlic bulbs", (20, "piece")), ("3 lemon wedges", (0.5, "piece")), ("1 small bunch asparagus", None),
    ("1 bunch kale", None), ("1 bunch asparagus (1 lb)", (450, "g")), ("1 small bunch green onions", (100, "g")), ("small handful parsley and basil", (25, "g")),
    ("1 recipe for double pie crust", (2, "piece")), ("1 homemade pie crust (2 disks)", (2, "piece")),
])
def test_amounts(line, expected):
    assert read_amount(line) == expected


@pytest.mark.parametrize("text, expected", [
    ("12 minutes", (720, "12 minutes")), ("25 to 30 minutes", (1500, "25–30 minutes")), ("1 hour 15 minutes", (4500, "1 hour 15 minutes")),
    ("30 seconds", (30, "30 seconds")), ("45 minutes to 1 hour", (2700, "45 minutes")), ("an hour", (3600, "1 hour")),
    ("five minutes", (300, "5 minutes")), ("3-4 mins", (180, "3–4 minutes")), ("1 1/2 hours", (5400, "1 hour 30 minutes")), ("until soft", None),
    ("one and a half hours", (5400, "1 hour 30 minutes")), ("2 and a half hours", (9000, "2 hours 30 minutes")), ("a quarter of an hour", (900, "15 minutes")), ("three quarters of an hour", (2700, "45 minutes")),
    ("7 additional minutes", (420, "7 minutes")), ("1 to 2 more minutes", (60, "1–2 minutes")), ("one more minute", (60, "1 minute")),
])
def test_times(text, expected):
    assert read_time(text) == expected


@pytest.mark.parametrize("text, expected", [
    ("400°F", (200, "200 °C")), ("180C/160C fan/gas 4", (180, "180 °C")), ("350 degrees F (175 degrees C)", (175, "175 °C")),
    ("165 F", (74, "74 °C")), ("medium heat", None), ("gas mark 6", (205, "200 °C")),
    ("350ºF", (180, "180 °C")), ("350˚F", (180, "180 °C")), ("350-375°F", (180, "180 °C")),
    ("350 degrees", (180, "180 °C")), ("180 degrees", (180, "180 °C")), ("400°", (200, "200 °C")), ("90 degrees", None),
])
def test_temperatures(text, expected):
    assert read_temperature(text) == expected


def test_the_page_says_which_degrees_it_means():
    assert usual_scale("Bake at 350°F. It is done at 165 degrees.") == "f" and usual_scale("Bake at 180°C.") == "c"
    assert usual_scale("2 cups flour") == "f" and usual_scale("200 g flour") is None
    assert read_temperature("165 degrees", "f") == (74, "74 °C") and read_temperature("165 degrees", "c") == (165, "165 °C")


def test_other_numbers():
    assert read_other("1-inch cubes") == "2.5 cm cubes"
    assert read_other("12 balls") == "12 balls"
    assert read_other("a 9 by 13 baking dish") == "a 23 x 33 cm baking dish" and read_other("9x13-inch pan") == "23 x 33 cm pan"
    assert read_other("9x13-inch (23x33 cm) pan") == "23 x 33 cm (23x33 cm) pan" and read_other("2 x 4 pieces") == "2 x 4 pieces"
    assert in_centimetres("1/2-inch thick") == "1.5 cm thick"
    assert read_other("8.5 x 4.5 inch") == "22 x 11 cm" and read_other("22.5 x 11 cm") == "22.5 x 11 cm"
    assert read_other("12” circle") == "30 cm circle" and read_other("8x4 or 9x5-inch pan") == "20 x 10 cm or 23 x 13 cm pan" and read_other("two inches") == "5 cm"
    assert read_other('8 1/2"x4 1/2" pan') == "22 x 11 cm pan" and read_other("9 x 13-inch/23 x 33-cm pan") == "23 x 33 cm/23 x 33-cm pan"
    assert read_other("sliced ¼-inch (6-mm) thick") == "sliced 6 mm thick" and read_other("1 in (2.5 cm)") == "2.5 cm"
    assert read_other("1.5 metric cups of water") == "375 ml of water" and read_other("5 dag of cheese") == "50 g of cheese"
    assert read_other("2 or 3 in the pan") == "2 or 3 in the pan" and read_other("1/8 of an inch") == "0.5 cm"
    assert read_other("2/3 of the sauce") == "⅔ of the sauce" and read_other("1 1/2 cups") == "1½ cups"
    assert read_other("2-quart dish") == "2 litre dish" and read_other("5 quarts of water") == "4.5 litres of water"
    assert read_time("another minute") == (60, "1 minute") and read_time("a few minutes") is None
    assert numbers("Add 1½ cups, then two eggs and one onion") == {1.5, 2}


NAMES = Names.build([(1, "chicken breast", ["chicken breasts", "chicken breast fillet"]), (2, "chicken stock", ["chicken broth"]), (3, "butter", []),
                     (4, "peanut butter", []), (5, "spring onion", ["scallions", "green onions"]), (6, "tomato", []), (7, "chilli flakes", ["red pepper flakes"]),
                     (8, "dried oregano", ["oregano"]), (9, "black pepper", ["pepper", "ground black pepper"]), (10, "olive oil", ["extra virgin olive oil"]), (11, "vegetable stock", ["vegetable broth"]), (12, "water", [])])


@pytest.mark.parametrize("name, key", [
    ("boneless skinless chicken breasts", 1), ("low-sodium chicken broth", 2), ("Scallions, thinly sliced", 5), ("large ripe tomatoes", 6),
    ("freshly ground black pepper", 9), ("extra-virgin olive oil", 10), ("almond butter", None), ("chicken", None), ("chicken breast sausage", None),
    ("water or vegetable broth", 12), ("smoked butter", None), ("chicken or vegetable broth", 11), ("vegetable or chicken broth", 11), ("less sodium chicken broth", 2), ("sliced or chopped tomatoes", 6), ("crushed red pepper flakes", 7), ("cold unsalted butter", 3), ("canola or olive oil", 10), ("tomatoes or chicken stock", 6),
])
def test_ingredient_names(name, key):
    assert NAMES.find(name) == key


def test_longest_name_in_a_text_wins():
    assert set(NAMES.in_text("Stir the peanut butter into the chicken broth.")) == {4, 2}


def test_dish_names():
    assert same_name("Creamy garlic chicken", "The BEST Creamy Garlic Chicken Recipe (30 minutes!)")
    assert same_name("Shakshuka with feta", "Easy Shakshuka") and same_name("Beef stir-fry", "Beef Stirfry")
    assert same_name("Vegetable lasagne", "Easy Veggie and Vegetable Lasagna")
    assert same_name("Breakfast burrito", "Easy Breakfast Burritos") and not same_name("Burrito", "Easy Breakfast Burritos")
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


@pytest.mark.parametrize("name, group, line, degrees", [
    ("salami", "meat", "", None), ("prosciutto", "meat", "", None), ("bacon", "meat", "", None), ("crab meat", "seafood", "", None), ("cooked chicken", "poultry", "", None),
    ("turkey breast", "poultry", "8 oz deli turkey breast", None), ("hamburger patties", "meat", "4 hamburger patties", 71), ("chorizo", "meat", "1 lb raw chorizo", 71),
    ("chorizo", "meat", "100 g cured chorizo", None), ("breaded chicken strips", "poultry", "1 bag uncooked chicken strips", 74), ("chicken breast", "poultry", "1 lb chicken (or cooked chicken)", 74),
])
def test_only_raw_food_needs_a_temperature(name, group, line, degrees):
    assert (rule_for(name, group, line) or (None,))[0] == degrees


def test_what_must_not_stay_raw():
    assert stays_raw("salmon", "fish") and not stays_raw("prawns", "seafood", "1 lb shrimp, cooked and peeled") and not stays_raw("chorizo", "meat")
    assert raise_low("Bake until the middle is between 70 °C and 72 °C.", 74) == "Bake until the middle is 74 °C."
    assert raise_low("Bake at 180 °C until it has 70–72 °C.", 74) == "Bake at 180 °C until it has 74 °C." and raise_low("Bake it to 75 °C.", 74) == "Bake it to 75 °C."
    assert raise_low("Cook it as you like; for medium rare, it needs 52 °C.", 63) == "Cook it as you like; it needs 63 °C."


def test_meat_is_cooked_where_it_is_hot_and_not_where_it_is_mixed():
    def chosen(*texts, using, timed=(), name=""):
        cards = [{"title": "", "instruction": text, "duration_seconds": 600 if n in timed else None} for n, text in enumerate(texts)]
        return [cards.index(c) for c in cooking_cards(cards, using, name)]
    # Turkey meatloaf: the loaf has another name than the turkey. The topping is made last, and nothing in it is raw.
    assert chosen("Cook the onion. Mix it with the turkey.", "Press it into a loaf pan.", "Bake the loaf.", "Take it out of the oven and let it rest.", using=[0], timed=(2, 3)) == [2]
    assert chosen("Mix the beef with the egg.", "Brown the meatballs.", "Boil the pasta.", "Simmer the meatballs in the sauce.", using=[0]) == [1, 3]
    assert chosen("Marinate the pork.", "Preheat the grill.", "Grill for 5 minutes a side.", using=[0], timed=(0, 2)) == [2]
    assert chosen("Sear the chicken.", "While the chicken cooks, slice the peppers.", "Once the chicken is ready, cut it.", using=[0, 1, 2], timed=(0,)) == [0]
    assert chosen("Brown the beef.", "Spoon the beef into the shells. You can eat them like this, or bake them first.", using=[0, 1]) == [0]
    assert chosen("Mash the beef by hand.", "Fry the beef mixture.", "Spread the mash over the filling and bake.", using=[0, 1], timed=(1, 2)) == [1]
    assert chosen("Fry the salmon.", "Take the salmon out of the pan. Melt the butter.", "Stir in the garlic.", using=[0, 1], timed=(0, 1), name="salmon fish") == [0]
    assert chosen("Fry the chicken, then move the chicken to a plate.", "Take the onion out of the pan and fry the chicken.", using=[0, 1], name="chicken breast") == [0, 1]
    assert chosen("Slice the salmon.", "Put it on the rice. Chill it.", using=[0, 1], timed=(1,)) == []
    # A card that people can skip, or that only talks about the meat, does not make it safe.
    assert chosen("Bake the meatballs.", "This part is optional. Simmer the meatballs in sauce.", using=[0, 1], timed=(0, 1)) == [0]
    assert chosen("Bake the fish.", "If you like, finish the fish under the broiler for 3 minutes.", using=[0, 1], timed=(0, 1)) == [0]
    assert chosen("Simmer the chicken.", "Bake the chicken. Skip this card if you used the stove.", using=[0, 1], timed=(0, 1), name="chicken poultry") == [0]
    assert chosen("Fry the chicken.", "Put the chicken back in the pan.", "Cover it and simmer for 40 minutes.", using=[0, 1], timed=(0, 2), name="chicken poultry")[-1] == 2
    assert chosen("Mix the beef.", "Bake the meatballs.", "While the meatballs bake, fry the onion.", using=[0], timed=(1, 2)) == [1]
    assert chosen("Boil the shrimp.", "Cool the shrimp in ice water. This stops them from cooking more.", using=[0, 1], name="prawns seafood") == [0]
    assert chosen("Marinate the salmon.", "Move the salmon to the tray. Bake at 200 °C.", using=[0, 1], timed=(0, 1), name="salmon fish") == [1]


def test_a_card_about_garlic_is_not_about_pork_chops():
    assert mentions("Fry the shrimp.", "prawns seafood")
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
