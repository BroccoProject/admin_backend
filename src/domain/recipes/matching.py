"""Compares names of dishes and ingredients. Only words that are really the same count, nothing is guessed."""
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from domain.recipes.amounts import CONTAINERS, NUMBER, UNIT, plain
from domain.recipes.british import british

# Words that do not change what an ingredient is. Anything else that is left over means: a different ingredient.
DESCRIBING = set("""
fresh freshly large small medium big thick thin whole ripe raw organic free range free-range good quality best boneless skinless bone-in
skin-on skinned trimmed lean chopped diced minced sliced grated shredded julienned crushed cubed peeled halved quartered torn picked washed rinsed
drained cooked uncooked cold warm hot room temperature softened melted finely roughly coarsely thinly very of the a an or and to taste for
serving garnish optional about plus more extra divided pitted cracked crumbled shaved squeezed toasted unsweetened heaping scant heaped lightly loosely prepared
beaten unbleached filtered cored seeded deseeded creamy smooth medium-sized ribbed old fashioned block link links filets filet at into cut pieces piece bite-sized bite sized chunks strips cubes rounds wedges
fillets fillet florets leaves leaf sprigs sprig stalks stalk cloves clove heads head ears ear sticks stick slices slice bunch handful pinch
your favorite favourite choice low sodium low-sodium reduced reduced-sodium unsalted salted fine sea kosher flaky table coarse ground
virgin extra-virgin light pure plain regular all natural full fat full-fat store-bought homemade leftover day-old frozen thawed defrosted
dried long grain long-grain mild packed heaped level each both sides if needed as desired preferably such like less
""".split())
# These do change it, so they are looked up first and never dropped.
CHANGING = {"dried", "frozen", "ground", "light", "salted", "smoked"}

STOP = set("""
the a an and with in on of for to from my our your best ever easy quick simple homemade healthy recipe recipes style perfect delicious classic
authentic super ultimate favorite favourite minute minutes min ingredient ingredients one pan pot sheet weeknight dinner lunch breakfast meal
how make made high protein low carb amazing most good great famous copycat better than takeout really so incredibly
""".split())


# Only the s goes. Not "cooky" like "berries" and "berry", and not "olif" like "leaves" and "leaf".
ONLY_S = {"cookies", "brownies", "blondies", "smoothies", "veggies", "olives", "chives", "cloves", "endives"}


def singular(word: str) -> str:
    if word in ONLY_S:
        return word[:-1]
    if len(word) > 4 and word.endswith("oes"):
        return word[:-2]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("ves"):
        return word[:-3] + "f"
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


WORD = re.compile(r"\d+(?=%)|[a-zà-ÿ]+")


def tokens(text: str) -> tuple[str, ...]:
    return tuple(singular(w) for w in WORD.findall(plain(text)))


SPELLINGS = {"lasagna": "lasagne", "chili": "chilli", "chile": "chilli", "omelet": "omelette", "yoghurt": "yogurt", "stirfry": "stir", "stirfried": "stir",
             "fry": "fried", "barbecue": "bbq", "barbeque": "bbq", "zucchini": "courgette", "eggplant": "aubergine", "shrimp": "prawn"}


def dish_words(name: str) -> set[str]:
    name = british(name, name=True)  # "Ground beef tacos" are "Beef mince tacos".
    words = {SPELLINGS.get(w, w) for w in tokens(name) if w not in STOP and singular(w) not in {singular(s) for s in STOP}}
    return words or set(tokens(name))


def alike(a: set[str], b: set[str]) -> bool:
    """Are two dishes too close to have both? Wings and a whole chicken from the air fryer are not."""
    machine = {"air", "fryer"}
    if machine <= a and machine <= b:
        a, b = a - machine or a, b - machine or b
    return len(a & b) / len(a | b) >= 0.6


def same_name(wanted: str, title: str) -> bool:
    """Does a page with this title have the wanted dish? What comes after "with" may differ, the ingredients are compared later."""
    words = dish_words(re.split(r"\s+with\s+", wanted, flags=re.I)[0])
    first, named = tokens(wanted)[:1], tokens(title)
    if any(a == "breakfast" and (b,) == first for a, b in zip(named, named[1:])):  # A breakfast burrito is another dish than a burrito.
        return False
    return len(words & dish_words(title)) >= 0.6 * len(words) or "".join(tokens(wanted)) in "".join(tokens(title))


@dataclass
class Match:
    key: object
    exact: bool


