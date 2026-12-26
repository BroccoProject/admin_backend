"""Finds dishes in the page lists of recipe sites and chooses a balanced mix of them. No AI and no database, only code."""
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from domain.recipes.matching import SPELLINGS, Names, alike, dish_words, singular, without_amount
from domain.recipes.rules import FEW_INGREDIENTS, HIGH_PROTEIN_GRAMS, HIGH_PROTEIN_SHARE
from domain.taxonomy import OPTIONS

SWEETS = 15  # Sweet dishes in a library of BASELINE recipes. The rest are real meals.
BASELINE = 150
# Only a person or AI can say what is nice for an evening with friends.
COUNTABLE = [key for key in OPTIONS if key not in ("date_night", "friends_over", "comfort_food")]


def words(text: str) -> set[str]:
    return {singular(word) for word in text.split()}


# These say how good a recipe is, not which dish it is.
PRAISE = words("""creamy crispy traditional scratch skinny loaded juicy tender fluffy moist old fashioned fashion cheesy hearty cozy next level
absolute only need ever tasty yummy fail proof foolproof restaurant kid friendly family no fuss new top favourites step guide video""")
JOINING = words("with and in of on a la al the de")
# A page with one of these words is not one dish, or not one for a normal week.
NOT_A_DISH = words("""gift guide idea tip menu giveaway collection roundup review thing way substitute substitution conversion chart calculator travel week
weekly plan planning prep cookbook book store storing freeze freezing reheat difference vs what why when should which cut peel peeling choose tool gadget
equipment holiday party christmas thanksgiving easter halloween valentine hanukkah passover patrick memorial labor july superbowl eggnog
gingerbread leftover dog baby diy kitchen podcast blog post newsletter shop amazon sale favorite question faq link round
instant pressure slow cooker crockpot crock machine sous vide""")
# The last word says what something is: "turkey gravy" is a gravy.
NOT_A_MEAL = words("""sauce gravy dressing vinaigrette seasoning spice rub marinade syrup jam jelly dip frosting icing glaze crust dough broth stock drink
cocktail smoothie lemonade tea coffee latte margarita mojito sangria martini punch milk butter pesto salsa mayonnaise mayo aioli mustard ketchup relish chutney
crouton topping filling mix powder paste juice chocolate cream crumb""")
TOO_WIDE = words("""pasta casserole soup salad chicken beef pork fish seafood dessert vegetable cookie bread cake rice egg potato sandwich side snack appetizer
breakfast noodle meat bowl drink bean burger turkey prawn salmon steak tofu cheese fruit vegetarian vegan fall summer winter air fryer""")
SWEET = re.compile(r"\b(?<!pan)(?<!crab )(?<!fish )(?<!salmon )(cakes?|cupcakes?|cheesecakes?|cookies?|brownies?|blondies?|muffins?|pudding|fudge|cobbler|crumble|"
                   r"crisp|ice cream|tarts?|scones?|cinnamon rolls?|tiramisu|donuts?|doughnuts?|mousse|sweet rolls?|banana bread|truffles?|bark|macaroons?|"
                   r"(?:apple|pumpkin|pecan|cherry|key lime|chocolate|banana cream|blueberry|peach) pie)\b", re.I)
DESSERT = re.compile(r"dessert|sweet treat|baked goods|cake|cookie", re.I)
MEAL = re.compile(r"\bmain|dinner|entr[eé]e|lunch|breakfast|brunch|soup|stew|curry|supper", re.I)
OTHER = re.compile(r"\bside|appeti[sz]er|starter|snack|drink|beverage|cocktail|sauce|condiment|dressing|\bdip\b|\bbread\b|seasoning", re.I)
MEAT = re.compile(r"\b(chicken|beef|pork|bacon|ham|sausages?|turkey|lamb|veal|duck|chorizo|prosciutto|pancetta|pepperoni|salami|steak|meatballs?|fish|salmon|"
                  r"tuna|cod|tilapia|halibut|anchov\w+|shrimp|prawns?|crab|lobster|scallops?|clams?|mussels?|rib-?eyes?|sirloin|tenderloin|brisket|flank|wings|drumsticks|chops|short ribs|hot dogs?|bratwurst|kielbasa|gelatine?|lard|worcestershire|oyster)\b", re.I)
HEAT = re.compile(r"\b(heat|boil|bake|fry|oven|simmer|toast|grill|roast|microwave|cook|stove|saut[eé]|melt|pan|skillet|brown)", re.I)
# Everything that a dish can be cooked in. Two kinds of them mean that it is not a dish from one pan.
VESSELS = [re.compile(words, re.I) for words in (
    r"\b(?:skillet|frying pan|fry pan|saut[eé] pan|wok|griddle)", r"\b(?:pot|saucepan|dutch oven|stockpot)\b",
    r"\b(?:baking (?:dish|sheet|pan|tray)|sheet pan|casserole dish|roasting pan|muffin (?:tin|pan)|loaf pan|pie (?:dish|plate))")]


def slug_words(url: str) -> list[str]:
    """ "https://a.com/best-chicken-parmesan-recipe-2/" -> best, chicken, parmesan, recipe"""
    parts = [p for p in unquote(urlsplit(url).path).split("/") if p]
    return re.findall(r"[a-zà-ÿ]+", re.sub(r"\.\w{3,4}$", "", parts[-1]).lower()) if parts else []


