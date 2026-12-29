"""Temperatures at which food is safe, from the official US table at foodsafety.gov. Code adds them, never AI."""
import re

from domain.recipes.amounts import TEMPERATURE, plain, read_temperature
from domain.recipes.matching import SPELLINGS, tokens

MINCED = ("mince", "ground", "sausage", "burger", "meatball", "bratwurst", "chorizo")
# Food group, words in the name, degrees, and what to check when it is whole or cut into pieces.
RULES = (
    ("poultry", MINCED, 74, "74 °C inside, with no pink left.", None),
    ("poultry", (), 74, "74 °C in the thickest part, with no pink left.", "74 °C in the largest piece, with no pink left."),
    ("meat", MINCED, 71, "71 °C inside, with no pink left.", None),
    ("meat", (), 63, "63 °C in the thickest part. Then let it rest for 3 minutes.", "63 °C in the largest piece."),
    ("fish", (), 63, "not see-through any more, and easy to pull apart with a fork.", None),
    ("seafood", (), 63, "firm, and not see-through any more.", None),
)
# Cooked or cured in the shop. Bacon is cured too, and everybody sees when it is crisp.
READY_TO_EAT = re.compile(r"\b(?:smoked|canned|tinned|(?:pre-?)?cooked|rotisserie|deli|leftover|pickled|cured|dried|spanish|jerky|ham|prosciutto|salami|pepperoni|mortadella"
                          r"|bresaola|pastrami|corned beef|bacon|pancetta|guanciale|lardons?|hot dogs?|frankfurters?|kielbasa|crab (?:meat|sticks?)|surimi|anchov(?:y|ies)"
                          r"|sardines?|lox|roe|caviar|stock|broth|gelatine?|carcass)\b")
IN_PIECES = re.compile(r"\b(?:strips?|diced|cubed?|cubes|chunks|sliced|slices|thinly|bite[- ]sized?|(?:cut|chopped) into)\b", re.I)


def rule_for(name: str, group: str | None, line: str = "") -> tuple[int, str] | None:
    """What makes this ingredient safe, or None when it does not have to be cooked. "line" is how the page lists it."""
    name = name.lower()
    if READY_TO_EAT.search(name) or READY_TO_EAT.search(re.split(r",|\(|\bor\b", plain(line))[0]):
        return None
    for rule_group, words, degrees, whole, pieces in RULES:
        if group == rule_group and (not words or any(word in name for word in words)):
            return degrees, f"Check the {name}: {pieces if pieces and IN_PIECES.search(line) else whole}"
    return None


def hides_raw(name: str, food: str, group: str | None) -> bool:
    """Is "name" raw food and "food" ready to eat? "Chicken" must never become another name of cooked chicken, because then nobody checks if it gets hot enough."""
    return bool(rule_for(name, group)) and not rule_for(food, group)


def inside(text: str | None) -> int | None:
    """The temperature inside the food that a text names. Ovens and oil are hotter than 100 °C."""
    known = read_temperature(text or "")
    return known[0] if known and 40 <= known[0] <= 100 else None


def stays_raw(name: str, group: str | None, line: str = "") -> bool:
    """Must somebody look at it when no card cooks it? Not for "shrimp, cooked and peeled", and chorizo is often sold ready to eat."""
    return bool(rule_for(name, group, line)) and not re.search(r"cooked|chorizo", f"{name} {line}", re.I)


def raise_low(text: str, degrees: int) -> str:
    """Lower temperatures from the page are replaced, also "between 70 °C and 72 °C"."""
    def higher(match: re.Match) -> str:
        return match[0] if int(match[2] or match[1]) >= degrees or int(match[1]) < 40 else f"{degrees} °C"
    raised = re.sub(r"(?:between )?\b(\d+)(?: °C)?(?:\s*(?:–|-|to|and)\s*(\d+))? °C", higher, text)
    # "For medium rare" is not true any more.
    return raised if raised == text else re.sub(r"\bfor (?:medium[- ]rare|rare|medium[- ]well|medium|well[- ]done),?\s+(?!heat)|\s+for (?:medium[- ]rare|rare|medium)(?=[.!;])", "", raised, flags=re.I)


HEATS = re.compile(r"\b(?:heat|boil|bake|fry|simmer|toast|grill|roast|microwave|cook|saut[ée]|melt|sear|brown(?! (?:sugar|rice|bread))|broil|poach|steam|barbecue)(?:ing|s)?\b"
                   r"|\boven\b|\bcooker\b|\bsizzl|\bair[- ]?fr", re.I)
