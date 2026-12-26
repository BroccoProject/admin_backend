"""Compares names of dishes and ingredients. Only words that are really the same count, nothing is guessed."""
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from domain.recipes.amounts import CONTAINERS, NUMBER, UNIT, plain

# Words that do not change what an ingredient is. Anything else that is left over means: a different ingredient.
DESCRIBING = set("""
fresh freshly large small medium big thick thin whole ripe raw organic free range free-range good quality best boneless skinless bone-in
skin-on skinned trimmed lean chopped diced minced sliced grated shredded crushed cubed peeled halved quartered torn picked washed rinsed
drained cooked uncooked cold warm hot room temperature softened melted finely roughly coarsely thinly very of the a an or and to taste for
serving garnish optional about plus more extra divided at into cut pieces piece bite-sized bite sized chunks strips cubes rounds wedges
fillets fillet florets leaves leaf sprigs sprig stalks stalk cloves clove heads head ears ear sticks stick slices slice bunch handful pinch
your favorite favourite choice low sodium low-sodium reduced reduced-sodium unsalted salted fine sea kosher flaky table coarse ground
virgin extra-virgin light pure plain regular all natural full fat full-fat store-bought homemade leftover day-old frozen thawed defrosted
dried long grain long-grain mild packed heaped level each both sides if needed as desired preferably such like
""".split())
# These do change it, so they are looked up first and never dropped.
CHANGING = {"dried", "frozen", "ground", "light", "salted", "smoked"}

STOP = set("""
the a an and with in on of for to from my our your best ever easy quick simple homemade healthy recipe recipes style perfect delicious classic
authentic super ultimate favorite favourite minute minutes min ingredient ingredients one pan pot sheet weeknight dinner lunch breakfast meal
how make made high protein low carb amazing most good great famous copycat better than takeout really so incredibly
""".split())


def singular(word: str) -> str:
    if len(word) > 4 and word.endswith("oes"):
        return word[:-2]
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("ves"):
        return word[:-3] + "f"
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def tokens(text: str) -> tuple[str, ...]:
    return tuple(singular(w) for w in re.findall(r"[a-zà-ÿ]+", plain(text)))


SPELLINGS = {"lasagna": "lasagne", "chili": "chilli", "chile": "chilli", "omelet": "omelette", "yoghurt": "yogurt", "stirfry": "stir", "stirfried": "stir",
             "fry": "fried", "barbecue": "bbq", "barbeque": "bbq", "zucchini": "courgette", "eggplant": "aubergine", "shrimp": "prawn"}


def dish_words(name: str) -> set[str]:
    words = {SPELLINGS.get(w, w) for w in tokens(name) if w not in STOP and singular(w) not in {singular(s) for s in STOP}}
    return words or set(tokens(name))


def same_name(wanted: str, title: str) -> bool:
    """Does a page with this title have the wanted dish? What comes after "with" may differ, the ingredients are compared later."""
    words = dish_words(re.split(r"\s+with\s+", wanted, flags=re.I)[0])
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
        # "canola or vegetable oil": any of the choices is fine.
        return next((key for part in re.split(r"\s+or\s+", plain(name)) if (key := self._find(part)) is not None), None)

    def _find(self, name: str) -> object | None:
        words = tokens(re.sub(r"\(.*?\)", " ", plain(name)).split(",")[0])
        for size in range(len(words), 0, -1):
            for start in range(len(words) - size + 1):
                key = self.by_words.get(words[start:start + size])
                rest = words[:start] + words[start + size:]
                if key is not None and all(self._can_be_dropped(w) for w in rest):
                    return key
        return None

    @staticmethod
    def _can_be_dropped(word: str) -> bool:
        return word in DESCRIBING_SINGULAR and word not in CHANGING

    def in_text(self, text: str) -> dict[object, tuple[str, ...]]:
        """Every ingredient that is named somewhere in a text. The longest name wins, so "peanut butter" is not butter."""
        words, found, position = tokens(text), {}, 0
        longest = max(map(len, self.by_words), default=0)
        while position < len(words):
            for size in range(min(longest, len(words) - position), 0, -1):
                name = words[position:position + size]
                if name in self.by_words:
                    found.setdefault(self.by_words[name], name)
                    position += size - 1
                    break
            position += 1
        return found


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
    text = re.sub(rf"^(?:{NUMBER}|[-/x–\s]|to\b)+", "", text)
    text = re.sub(rf"^(?:{UNIT}|{CONTAINERS})\b\.?\s*(?:of\s+)?", "", text)
    return text.strip()