@dataclass
class Names:
    """All names of all ingredients. One name belongs to one ingredient."""
    by_words: dict[tuple[str, ...], object] = field(default_factory=dict)

    @classmethod
    def build(cls, ingredients: Iterable[tuple[object, str, list[str]]]) -> "Names":
        names = cls()
        for key, name, aliases in ingredients:
            for text in (name, *aliases):
                names.by_words.setdefault(tokens(text), key)
        return names

    def find(self, name: str) -> object | None:
        """The ingredient with this name, or None. "boneless chicken breast" is chicken breast, "chicken stock" is not chicken."""
        # "canola or vegetable oil": any of the choices is fine. What is in brackets only describes: "1 pepper (red, yellow or orange)".
        choices = re.split(r"\s+(?:and/)?or\s+|(?<=[a-z])/(?=[a-z])", re.sub(r"\(.*?(?:\)|$)", " ", plain(name)))
        if re.search(r"\b(?:broth|stock)\b", choices[-1]) and "water" not in choices[0]:  # With vegetable stock more people can eat it.
            choices.sort(key=lambda choice: "vegetable" not in choice)
        for part, following in zip(choices, [*choices[1:], ""]):
            if following and all(map(self._can_be_dropped, tokens(part))):  # "Shaved or grated parmesan"
                continue
            # "olive or vegetable oil" is olive oil and not olives, and "vegetable or chicken broth" is vegetable broth. "rice or noodles" stays rice.
            shared = tokens(following.split(",")[0])
            longer = self._find(f"{part} {shared[-1]}") if len(shared) > 1 else None
            if (key := longer if longer is not None else self._find(part)) is not None:
                return key
        return None

    def _find(self, name: str) -> object | None:
        parts = IN_WATER.sub("", name).split(",")
        while len(parts) > 1 and all(self._can_be_dropped(w) for w in tokens(parts[0])):  # "boneless, skinless chicken breast"
            parts.pop(0)
        words = tokens(parts[0])
        for size in range(len(words), 0, -1):
            for start in range(len(words) - size + 1):
                key = self.by_words.get(words[start:start + size])
                rest = words[:start] + words[start + size:]
                if key is not None and all(self._can_be_dropped(w) for w in rest):
                    return key
        return self.by_words.get(tuple(w for w in words if not self._can_be_dropped(w)))  # "nonfat plain Greek yogurt"

    @staticmethod
    def _can_be_dropped(word: str) -> bool:
        return word.isdigit() or word in DESCRIBING_SINGULAR and word not in CHANGING  # The number is from "93% lean beef mince".

    def in_text(self, text: str) -> dict[object, tuple[str, ...]]:
        """Every ingredient that is named somewhere in a text."""
        found = {}
        for key, name, _, _ in self.places(plain(text)):
            found.setdefault(key, name)
        return found

    def places(self, text: str) -> list[tuple[object, tuple[str, ...], int, int]]:
        """Every ingredient in a plain text, with its name and where that starts and ends. The longest name wins, so "peanut butter" is not butter."""
        parts = list(WORD.finditer(text))
        words, found, position = [singular(part[0]) for part in parts], [], 0
        longest = max(map(len, self.by_words), default=0)
        while position < len(words):
            for size in range(min(longest, len(words) - position), 0, -1):
                name = tuple(words[position:position + size])
                if name in self.by_words:
                    found.append((self.by_words[name], name, parts[position].start(), parts[position + size - 1].end()))
                    position += size - 1
                    break
            position += 1
        return found


IN_WATER = re.compile(r"\s+in (?:(?:its|their|own|natural|salted|spring) )*(?:water|brine|juices?)\b")  # A can of tuna or beans.
DESCRIBING_SINGULAR = {singular(part) for word in DESCRIBING for part in word.split("-")}


COOKED = re.compile(r"\b(?:pre-?cooked|cooked|leftover|day-old|rotisserie)\b")
RAW = re.compile(r"\b(?:raw|dry|uncooked)\b", re.I)


def is_cooked(line: str) -> bool:
    """ "4 cups cooked rice" is weighed cooked. "200 g rice, cooked" is weighed raw and cooked afterwards."""
    return bool(COOKED.search(without_amount(line).split(",")[0]))


def without_amount(line: str) -> str:
    """The rest of an ingredient line, for comparing pages before AI has read them."""
    text = plain(line)
    text = re.sub(r"\(.*?\)", " ", text)
    for _ in range(4):  # "2 28 oz cans tomatoes", "1 cup + 2 tablespoons milk". The 2 of "2% milk" stays.
        shorter = re.sub(rf"^(?:(?!\d+(?:\.\d+)?\s*%){NUMBER}|[-/x–+\s]|(?:to|plus|heaping|scant|half (?:of )?an?)\b)+", "", text)
        shorter = re.sub(rf"^(?!whole\b)(?:{UNIT}|{CONTAINERS})\b\.?\s*(?:of\s+)?", "", shorter)
        if shorter == text:
            break
        text = shorter
    return text.strip()