# "While the chicken cooks, slice the onion" is about the onion.
NO_HEAT = re.compile(r"\b(?:while|once|when|after|as soon as)\b[^,.!]*[,.!]|\b(?:off|from|out of)(?: the)? (?:heat|oven|pan|grill|stove|air fryer|pot)\b|\bpre-?heat\b[^.!]*"
                     r"|\bstops?\b[^.!]*\bcook\w*", re.I)
MEANWHILE = re.compile(r"\b(?:while|as)\b[^,.!]*[,.!]", re.I)  # "While the salmon bakes, boil the sauce" does not cook the salmon.
WAITS = re.compile(r"\b(?:marinat|chill|refrigerat|fridge|freez|soak|rest|cool|brine|set aside)", re.I)
# "You can eat them like this, or bake them first."
MAYBE = re.compile(r"\byou can\b[^.!]*|[^.!,;]*\bif you (?:like|want|prefer)\b[^.!]*", re.I)
MIXED = re.compile(r"\b(?:mix(?!ture)|combine|shape|form|roll|stuff|knead|blend|press|thread|fill)\w*", re.I)
SHAPES = re.compile(r"\b(?:loaf|loaves|meatloaf|(?:meat)?balls?|patty|patties|burgers?|kebabs?|skewers?|dumplings?|nuggets?|fritters?|cakes?|rolls?|parcels?|mixture|filling)\b", re.I)


# "If the skin is still soft, grill it for 2 minutes." The food has to be safe without this card.
RETURNED = re.compile(r"\b(?:put|add|place|stir|nestle|move)\b[^.]*\bback\b|\breturn\b", re.I)  # Seared meat goes back into the sauce, and the next card cooks it.
OPTIONAL_CARD = re.compile(r"^(?:this (?:part|step) is optional|optional\b|if (?:you|the|your|they|it)\b)|\bskip this\b", re.I)

# "Take the salmon out of the pan. Melt the butter." After this the salmon is gone.
TAKEN_OUT = re.compile(r"\b(?:take|remove|lift|move|transfer|scoop)\b[^.!]*\b(?:out|off|from|to|onto|aside)\b", re.I)
# "Move the salmon to the tray. Bake it." There it still gets hot.
TO_THE_HEAT = re.compile(r"(?:\b(?:to|onto) (?:(?:the|an?|your|this) )?(?:[\w-]+ ){0,2}?(?:tray|sheet|pan|skillet|wok|pot|grill|oven|dish|air fryer|basket|tin)\b)", re.I)


def cooks(card: dict, name: str = "") -> bool:
    """Does this card heat something? With a name: does it heat this food?"""
    text = card["instruction"]
    gone = next((m.start() for m in TAKEN_OUT.finditer(text) if name and mentions(m[0], name) and not TO_THE_HEAT.match(text, text.rfind(" ", 0, m.end()) + 1)), None)
    text = NO_HEAT.sub(" ", text[:gone])
    return bool(HEATS.search(text)) or gone != 0 and bool(card["duration_seconds"]) and not WAITS.search(text)


def cooking_cards(cards: list[dict], using: list[int], name: str = "") -> list[dict]:
    """The cards where a raw food gets hot. "using" are the cards that name it. After that it can be called a loaf or meatballs."""
    using = [i for i in using if not OPTIONAL_CARD.search(cards[i]["instruction"])] or using
    if not using:
        return []

    def sure(card: dict) -> bool:
        text = MAYBE.sub(" ", card["instruction"])
        return not OPTIONAL_CARD.search(card["instruction"]) and (text == card["instruction"] or cooks({**card, "instruction": text, "duration_seconds": None}, name))

    hot, last = [cards[i] for i in using if cooks(cards[i], name)], using[-1]
    hot = [c for c in hot if sure(c)] or hot
    later = [c for c in cards[last + 1:] if cooks(c)]
    if hot and cards[last] not in hot and RETURNED.search(cards[last]["instruction"]) and (after := next((c for c in later if sure(c)), None)):
        return [*hot, after]
    if later and (not hot or MIXED.search(cards[last]["instruction"])):
        shaped = [c for c in later if SHAPES.search(f"{c.get('title', '')} {NO_HEAT.sub(' ', c['instruction'])}")]
        shaped = [c for c in shaped if sure(c)] or shaped
        return shaped or hot or [next((c for c in later if c["duration_seconds"]), later[0])]
    return hot


def add_cue(done_when: str | None, degrees: int, sentence: str) -> str:
    """Keep the page's own cue, and add the safe temperature if it does not name one that is high enough."""
    if (inside(done_when) or 0) >= degrees:
        return done_when
    if "see-through" in sentence and not inside(done_when) and re.search(r"see[- ]through|opaque|flak", done_when or "", re.I):
        return done_when  # It already says how fish looks when it is done.
    # A sentence with a lower temperature would contradict the safe one, so it goes.
    kept = " ".join(s for s in re.split(r"(?<=[.!?])\s+", done_when or "") if s and not inside(s))
    return f"{kept.rstrip('. ')}. {sentence}" if kept else sentence


