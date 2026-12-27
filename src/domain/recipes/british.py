"""Our ingredient list is in British English, so the cards are too. A fixed list does it, because AI would forget some words."""
import re

# Foods, also for the name of a dish. The key is a pattern. Plurals are entries of their own where the words differ.
FOODS = {
    r"cilantro(?: \((?:fresh )?coriander(?: leaves)?\))?": "coriander", r"(?:green onion|scallion)(s?)": r"spring onion\1", r"zucchinis": "courgettes", r"zucchini": "courgette",
    r"eggplant(s?)": r"aubergine\1", r"corn ?starch": "cornflour", r"an arugula": "a rocket", r"arugula": "rocket", r"ground (beef|pork|turkey|chicken|lamb|veal)": r"\1 mince",
    r"ground meat": "mince", r"(?:powdered|confectioners'?) sugar": "icing sugar", r"baking soda": "bicarbonate of soda", r"all[- ]purpose flour": "plain flour",
    r"garbanzo beans?": "chickpeas", r"(?:crushed )?red pepper flakes": "chilli flakes", r"chil(?:i|e)": "chilli", r"chil(?:ie|i|e)s": "chillies",
    r"lasagna(s?)": r"lasagne\1", r"omelet(s?)": r"omelette\1",
}
# Tools and the rest. "Sheet pan chicken" keeps its name.
KITCHEN = {
    r"broth(s?)": r"stock\1", r"grill \(broiler\)": "grill", r"a broiler": "an oven grill", r"broiler(s?)": r"oven grill\1", r"broil(s|ed|ing)?": r"grill\1",
    r"(?:frying )?pan (?:or |\()skillet\)?": "frying pan", r"skillet(s?)": r"frying pan\1", r"(?:baking sheet|cookie sheet|sheet pan)(s?)": r"baking tray\1",
    r"parchment(?: paper)?": "baking paper", r"wax(?:ed)? paper": "greaseproof paper", r"plastic wrap": "cling film", r"a few paper towels": "some kitchen paper", r"(?:a )?paper towels?": "kitchen paper",
    r"flavor(\w*)": r"flavour\1", r"color(s|ed|ful)?": r"colour\1", r"liter(s?)": r"litre\1",
}
# "Cook the shrimp until pink" has several prawns, and "shrimp salad" has the word in front of another one.
SHRIMP = re.compile(r"(\b(?:a|an|one|each|every|per)\s+(?:\w+\s+)?)?\bshrimps?\b(?=(\s+[a-z]+)?)", re.I)
AFTER_SEVERAL = set("""and or with in into to on onto from for until over is are at as if by then so but while when the a off out back aside through turn turns look looks
    cook cooks curl sit stand rest cool soak marinate drain has have should will can go goes stay stays evenly well again first dry lightly gently""".split())


def _pattern(words: dict[str, str]) -> list[tuple[re.Pattern, str]]:
    return [(re.compile(rf"\b{old}(?!\w)", re.I), new) for old, new in words.items()]


IN_NAMES, ON_CARDS = _pattern(FOODS), _pattern(KITCHEN)


def british(text: str, name: bool = False) -> str:
    """The same text with British words. With "name" it is the name of a dish."""
    def prawns(match: re.Match) -> str:
        following = (match[2] or "").strip().lower()
        word = "prawn" if match[1] or following and following not in AFTER_SEVERAL else "prawns"
        return (match[1] or "") + (word.capitalize() if match[0][len(match[1] or "")].isupper() else word)

    for pattern, new in IN_NAMES if name else [*IN_NAMES, *ON_CARDS]:
        text = pattern.sub(lambda m, new=new: (lambda word: word[:1].upper() + word[1:] if m[0][0].isupper() else word)(m.expand(new).replace("None", "")), text)
    return SHRIMP.sub(prawns, text)