def dish_of(url_or_name: str) -> tuple[str, str] | None:
    """The key and a readable name of the dish that an address or a name stands for. The key has the same words on every site."""
    text = slug_words(url_or_name) if "://" in url_or_name else re.findall(r"[a-zà-ÿ]+", url_or_name.lower())
    found = {w for w in dish_words(" ".join(text)) if singular(w) not in PRAISE and singular(w) not in JOINING and len(w) > 1}
    if not 1 <= len(found) <= 5 or (found <= TOO_WIDE and (len(found) == 1 or found == {"air", "fryer"})):
        return None
    kept = [w for w in text if singular(w) in JOINING or SPELLINGS.get(singular(w), singular(w)) in found]
    while kept and singular(kept[0]) in JOINING:
        kept.pop(0)
    while kept and singular(kept[-1]) in JOINING:
        kept.pop()
    return " ".join(sorted(found)), " ".join(kept).capitalize()


def is_candidate(url: str) -> bool:
    """Could this page be a real meal or something sweet? People can still add everything else by its name."""
    text = slug_words(url)
    if not text or {singular(w) for w in text} & NOT_A_DISH:
        return False
    plain = [w for w in text if w not in ("recipe", "recipes")]
    main = re.split(r" (?:with|in|and) ", " ".join(plain))[0].split()
    return bool(main) and singular(main[-1]) not in NOT_A_MEAL


def preview(page: dict, names: Names) -> dict:
    """What one page says about a dish. Good enough to choose from. The real options are calculated once the recipe is made."""
    title, steps, minutes = page["title"], " ".join(page["steps"]), page["minutes"]
    foods = [names.find(without_amount(line)) or without_amount(line).split(",")[0] for line in page["ingredients"]]
    count = len({getattr(f, "name", f) for f in foods if not getattr(f, "is_pantry", False)})
    protein, kcal, kind = page["protein"], page["kcal"], kind_of(page)
    meat = next((m[0].lower() for m in [MEAT.search(title)] if m), None)
    fits = {
        "under_20": bool(minutes) and minutes <= 20, "under_30": bool(minutes) and minutes <= 30, "few_ingredients": 0 < count <= FEW_INGREDIENTS,
        "one_pan": kind != "sweet" and sum(bool(vessel.search(steps)) for vessel in VESSELS) == 1, "air_fryer": "air fryer" in title.lower(),
        "no_cook": not HEAT.search(steps), "high_protein": bool(protein and kcal) and protein >= HIGH_PROTEIN_GRAMS and protein * 4 >= kcal * HIGH_PROTEIN_SHARE,
        "meat_free": not any(MEAT.search(line) for line in (title, *page["ingredients"])) and not any(getattr(f, "contains_meat", False) for f in foods), "something_sweet": kind == "sweet",
    }
    return {"kind": kind, "minutes": minutes, "protein": protein, "ratings": page["ratings"], "main": meat, "options": [key for key in COUNTABLE if fits[key]]}


def kind_of(page: dict) -> str:
    """ "meal", "sweet" or "other". Side dishes, drinks and sauces are "other"."""
    title, category = page["title"], page["category"]
    if SWEET.search(title) or DESSERT.search(category):
        return "sweet"
    if MEAL.search(category):
        return "meal"
    # A salad can be a dinner or something next to it. The protein tells.
    if "salad" in f"{title} {category}".lower():
        return "meal" if (page["protein"] or 0) >= 8 else "other"
    return "other" if OTHER.search(category) or (page["protein"] or 0) < 12 else "meal"


@dataclass
class Dish:
    key: str
    name: str
    sites: int
    facts: dict
    words: set[str] = field(init=False)
    head: str = field(init=False)  # What it is: "salad"

    def __post_init__(self):
        self.words = set(self.key.split())
        self.head = singular(self.name.lower().split()[-1])


def new_dishes(dishes: Iterable[Dish], known: Iterable[str]) -> list[Dish]:
    """Meals and sweet dishes that we do not have, the most common first."""
    have = [set(found[0].split()) for name in known if (found := dish_of(name))]
    return sorted((d for d in dishes if d.facts["kind"] != "other" and not any(alike(d.words, other) for other in have)),
                  key=lambda d: (-d.sites, -d.facts["ratings"], d.key))


def choose(dishes: list[Dish], have: dict[str, int], target: int, count: int) -> list[Dish]:
    """Takes the dish that fills the largest gaps, again and again. Common and well rated dishes win when two fill the same."""
    chosen, counts, seen = [], Counter({key: have.get(key, 0) for key in COUNTABLE}), Counter()
    sweets = max(1, round(count * SWEETS / BASELINE))
    left = list(dishes)

    def points(dish: Dish) -> float:
        gaps = sum(max(0, target - counts[key]) / target for key in dish.facts["options"])
        same = max(seen[dish.facts["main"]], seen[dish.head]) / (len(chosen) + 1)  # Not five salads or ten times chicken.
        return gaps + 0.15 * dish.sites + 0.2 * math.log10(dish.facts["ratings"] + 1) - 1.5 * same

    while left and len(chosen) < count:
        if sum(d.facts["kind"] == "sweet" for d in chosen) >= sweets or counts["something_sweet"] >= SWEETS:
            left = [d for d in left if d.facts["kind"] != "sweet"]
        if not left:
            break
        best = max(left, key=points)
        chosen.append(best)
        counts.update(best.facts["options"])
        seen.update({best.facts["main"], best.head})
        left = [d for d in left if not alike(d.words, best.words)]
    return chosen
