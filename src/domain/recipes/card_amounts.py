"""How much of an ingredient every card needs. A recipe has one list, but its steps say "half of the butter" or "1 tablespoon of the oil".
A wrong amount on a card is worse than none. So where the page does not say it, the card only shows the name."""
import re
from dataclasses import dataclass

from domain.recipes.amounts import NUMBER, UNIT, neat, number, plain
from domain.recipes.matching import DESCRIBING_SINGULAR, tokens
from domain.recipes.units import ML, to_grams, to_stored

Amount = tuple[float, str]

SHARES = {"half": 0.5, "one half": 0.5, "a third": 1 / 3, "one third": 1 / 3, "two thirds": 2 / 3, "a quarter": 0.25, "one quarter": 0.25, "three quarters": 0.75}
COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4}
REST = r"remaining|rest|remainder|reserved|other half|left"
# "Half of the sauce" is mostly the mixed sauce and not soy sauce, so these words need the word before them.
UNCLEAR = {"sauce", "powder", "mixture", "mix", "paste", "juice", "seasoning", "spice", "dressing", "water", "seed", "flake"}
# "2 cups chicken broth" is no chicken, and "1 egg yolk" is no egg.
FOLLOWED = {"yolk", "white", "broth", "stock", "sauce", "powder", "oil", "milk", "cream", "juice", "seed", "paste", "vinegar", "zest", "wine", "bean", "mixture", "flour", "bread", "noodle", "cooking", "water", "liquid"}
# After these words it is about something else: "half of the pasta into the butter".
BREAKS = {"in", "into", "to", "with", "over", "on", "onto", "then", "until", "for", "or", "from", "add", "is", "are"}
FATS = {"oil", "butter", "shortening", "margarine", "ghee", "lard"}
DIVIDED = re.compile(r"\bdivided\b|\b(?:parts?|eggs?|whites?|yolks?|greens?)\b[^;]*\bseparated\b", re.I)
MORE = re.compile(r"\b(?:plus|and) (?:some |a little |a bit )?(?:more|extra|additional)\b|\bextra for\b", re.I)
ONLY_A_LITTLE = re.compile(r"\b(?:greas|brush|garnish|sprinkl|serv|dust|drizzl)\w*|\brub\b|\ba little\b", re.I)
GREASED = re.compile(r"\bgreas(?:e|ing)\b|\b(?:coat|rub|brush|spray|line)\b[^.]*\b(?:pan|sheet|dish|tray|tin|grates?|grill)\b", re.I)


@dataclass
class Food:
    names: list[str]
    grams_per_piece: float | None = None
    grams_per_ml: float | None = None


def convert(amount: Amount, unit: str, food: Food) -> float | None:
    if amount[1] == unit:
        return amount[0]
    if {amount[1], unit} <= ML.keys():
        return amount[0] * ML[amount[1]] / ML[unit]
    grams, one = to_grams(*amount, food.grams_per_piece, food.grams_per_ml), to_grams(1, unit, food.grams_per_piece, food.grams_per_ml)
    return grams / one if grams is not None and one else None


def add(a: Amount | None, b: Amount | None, food: Food) -> Amount | None:
    """Both amounts together. The same food twice, such as oil for the pan and for the sauce, is one line on the list."""
    if a is None or b is None:
        return a or b
    if a[1] == b[1]:
        return round(a[0] + b[0], 2), a[1]
    unit = "ml" if {a[1], b[1]} <= ML.keys() else "g"
    both = convert(a, unit, food), convert(b, unit, food)
    return None if None in both else (round(sum(both), 1) if unit == "ml" else neat(sum(both)), unit)


def fit(part: Amount | None, before: Amount | None, now: Amount | None) -> Amount | None:
    """The part of a card after the amount on the list changed."""
    if part is None or before == now:
        return part
    if now is None or before is None:
        return None
    if part == before:
        return now
    if before[1] == now[1] or {before[1], now[1]} <= ML.keys():
        return round(part[0] * now[0] * ML.get(now[1], 1) / (before[0] * ML.get(before[1], 1)), 2), part[1]
    return None


def named(step: str, food: Food, others: list[str]) -> list[Amount | float | None]:
    """What a step says about a food, in order: an amount, a share such as 0.5, or None for "the remaining butter"."""
    own = [tokens(re.split(r",|\(| or ", plain(name))[0]) for name in food.names]
    heads = {words[-1]: set(words[-2:-1]) for words in own if words}
    if not heads:
        return []
    known, foreign = {w for words in own for w in words}, [set(tokens(name)) for name in others]
    text, found = re.sub(r"\s*\([^()]*\d[^()]*\)", "", plain(step)), []  # "1/4 cup (50 g) of the sugar"
    for match in re.finditer(rf"\b(?:({NUMBER}|{'|'.join(COUNTS)})(?:[\s-]*({UNIT})\b\.?)?|({'|'.join(SHARES)})|({REST}))(?=\s)", text):
        phrase, words = [], [w for w, _ in re.findall(r"\s+([a-zà-ÿ'-]+)|(\S|$)", text[match.end():])[:8]]
        for word, following in zip(words, [*words[1:], ""]):
            if not word or word in BREAKS:
                break
            phrase += tokens(word)
            head = phrase[-1] if phrase else ""
            if head not in heads or (head in UNCLEAR and not heads[head] <= set(phrase)):
                continue
            after = set(tokens(following)) - known
            if after & FOLLOWED or any(near <= other and not near <= known for other in foreign for near in (set(phrase[-2:]), {head, *after}) if len(near) > 1):
                break  # "Half of the peanut butter" is not butter.
            count, unit, share, rest = match.groups()
            if rest:
                found.append(None)
            elif share or (count[0] == "0" or "/" in count and " " not in count) and not unit and phrase[0] == "of":
                found.append(SHARES[share] if share else number(count))
            elif all(w in known or w in DESCRIBING_SINGULAR for w in phrase) and (stored := to_stored(COUNTS.get(count) or number(count), unit)):
                found.append(stored)
            break
    return found


