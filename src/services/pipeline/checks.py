"""Compares what AI wrote with the page. Only code, so the same input always gives the same result."""
import math
import re
from collections import Counter

from domain.recipes.amounts import (
    DURATION, NO_SCALE, NUMBER, TEMPERATURE, VAGUE, in_centimetres, numbers, plain, read_amount, read_other, read_temperature, read_time, usual_scale,
)
from domain.recipes.british import british
from domain.recipes.matching import tokens
from domain.recipes.models import MOST_MINUTES, MOST_PORTIONS
from services.pipeline.forms import CardsDraft, Differences, Facts
from services.pipeline.pages import groups_in_text, portions

PLACEHOLDER = re.compile(r"\{(\w+)\}")
QUARTERS = {"25": "¼", "5": "½", "75": "¾"}
LONGEST_COPY = 9  # words in a row
# Problems in the text of the cards. AI can fix these, the others need a person.
FIXABLE = ("cards", "copy", "compare")

# What a sentence is about. Only what is left over has to be on the ingredient list.
OTHER_WAY = re.compile(r"\b(instead|substitute|swap|or use|leftovers?|store|freeze)\b", re.I)
WISH = r"optional(?:ly)?|if desired|if you(?:'d)? (?:like|want|prefer|wish)|(?:you )?can also|feel free"
OPTIONAL = re.compile(rf"\b({WISH}|to your liking|garnish|top with"
                      r"|also (?:very |really )?(?:nice|good|great|delicious|tasty|lovely))\b", re.I)
SERVING = re.compile(r"\bserved?\b.*\b(?:with|over|on|alongside|in)\b|\b(?:for mopping|goes (?:well|great) with|enjoy with)\b"
                     r"|\bfavou?rite (?:toppings?|sides?)\b|\bfavou?rites\b|\btoppings? of (?:your )?choice\b", re.I)


def sentences(text: str) -> list[str]:
    """Also where a page forgot the space after a full stop."""
    return [s for s in re.split(r"(?<=[.!?])\s+|(?<=[a-z)][.!?])(?=[A-Z])", text) if s.strip()]


def is_heading(step: str) -> bool:
    """Some pages have a line such as "Cooking" or "How to make the cake:" between their steps. There is nothing to do in it."""
    return len(step.split()) <= (9 if step.rstrip().endswith(":") else 3) and not re.search(r"[\d.!]", step)


CHECKS = {
    "translation": ("The translation has every line, number and unit", "Code"),
    "dish": ("The same dish is on at least 3 sites", "Code"),
    "quotes": ("Every quote is on the page and nothing is missing", "Code"),
    "numbers": ("Every number is in its quote", "Code"),
    "time": ("The time is close to the other recipes", "Code"),
    "safety": ("A card cooks all raw meat, fish and eggs until they are safe", "Code"),
    "match": ("Every ingredient name is known", "Code"),
    "nutrition": ("Nutrition fits the page or the other sites", "Code and AI"),
    "unlisted": ("The steps use nothing that is not listed", "Code and AI"),
    "estimate": ("You confirmed what AI estimated", "AI, then you"),
    "cards": ("Every time, temperature and ingredient is on a card", "Code"),
    "copy": ("The text is not too close to the page", "Code"),
    "compare": ("Cards and page say the same", "AI"),
    "similar": ("There is no similar recipe in the library", "Code"),
}


def problem(check: str, text: str, **more) -> dict:
    return {"key": f"{check}: {text}", "check": check, "text": text, "solved": False, **more}


def _inside(small: str, large: str) -> bool:
    return plain(small).strip(" .-") in plain(large)


def original(page: dict, quotes: list[str]) -> list[str]:
    """The words of a recipe that was translated, for lines or steps of the translation."""
    lines = page.get("original") or []
    return list(dict.fromkeys(lines[n][1] for quote in quotes for n in _fitting(quote, [ours for ours, _ in lines])))


def _fitting(quote: str, lines: list[str]) -> list[int]:
    """Which lines of the page a quote stands for. "Salt" is also inside "100 g unsalted butter", so a line that is exactly the quote counts alone."""
    same = [n for n, line in enumerate(lines) if plain(line).strip(" .-") == plain(quote).strip(" .-")]
    return same or [n for n, line in enumerate(lines) if _inside(quote, line) or _inside(line, quote)]


TURNED = re.compile(r"\b(?:turn|rotat|flip|angle)\w*[^.;]{0,30}?\d+ ?(?:°|degrees?)(?! ?[cf]\b)")  # "Turn the pan 180 degrees."