# In "ground beef" and "white fish" these words do not say what it is.
NO_NAME = set("ground white red dark fresh raw lean whole large king tiger boneless skinless bone skin".split())
# "Chop the garlic" is not about pork chops.
ALSO_VERBS = {"chop", "mince", "roast", "fillet"}


# What people write instead of a temperature. The first can only be about meat, the last also about a soup.
MEAT_IS_DONE = re.compile(r"\b(?:no|not|no longer|no more|isn't|without(?: any)?) pink\b|\bjuices? (?:run|runs|are|is) clear\b", re.I)
COOKED_THROUGH = re.compile(r"\bcooked (?:all the way |right )?through\b", re.I)
HOT = re.compile(r"\b(?:piping|steaming) hot\b|\b(?:hot|heated) (?:all the way |right )?through\b", re.I)
SAFE_FISH = re.compile(r"\bsee[- ]through\b|\bopaque\b|\bflak|\bfirm\b|\bpull apart\b", re.I)
# "Warm the milk to 80 °C" says nothing about the chicken on the same card.
LIQUID = re.compile(r"\b(?:milk|water|cream|oil|butter|stock|broth|syrup|sugar|caramel|custard|sauce)\b", re.I)


def _sentences(text: str | None) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", text or "")


def _hot_enough(sentence: str, degrees: int, food: str) -> bool:
    found = [known[0] for m in TEMPERATURE.finditer(plain(sentence)) if (known := read_temperature(m[0])) and known[0] < 100]
    return max(found, default=0) >= degrees and (not LIQUID.search(sentence) or mentions(sentence, food))


def says_when_safe(cards: list[dict], using: list[int], hot: list[dict], degrees: int, group: str | None, food: str, others: list[str]) -> bool:
    """Does a card say how to see that this food is safe? A cue only counts for the food it is about: a soup that is piping hot proves nothing about the chicken.
    "using" are the cards that name the food, "hot" those that cook it, and "others" the other raw foods of the recipe."""
    fish = group in ("fish", "seafood")

    def sure(sentence: str) -> bool:
        return bool(_hot_enough(sentence, degrees, food) or MEAT_IS_DONE.search(sentence) or COOKED_THROUGH.search(sentence) or fish and SAFE_FISH.search(sentence))

    for number, card in enumerate(cards):
        text, cue = _sentences(card["instruction"]), _sentences(card["done_when"])
        if card in hot:
            said = any(sure(s) or HOT.search(s) for s in text + cue)
        elif number in using:  # "Rest the chicken. It has to be 74 °C inside."
            said = any(sure(s) for s in cue) or any(sure(s) and mentions(s, food) for s in text)
        else:  # "Simmer everything until the juices run clear" is about the chicken when nothing else is raw.
            alone = using and number > using[0] and cooks(card) and not any(mentions(card["instruction"], other) for other in others)
            said = alone and any(MEAT_IS_DONE.search(s) for s in text + cue)
        if said:
            return True
    return False


def missing_cue(name: str, group: str | None, note: str, wider: str, cards: list[dict], own: bool, others: list[str]) -> str | None:
    """The sentence that a recipe still needs, because no card says how to see that this meat or fish is safe. "wider" is chicken for a chicken thigh.
    Sushi has no card that cooks the fish. For imports Review asks about that. In an own recipe only poultry and minced meat are never meant to be raw."""
    rule = rule_for(name, group, note)
    if not rule:
        return None
    food = f"{name} {wider}"
    using = [i for i, c in enumerate(cards) if name in c["names"] or mentions(f"{MEANWHILE.sub(' ', c['instruction'])} {c['done_when']}", food)]
    hot = cooking_cards(cards, using, food)
    if says_when_safe(cards, using, hot, rule[0], group, food, others):
        return None
    always = own and (group == "poultry" or any(word in name.lower() for word in MINCED))
    return rule[1] if always or hot else None


def mentions(text: str, food: str) -> bool:
    """Does a card talk about this meat or fish? Shrimp are prawns."""
    words = {SPELLINGS.get(w, w) for w in tokens(food)} - NO_NAME
    found = words & {SPELLINGS.get(w, w) for w in tokens(text)}
    return bool(found - ALSO_VERBS) or any(re.search(rf"\b(?:the|each|both|your|a) {w}s?\b|\b{w}s\b", plain(text)) for w in found)
