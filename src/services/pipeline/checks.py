"""Compares what AI wrote with the page. Only code, so the same input always gives the same result."""
import re

from domain.recipes.amounts import DURATION, TEMPERATURE, numbers, plain, read_amount, read_other, read_temperature, read_time
from domain.recipes.matching import tokens
from services.pipeline.forms import CardsDraft, Facts

PLACEHOLDER = re.compile(r"\{(\w+)\}")
LONGEST_COPY = 9  # words in a row

CHECKS = {
    "dish": ("The same dish is on at least 3 sites", "Code"),
    "quotes": ("Every quote is on the page and nothing is missing", "Code"),
    "numbers": ("Every number is in its quote", "Code"),
    "time": ("The time is close to the other recipes", "Code"),
    "match": ("Every ingredient name is known", "Code"),
    "unlisted": ("The steps use nothing that is not listed", "Code"),
    "cards": ("Every time, temperature and ingredient is on a card", "Code"),
    "copy": ("The text is not too close to the page", "Code"),
    "compare": ("Cards and page say the same", "AI, can only flag"),
    "similar": ("There is no similar recipe in the library", "Code"),
}


def problem(check: str, text: str, **more) -> dict:
    return {"key": f"{check}: {text}", "check": check, "text": text, "solved": False, **more}


def _inside(small: str, large: str) -> bool:
    return plain(small).strip(" .-") in plain(large)


def _time_numbers(quote: str) -> set[float]:
    """Numbers in a quote that are a time or a temperature."""
    text = plain(quote)
    found = [n for a, b, _ in DURATION.findall(text) + TEMPERATURE.findall(text) for n in (a, b) if n]
    return {value for n in found for value in numbers(n)}


def without_marks(quote: str) -> str:
    """Without the dash, box or number in front of a line. "1. Heat the oil" has no amount in it."""
    return re.sub(r"^\s*(?:[^\w\s(¼-¾⅐-⅞]+\s*|\d+[.)]\s+(?=\D))+", "", quote).strip()


def tidy_quotes(facts: Facts) -> Facts:
    for fact in [*facts.ingredients, *facts.steps]:
        fact.quote = without_marks(fact.quote)
    return facts


def fact_problems(facts: Facts, text: str, page: dict) -> list[dict]:
    found = []
    for kind, entries in (("ingredient", facts.ingredients), ("step", facts.steps)):
        found += [problem("quotes", f"This {kind} is not on the page: '{e.quote[:80]}'") for e in entries if not _inside(e.quote, text)]
    for line in page.get("ingredients", []):
        if not any(_inside(f.quote, line) or _inside(line, f.quote) for f in facts.ingredients):
            found.append(problem("quotes", f"This ingredient was left out: '{line[:80]}'"))
    for number, line in enumerate(page.get("steps", []), 1):
        if not any(_inside(f.quote, line) or _inside(line, f.quote) for f in facts.steps):
            found.append(problem("quotes", f"Step {number} of the page was left out"))
    for fact in facts.ingredients:
        if fact.amount and not numbers(fact.amount) <= numbers(fact.quote):
            found.append(problem("numbers", f"'{fact.amount} {fact.unit or ''} {fact.name}' does not fit '{fact.quote[:60]}'"))
    for number, fact in enumerate(facts.steps, 1):
        values = [*fact.times, *fact.temperatures, *fact.other_numbers]
        found += [problem("numbers", f"Step {number}: '{v}' is not in the page's sentence") for v in values if not numbers(v) <= numbers(fact.quote)]
        found += [problem("numbers", f"Step {number}: '{v}' is not a time") for v in fact.times if not read_time(v)]
        found += [problem("numbers", f"Step {number}: '{v}' is not a temperature") for v in fact.temperatures if not read_temperature(v)]
        known = {n for v in values for n in numbers(v)}
        if missing := _time_numbers(fact.quote) - known:
            found.append(problem("numbers", f"Step {number}: a time or temperature with {min(missing):g} was left out"))
    return found