def _time_numbers(quote: str) -> set[float]:
    """Numbers in a quote that are a time or a temperature."""
    text = TURNED.sub(" ", plain(quote))
    found = [n for a, b, *_ in DURATION.findall(text) + TEMPERATURE.findall(text) + NO_SCALE.findall(text) for n in (a, b) if n]
    return {value for n in found for value in numbers(n)}


def without_marks(quote: str) -> str:
    """Without the dash, box or number in front of a line. "1. Heat the oil" has no amount in it."""
    return re.sub(r"^\s*(?:[^\w\s(¼-¾⅐-⅞]+\s*|\d+[.)]\s+(?=\D))+", "", quote).strip()


def tidy_quotes(facts: Facts) -> Facts:
    for fact in [*facts.ingredients, *facts.steps]:
        fact.quote = without_marks(fact.quote)
    return facts


INGREDIENTS_START = re.compile(r"^(?:the )?ingredients\b.{0,20}$", re.I)
STEPS_START = re.compile(r"^(?:the )?(?:instructions?|directions?|method|steps|preparation|how to make\b.{0,60})\W*$", re.I)
AFTER_RECIPE = re.compile(r"^(?:recipe |cook'?s |chef'?s )?(?:notes?|tips?|nutrition\w*|storage|storing|video|equipment|did you|comments?|reviews?|faqs?|variations?|serving suggestions?|more|you may|keywords?)\b", re.I)
# "4 servings" and "20 minutes" have a number, but they are no ingredient.
NO_FOOD = re.compile(r"\b(?:serv\w+|portions?|people|min(?:ute)?s?|hours?|hrs?|stars?|votes?|ratings?|reviews?|comments?|calories|kcal|print|prep|total)\b|^[\d\s.x/]+$", re.I)
AROUND = re.compile(r"\b(?:cook mode|your screen|photo|image|advertis\w+|subscribe|newsletter|click|pinterest|instagram|copyright)\b|©", re.I)
NUMBERED = re.compile(r"^(?:step\s*)?\d+\s*[.):]\s*\D", re.I)


def left_out_of_text(facts: Facts, text: str) -> list[str]:
    """Pasted text has no list to compare with, so its lines are the list. Between the first ingredient and the last step every line has to be copied.
    What sites write around a recipe, such as "4 servings", is no part of it."""
    raw = [without_marks(line) if not NUMBERED.match(line.strip()) else line.strip() for line in text.splitlines()]
    lines = [re.sub(r"^(?:step\s*)?\d+\s*[.):]\s*(?=\D)", "", line, flags=re.I) for line in raw]
    filled = [n for n, line in enumerate(lines) if line]

    def places(entries: list) -> set[int]:
        return {filled[n] for f in entries for n in _fitting(f.quote, [lines[n] for n in filled])}
    foods, steps = places(facts.ingredients), places(facts.steps)
    if not foods or not steps:
        return []
    heads = [n for n in filled if n < min(foods) and INGREDIENTS_START.match(lines[n])]
    first, last = heads[-1] if heads else min(foods), max(steps)
    begin = next((n for n in filled if max(foods) < n < min(steps) and STEPS_START.match(lines[n])), min(steps))
    for n in range(last + 1, len(lines)):  # The last steps can be missing too.
        if not lines[n] and (n + 1 >= len(lines) or not NUMBERED.match(raw[n + 1])) or AFTER_RECIPE.match(lines[n]):
            break
        last = n
    found = []
    for n in filled:
        line = lines[n]
        if n in foods | steps or not first <= n <= last or is_heading(plain(line)) or line.endswith(":") or AFTER_RECIPE.match(line) or AROUND.search(line):
            continue
        if n >= begin and len(line.split()) >= 4 or n < max(max(foods) + 1, begin) and read_amount(line) and not NO_FOOD.search(line):
            found.append(line)
    return found