def share_out(total: Amount | None, line: str, food: Food, cards: list[list[int]], steps: list[str], others: list[str]) -> list[Amount | None]:
    """One line of the page is on several cards. "cards" has the steps that each of these cards is made of."""
    divided = bool(DIVIDED.search(line))
    if total is None or not cards:
        return [None] * len(cards)
    says: list[list] = [[] for _ in cards]
    for number_, step in enumerate(steps, 1):
        here = [i for i, made_of in enumerate(cards) if number_ in made_of]
        for place, what in enumerate(named(step, food, others)):
            if here:
                says[here[min(place, len(here) - 1)]].append(what)
    if len(cards) == 1 and not (divided and any(what is not None for what in says[0])):
        return [total]

    def shown(value: float) -> Amount:
        for unit in ("tbsp", "tsp"):  # 15 ml of 60 ml reads better as a spoon.
            if total[1] in ML and value * ML[total[1]] < 60 and abs((spoons := value * ML[total[1]] / ML[unit]) * 2 - round(spoons * 2)) < 0.02 and spoons >= 0.5:
                return round(spoons * 2) / 2, unit
        if total[1] in ("g", "ml") and value >= 2:  # 12.67 g sounds more exact than a spoon ever was.
            return round(value / 5) * 5 if value >= 20 else round(value), total[1]
        return round(value, 2), total[1]

    said = [(i, what) for i, all_ in enumerate(says) for what in all_]
    two = re.search(rf"(?:\+|\bplus\b)\s*{NUMBER}", plain(line))  # "1/4 cup + 2 teaspoons": then a step can mean one of them.
    if len(said) == 1 and isinstance(said[0][1], tuple) and not divided and not two and "g" in (total[1], said[0][1][1]) and said[0][1][1] != total[1]:
        # "Slice 7 cups of apples" are the 2 pounds of the list. A cup and a weight never fit exactly.
        if 0.6 * total[0] <= (convert(said[0][1], total[1], food) or 0) <= 1.5 * total[0]:
            return [total if i == said[0][0] else None for i in range(len(cards))]

    parts: list[float | None] = []
    for what in says:
        values = [w * total[0] if isinstance(w, float) else convert(w, total[1], food) for w in what if w is not None]
        if None in values:
            return [None] * len(cards)
        parts.append(sum(values) if values else None)
    left, waiting = total[0] - sum(p or 0 for p in parts), [i for i, p in enumerate(parts) if p is None]
    if left < -0.05 * total[0]:
        return [None] * len(cards)  # The steps say more than the list, so nothing here is certain.
    if len(waiting) == len(cards) and not any(says):
        if divided:
            return [None] * len(cards)
        if MORE.search(line):  # "100 g butter, plus more for the pan"
            waiting = [i for i in waiting if not any(ONLY_A_LITTLE.search(steps[n - 1]) for n in cards[i] if n <= len(steps))] or waiting
        heads = {tokens(name)[-1] for name in food.names if tokens(name)}
        if heads & FATS:  # "Grease the pan" needs a little of the oil, and the dough needs the rest.
            said_on = {i: [s for n in cards[i] if n <= len(steps) for s in re.split(r"(?<=[.!])\s+", steps[n - 1])] for i in waiting}
            waiting = [i for i in waiting if not (any(map(GREASED.search, said_on[i])) and all(GREASED.search(s) for s in said_on[i] if heads & set(tokens(s))))] or waiting
        parts[waiting[0]] = left
    elif left > 0.03 * total[0]:
        rest = [i for i, what in enumerate(says) if None in what]
        if rest and not any(parts) and len(waiting) > 1:  # "Repeat with the remaining bacon": all of it has to be ready on the first card.
            return [None if divided or i != waiting[0] else total for i in range(len(cards))]
        if not waiting and not rest:  # "Melt 2 tbsp of butter. Repeat it with the other fillets."
            return [None] * len(cards) if left > 0.1 * total[0] else [shown(p) for p in parts]
        naming = [i for i in waiting if any(set(tokens(name)[-1:]) & set(tokens(steps[n - 1])) for n in cards[i] if n <= len(steps) for name in food.names)]
        last = (rest or naming or waiting)[-1]
        parts[last] = (parts[last] or 0) + left

    return [None if p is None or p <= 0 else total if abs(p - total[0]) < 0.01 else shown(p) for p in parts]
