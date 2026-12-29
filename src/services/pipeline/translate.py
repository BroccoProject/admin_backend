"""Recipes in another language, mostly Polish. AI translates them line by line before the first step, so everything after it only knows English.
Code checks that every line, number and unit is still there. Review shows the original words next to ours."""
import re
from collections import Counter

from domain.recipes.amounts import NUMBER, number, plain
from services.ingredients.foods import starting_ingredients
from services.pipeline import forms
from services.pipeline.checks import problem

# Words that every English recipe has. On 1,011 saved pages at least 11 % of all words are one of these, and in other languages almost none.
ENGLISH = re.compile(r"\b(?:the|and|with|until|of|for|into|from|then|or|add|cups?|t(?:easpoons?|ablespoons?|bsp|sp)|minutes|chopped|heat|oil|salt|large|mix)\b")
# "Dwa jajka" and "pół godziny" say a number without a digit.
SPOKEN = re.compile(r"\b(?:dw[aióu]|dwie|trz|czter|pię|sześ|siedem|osiem|dziewię|dziesię|pół|półt|ćwier|kwadrans|godzin|tuzin|par[aęy]\b)", re.I)
# A spoon that stirs is no amount, so a unit only counts at the start of a line or after a number.
AMOUNT = rf"(?:^|(?<=[-–:(]\s)|(?:{NUMBER}|\bpół|\bpółtorej|\bdwie|\btrzy|\bcztery)\s*)(?:(?:płask|czubat|kopiat|duż|mał|pełn)\w+ )?"
UNITS = [(re.compile(AMOUNT + theirs), re.compile(ours), name) for theirs, ours, name in (
    (r"(?:łyżecz|lyzecz)\w*", r"\bteaspoons?\b|\btsp\b", "teaspoon"), (r"(?:łyż|lyz)(?!ecz)\w*", r"\btablespoons?\b|\btbsp\b", "tablespoon"),
    (r"szklan\w*", r"\bmetric cups?\b", "metric cup"), (r"(?:dag|dkg|deko)\b", r"(?<![a-z])(?:dag|dkg)\b", "dag"))]


def is_english(text: str) -> bool:
    words = plain(text)
    return len(ENGLISH.findall(words)) >= 0.06 * len(words.split())


def digits(text: str) -> Counter:
    """Other languages write 1,5 and mean 1.5."""
    return Counter(round(number(n), 2) for n in re.findall(NUMBER, plain(re.sub(r"(\d),(\d)", r"\1.\2", text))))


def mistake(theirs: str, ours: str | None) -> str | None:
    """What code can see without knowing the language."""
    if not ours:
        return "it is missing"
    before, after = digits(theirs), digits(ours)
    if lost := before - after:
        return f"the number {min(lost):g} is missing"
    # "Łyżka oliwy" can become "1 tablespoon olive oil", but nobody may invent an amount.
    if (new := after - before) and set(new) != {1.0} and not SPOKEN.search(theirs):
        return f"the number {max(new):g} is not in the original"
    for unit, english, name in UNITS:
        if len(unit.findall(plain(theirs))) > len(english.findall(plain(ours))):
            return f"it has to say {name}"
    return None


async def translated(lines: list[str], ask) -> tuple[dict[str, str], list[dict]]:
    """Every line with its translation. The first one is the name of the dish. What is still wrong after a second try is a question for a person."""
    lines = list(dict.fromkeys(lines))
    prompt = "\n".join(["Foods on our list: " + ", ".join(i.name for i in starting_ingredients()), "", "Lines to translate:", *(f"[{n}] {line}" for n, line in enumerate(lines, 1))])

    async def attempt(text: str) -> tuple[dict[str, str], dict[str, str]]:
        answer = await ask(forms.Translation, "translate", forms.TRANSLATE, text)
        ours = {line.number: re.sub(r"\s+", " ", line.text).strip() for line in answer.translated}
        made = {line: ours.get(n, "") for n, line in enumerate(lines, 1)}
        return made, {line: why for line, new in made.items() if (why := mistake(line, new))}

    made, wrong = await attempt(prompt)
    if wrong:
        again, still = await attempt("\n".join([prompt, "", "An earlier answer had these mistakes. Avoid them:", *(f"[{lines.index(line) + 1}] {why}" for line, why in wrong.items())]))
        if len(still) < len(wrong):
            made, wrong = again, still
    problems = [problem("translation", f"'{line[:80]}' became '{made[line][:80]}', but {why}") for line, why in list(wrong.items())[:5]]
    return {line: new or line for line, new in made.items()}, problems