def fact_problems(facts: Facts, text: str, page: dict) -> list[dict]:
    found = []
    for kind, entries in (("ingredient", facts.ingredients), ("step", facts.steps)):
        found += [problem("quotes", f"This {kind} is not on the page: '{e.quote[:80]}'") for e in entries if not _inside(e.quote, text)]
    lines, steps = page.get("ingredients", []), page.get("steps", [])
    copies = [{lines[n] for n in _fitting(f.quote, lines)} for f in facts.ingredients]
    for line, count in Counter(lines).items():
        copied = sum(line in copy for copy in copies)
        if copied < count:
            found.append(problem("quotes", f"This ingredient was left out: '{line[:80]}'" + (f". The page has this line {count} times" if copied else "")))
    copied_steps = {n for f in facts.steps for n in _fitting(f.quote, steps)}
    for number, line in enumerate(steps, 1):
        if not is_heading(line) and number - 1 not in copied_steps:
            found.append(problem("quotes", f"Step {number} of the page was left out"))
    if "text" in page:
        found += [problem("quotes", f"This line of your text was left out: '{line[:80]}'") for line in left_out_of_text(facts, page["text"])[:5]]
    for fact in facts.ingredients:
        if fact.amount and not numbers(fact.amount) <= numbers(fact.quote) and _needs_ai(fact, facts):
            found.append(problem("numbers", f"'{fact.amount} {fact.unit or ''} {fact.name}' does not fit '{fact.quote[:60]}'"))
    for number, fact in enumerate(facts.steps, 1):
        values = [*fact.times, *fact.temperatures, *fact.other_numbers]
        found += [problem("numbers", f"Step {number}: '{v}' is not in the page's sentence") for v in values if not numbers(v) <= numbers(fact.quote)]
        found += [problem("numbers", f"Step {number}: '{v}' is not a time") for v in fact.times if numbers(v) and not read_time(v)]  # "A few minutes" is fine.
        found += [problem("numbers", f"Step {number}: '{v}' is not a temperature") for v in fact.temperatures if not read_temperature(v)]
        known = {n for v in values for n in numbers(v)}
        if missing := _time_numbers(fact.quote) - known:
            found.append(problem("numbers", f"Step {number}: a time or temperature with {min(missing):g} was left out"))
    return found


def _sharing(fact, facts: Facts) -> list:
    """The foods of one line, such as "1 onion and 2 carrots". A line that the page has twice shares nothing."""
    return list({f.name.lower(): f for f in facts.ingredients if f.quote == fact.quote}.values())


def _needs_ai(fact, facts: Facts) -> bool:
    """Code reads the amount from the line itself. Only a line with two foods, or one that code cannot read, needs what AI says."""
    return len(_sharing(fact, facts)) > 1 or read_amount(fact.quote) is None


def _amount(fact, facts: Facts) -> tuple[float, str] | None:
    if not _needs_ai(fact, facts):
        return read_amount(fact.quote)
    if not fact.amount or not numbers(fact.amount) <= numbers(fact.quote):
        return None
    amount, sharing = read_amount(f"{fact.amount} {fact.unit or ''} {fact.name}"), _sharing(fact, facts)
    # "2 cups onions and carrots" is one amount for both together.
    together = len(sharing) > 1 and len({(f.amount, f.unit) for f in sharing}) == 1 and not re.search(r"\b(?:each|apiece)\b", fact.quote, re.I)
    if amount and together and len(re.findall(NUMBER, plain(fact.quote))) <= 1:
        return round(amount[0] / len(sharing), 2), amount[1]
    return amount


def _groups(facts: Facts, page: dict) -> list[str]:
    """The heading above the line of every fact. The second fact with the same words belongs to the second line."""
    if "text" in page:
        lines = list(groups_in_text(page["text"]).items())
    else:
        lines = list(zip(page.get("ingredients", []), page.get("groups") or []))
    seen, result = Counter(), []
    for fact in facts.ingredients:
        fitting = [lines[n][1] for n in _fitting(fact.quote, [line for line, _ in lines])]
        number = seen[fact.name, fact.quote]
        seen[fact.name, fact.quote] += 1
        result.append(fitting[min(number, len(fitting) - 1)] if fitting else "")
    return result


# "Chill for 1 hour, or up to 8 hours": the timer shows the first one, and only that one has to pass before people can eat.
AT_MOST = re.compile(r"\b(?:up to|or(?: even)?(?: as long as| for)?|(?:minutes?|hours?) to|maximum(?: of)?|max\.?|no more than|no longer than|(?:and |or )?(?:preferably|ideally|even better)(?: for)?)\s*(?:about |around )?$")
# "Serve it right away, or chill it for an hour" needs no waiting either.
SOAKED = re.compile(r"\b(?:soak|marinat|rest(?:ed)?\b|press|chill|refrigerat|thaw)", re.I)
ALONGSIDE = re.compile(r"\s*(?:while|meanwhile|in the meantime|at the same time)\b", re.I)
LONG_WAIT = 15 * 60  # seconds
BUSY = re.compile(r"\b(?:constantly|continuously|all the time|the whole time|keep (?:stirring|whisking)|knead)", re.I)
PER_WEIGHT = r"\W{0,2}\s*(?:per|/|an?|(?:for )?(?:each|every)) ?(?:pound|lb|kg|kilo|450|500)"  # "12 minutes per pound" is no timer.
NOT_NEEDED = re.compile(rf"\b(?:{WISH}|alternatively|ahead|in advance|keeps?|will last|stays? fresh|right away|immediately|at once|recommend|best flavou?rs?|or (?:cover|refrigerate|chill|freeze))\b", re.I)