def clean_facts(facts: Facts, page: dict) -> dict:
    """The facts in the form the next steps use. Amounts, times and temperatures are read by code from the quotes."""
    quotes = [f.quote for f in facts.ingredients]
    ingredients = []
    for fact in facts.ingredients:
        shared = quotes.count(fact.quote) > 1
        amount = None if shared and not fact.amount else read_amount(fact.quote)
        amount = amount or (read_amount(f"{fact.amount} {fact.unit or ''} {fact.name}") if fact.amount else None)
        ingredients.append({"name": fact.name.strip(), "amount": amount[0] if amount else None, "unit": amount[1] if amount else None,
                            "prep": fact.prep, "quote": fact.quote, "unclear": bool(fact.amount) and not amount})
    steps, counters = [], {"t": 0, "c": 0, "n": 0}

    def slots(mark: str, values: list[str], read, quote: str) -> list[dict]:
        result = []
        for value in values:
            if (known := read(value)) and numbers(value) <= numbers(quote):
                counters[mark] += 1
                seconds, label = known if isinstance(known, tuple) else (None, known)
                result.append({"id": f"{mark}{counters[mark]}", "value": seconds, "label": label})
        return result

    for fact in facts.steps:
        cue = fact.done_when
        if cue:
            words = set(tokens(cue))
            cue = cue if len(words & set(tokens(fact.quote))) >= 0.6 * len(words) else None
        steps.append({"action": fact.action, "quote": fact.quote, "done_when": cue,
                      "times": slots("t", fact.times, read_time, fact.quote), "temperatures": slots("c", fact.temperatures, read_temperature, fact.quote),
                      "others": slots("n", fact.other_numbers, read_other, fact.quote)})

    def value(given, fact) -> int | None:
        if given:
            return given
        return round(fact.value) if fact.value and fact.quote and _inside(fact.quote, page.get("text", "")) else None

    return {"ingredients": ingredients, "steps": steps, "servings": value(page["servings"], facts.servings),
            "minutes": value(page["minutes"], facts.total_minutes)}


def slots_of(facts: dict) -> dict[str, dict]:
    return {slot["id"]: slot for step in facts["steps"] for kind in ("times", "temperatures", "others") for slot in step[kind]}


def longest_copy(text: str, source: str) -> str:
    """The longest row of words that is the same in both texts."""
    a, b = plain(text).split(), plain(source).split()
    lengths, best, end = [0] * (len(b) + 1), 0, 0
    for i, word in enumerate(a, 1):
        previous = 0
        for j, other in enumerate(b, 1):
            previous, lengths[j] = lengths[j], previous + 1 if word.strip(".,;") == other.strip(".,;") else 0
            if lengths[j] > best:
                best, end = lengths[j], i
    return " ".join(a[end - best:end])


def card_problems(draft: CardsDraft, facts: dict) -> list[dict]:
    slots, found = slots_of(facts), []
    texts = [f"{card.title} {card.text} {card.done_when or ''}" for card in draft.cards]
    used = {name for text in texts for name in PLACEHOLDER.findall(text)}
    for number, (card, text) in enumerate(zip(draft.cards, texts), 1):
        if unknown := set(PLACEHOLDER.findall(text)) - slots.keys():
            found.append(problem("cards", f"Card {number} uses {{{sorted(unknown)[0]}}}, which does not exist"))
        if typed := numbers(PLACEHOLDER.sub(" ", text)):
            found.append(problem("cards", f"Card {number} has a typed number: {min(typed):g}"))
        for step in card.from_steps:
            if 1 <= step <= len(facts["steps"]):
                copied = longest_copy(PLACEHOLDER.sub(" ", card.text), facts["steps"][step - 1]["quote"])
                if len(copied.split()) >= LONGEST_COPY:
                    found.append(problem("copy", f"Card {number} copies the page: '{copied}'"))
    for name in sorted(slots.keys() - used):
        if name[0] != "n":
            found.append(problem("cards", f"No card has {{{name}}} ({slots[name]['label']})"))
    listed = {i for card in draft.cards for i in card.ingredients}
    for index, item in enumerate(facts["ingredients"], 1):
        if index not in listed:
            found.append(problem("cards", f"No card uses ingredient {index} ({item['name']})"))
    covered = {i for card in draft.cards for i in card.from_steps}
    for index in range(1, len(facts["steps"]) + 1):
        if index not in covered:
            found.append(problem("cards", f"Step {index} of the page is on no card"))
    return found


def fill_in(text: str, slots: dict[str, dict]) -> str:
    """Replace the placeholders. This is the only way a number gets into a card."""
    text = PLACEHOLDER.sub(lambda m: slots[m[1]]["label"] if m[1] in slots else "", text)
    text = re.sub(r"\b(minutes?|seconds?|hours?|°C)(?:\s+(?:minutes?|seconds?|hours?|°C|degrees))+\b", r"\1", text)
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s+", " ", text)).strip()