def _is_longest(value: str, quote: str) -> bool:
    before = plain(quote).split(plain(value))[0]
    return before != plain(quote) and bool(AT_MOST.search(before)) or bool(re.match(r"up to\b", plain(value)))


def total_minutes(minutes: int | None, steps: list[dict]) -> int | None:
    """Many pages leave out how long the food has to wait. A step that takes longer than the whole recipe was not counted."""
    if not minutes:
        return minutes
    left_out = [slot["value"] / 60 for step in steps for slot in step["times"] if slot["needed"] and slot["value"] / 60 > minutes]
    return min(round(minutes + sum(left_out)), MOST_MINUTES)


def with_timers(minutes: int | None, cards: list[dict]) -> int | None:
    """15 minutes on the worktop and 12 in the oven are more than the 20 minutes of the page. A card that starts with "While the wings cook" takes no extra time,
    and neither does "eat it now, or chill it for an hour"."""
    if not minutes:
        return minutes
    needed = sum(c["duration_seconds"] or 0 for c in cards if not ALONGSIDE.match(c["instruction"]) and not c.get("extra_time")) / 60
    return min(max(minutes, math.ceil(needed)), MOST_MINUTES)


def hands_on(minutes: int | None, cards: list[dict]) -> float:
    """The time without long waiting. A stew that simmers for three hours is no hard work."""
    waits = sum(c["duration_seconds"] for c in cards if (c["duration_seconds"] or 0) >= LONG_WAIT and not c.get("extra_time")
                and not ALONGSIDE.match(c["instruction"]) and not BUSY.search(f"{c['title']} {c['instruction']}")) / 60
    return max((minutes or 0) - waits, 0)


def other_nutrition(results: dict) -> tuple[tuple[float, float] | None, list[tuple[float, float]]]:
    """Energy and protein of a portion on the page itself, and on the other sites with this dish."""
    page, urls = results["base"]["page"], {p["url"] for p in results["base"]["others"]}
    given = (page["kcal"], page["protein"]) if page.get("kcal") and page.get("protein") is not None else None
    return given, [(p["kcal"], p["protein"]) for p in results["read"]["pages"] if p["url"] in urls and (p.get("kcal") or 0) >= 30 and p.get("protein") is not None]


def not_checked(results: dict) -> dict[str, str]:
    """Some checks need another page to compare with. Without one they did not pass, they never ran."""
    given, others = other_nutrition(results)
    found = {} if given or len(others) > 1 else {"nutrition": "No page with this dish gives its nutrition"}
    if not results["base"]["page"].get("original"):
        found["translation"] = "The recipe is already in English"
    if not results["base"]["page"]["minutes"] or sum(bool(p["minutes"]) for p in results["base"]["others"]) < 2:
        found["time"] = "Too few pages with this dish give a time to compare"
    return found


def clean_facts(facts: Facts, page: dict) -> dict:
    """The facts in the form the next steps use. Amounts, times and temperatures are read by code from the quotes."""
    ingredients = []
    for fact, group in zip(facts.ingredients, _groups(facts, page)):
        amount, prep = _amount(fact, facts), fact.prep
        if not amount and NO_NAME.fullmatch(fact.name.strip()) and len(facts.ingredients) > 1:
            continue
        if prep and re.match(r"[A-Z][a-z]", prep) and not re.match(r"I\b", prep):
            prep = prep[0].lower() + prep[1:]
        prep = british(prep) if prep else prep
        if prep and "plus" in prep.lower():  # "Plus 2 tablespoons" is already in the amount.
            prep = ", ".join(part.strip() for part in prep.split(",") if not re.match(r"\s*plus\s+[\d¼-¾⅐-⅞]", part, re.I)) or None
        ingredients.append({"name": fact.name.strip(), "amount": amount[0] if amount else None, "unit": amount[1] if amount else None,
                            "prep": in_centimetres(prep) if re.search(r"inch|\d[\"”″]", prep or "") else prep, "quote": fact.quote, "group": group,
                            "unclear": bool(fact.amount) and not amount and not VAGUE.match(fact.quote)})
    steps, counters, scale = [], {"t": 0, "c": 0, "n": 0}, usual_scale("\n".join(f.quote for f in (*facts.ingredients, *facts.steps)))

    def slots(mark: str, values: list[str], read, quote: str) -> list[dict]:
        result = []
        for value in values:
            if (known := read(value)) and numbers(value) <= numbers(quote):
                counters[mark] += 1
                seconds, label = known if isinstance(known, tuple) else (None, known)
                result.append({"id": f"{mark}{counters[mark]}", "value": seconds, "label": label})
                if mark == "t":
                    sentence = next((s for s in sentences(quote) if _inside(value, s)), quote)
                    result[-1]["longest"] = _is_longest(value, sentence)
                    result[-1]["per_weight"] = bool(re.search(re.escape(plain(value)) + PER_WEIGHT, plain(quote)))
                    result[-1]["needed"] = not (result[-1]["longest"] or result[-1]["per_weight"] or NOT_NEEDED.search(sentence)
                                                or OTHER_WAY.search(re.sub(r"\bfreeze\b", "", sentence, flags=re.I) if (seconds or 0) <= 4 * 3600 else sentence))  # Beef is easier to cut after 30 minutes.
        return result

    def degrees(values: list[str], quote: str) -> list[dict]:
        """350 °F (175 °C) is one temperature, and the page's own Celsius is better than ours. AI often copies both."""
        quote, kept = TURNED.sub(" ", plain(quote)), []
        for value in values:
            known, own = read_temperature(value, scale), re.search(r"\d\s*(?:°|degrees?)?\s*c(?:elsius)?\b", plain(value))
            same = known and next((i for i, (_, other, _) in enumerate(kept) if abs(other - known[0]) <= 6), None)
            if known and same is None:
                kept.append((value, known[0], bool(own)))
            elif known and own and not kept[same][2]:
                kept[same] = (value, known[0], True)
        return slots("c", [value for value, _, _ in kept], lambda value: read_temperature(value, scale), quote)

    for fact in facts.steps:
        cue = fact.done_when
        if cue:
            words = set(tokens(cue))
            cue = cue if len(words & set(tokens(fact.quote))) >= 0.6 * len(words) else None
        steps.append({"action": fact.action, "quote": fact.quote, "done_when": cue,
                      "times": slots("t", fact.times, read_time, fact.quote), "temperatures": degrees(fact.temperatures, fact.quote),
                      "others": slots("n", fact.other_numbers, read_other, fact.quote)})

    for ingredient in ingredients:  # "115 g dry noodles, soaked for 1 hour" is on no step, but the cards and the total time need it.
        if SOAKED.search(ingredient["quote"]):
            waits = slots("t", [m[0] for m in DURATION.finditer(plain(ingredient["quote"]))], read_time, ingredient["quote"])
            ingredient["times"] = [slot for slot in waits if slot["needed"]]
    waiting = [{"times": i["times"]} for i in ingredients if i.get("times")]

    def value(given, fact, most: int) -> int | None:
        if given:
            return given
        return round(fact.value) if fact.value and fact.quote and _inside(fact.quote, page.get("text", "")) and 1 <= fact.value <= most else None

    servings, minutes = value(page["servings"], facts.servings, MOST_PORTIONS), value(page["minutes"], facts.total_minutes, MOST_MINUTES)
    if servings and "text" in page and portions(re.sub(r"^\D+", "", facts.servings.quote or "")) is None:  # "Makes 750 g"
        servings = None
    return {"ingredients": ingredients, "steps": steps, "servings": servings, "minutes": total_minutes(minutes, steps + waiting), "page_minutes": minutes}


# "Toppings of choice" is no food.
NO_NAME = re.compile(r"(?:(?:your|any|optional|assorted|desired|favou?rite|other|extra|additional) )*(?:toppings?|garnish(?:es)?|fixings|sides|mix-?ins|add-?ins|extras)"
                     r"(?: (?:of (?:your )?choice|as desired|if desired))?", re.I)


def slots_of(facts: dict) -> dict[str, dict]:
    return {slot["id"]: slot for fact in (*facts["steps"], *facts["ingredients"]) for kind in ("times", "temperatures", "others") for slot in fact.get(kind, [])}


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
    foods = {word for i in facts["ingredients"] for word in tokens(i["name"])}
    step_of = {slot["id"]: number for number, step in enumerate(facts["steps"], 1) for slot in step["times"]}
    texts = [f"{card.title} {card.text} {card.done_when or ''}" for card in draft.cards]
    used = {name for text in texts for name in PLACEHOLDER.findall(text)}
    for number, (card, text) in enumerate(zip(draft.cards, texts), 1):
        if unknown := set(PLACEHOLDER.findall(text)) - slots.keys():
            found.append(problem("cards", f"Card {number} uses {{{sorted(unknown)[0]}}}, which does not exist", card=number))
        for name in sorted(set(PLACEHOLDER.findall(text)) & step_of.keys()):
            if card.from_steps and step_of[name] not in card.from_steps:
                found.append(problem("cards", f"Card {number} has a time that belongs to step {step_of[name]} of the page: {slots[name]['label']}", card=number))
        if typed := numbers(PLACEHOLDER.sub(" ", text)):
            found.append(problem("cards", f"Card {number} has a typed number: {min(typed):g}", card=number))
        for step in card.from_steps:
            if 1 <= step <= len(facts["steps"]):
                copied = longest_copy(PLACEHOLDER.sub(" ", card.text), facts["steps"][step - 1]["quote"])
                # Nobody can say "beans, tomatoes, avocado and cheese" in other words.
                if len(copied.split()) >= LONGEST_COPY and sum(not set(tokens(word)) <= foods for word in copied.split()) >= LONGEST_COPY / 2:
                    found.append(problem("copy", f"Card {number} copies the page: '{copied}'", card=number))
    for name in sorted(slots.keys() - used):
        if name[0] != "n":
            found.append(problem("cards", f"No card has {{{name}}} ({slots[name]['label']})"))
    listed = {i for card in draft.cards for i in card.ingredients}
    for index, item in enumerate(facts["ingredients"], 1):
        if index not in listed:
            found.append(problem("cards", f"No card uses ingredient {index} ({item['name']})", publishing=True))
    covered = {i for card in draft.cards for i in card.from_steps}
    for index in range(1, len(facts["steps"]) + 1):
        if index not in covered and not is_heading(facts["steps"][index - 1]["quote"]):
            found.append(problem("cards", f"Step {index} of the page is on no card"))
    return found


def real_differences(answer: Differences, ingredients: str, steps: str) -> list[dict]:
    """AI has to show the sentence of the page that a card gets wrong. Without one, or when it is only an idea, there is no mistake."""
    found = {}
    for d in answer.differences:
        sentence = d.page_sentence
        proven = len(sentence.split()) >= 3 and (_inside(sentence, steps) or _inside(sentence, ingredients))
        if proven and not OPTIONAL.search(sentence) and not SERVING.search(sentence):
            found.setdefault((d.card, plain(sentence)), problem("compare", f"Card {d.card}: {d.problem}", card=d.card))
    return list(found.values())[:5]


def fill_in(text: str, slots: dict[str, dict]) -> str:
    """Replace the placeholders. This is the only way a number gets into a card."""
    text = PLACEHOLDER.sub(lambda m: slots[m[1]]["label"] if m[1] in slots else "", text)
    text = re.sub(r"\b(?:0|([1-9]\d*))?\.(25|5|75)(?=[\s-](?:tea|table|cup|pinch))", lambda m: (m[1] or "") + QUARTERS[m[2]], text)
    text = re.sub(r"\b(\w{4,})(,? (?:of|about)) (?=[^,;]{0,12}\d)((?:[^.,;]|\.(?=\d)){1,20}) \1\b", r"\1\2 \3", text)  # "cubes of 2 cm cubes"
    text = re.sub(r"(\d cm)(?: \((?:about |or )?[\d.x×– -]+-? ?cm\)| ?/ ?[\d.x×– -]+-? ?cm\b)", r"\1", text)  # The page had inches and centimetres.
    text = re.sub(r"\b(per|each|every) (?:pound|lb)\b", r"\1 450 g", text)
    text = re.sub(r"\b(\w{4,}) \1\b", r"\1", text)  # "2 cm thick thick"
    text = re.sub(r"\b(minutes?|seconds?|hours?|°C)(?:\s+(?:minutes?|seconds?|hours?|°C|degrees))+\b", r"\1", text)
    return british(re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s+", " ", text)).strip())
