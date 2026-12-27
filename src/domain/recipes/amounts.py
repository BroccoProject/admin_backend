"""Reads amounts, times and temperatures out of recipe text. Every number in a recipe comes from here, never from AI."""
import re
import unicodedata
from fractions import Fraction

from domain.recipes.units import CONVERSIONS, ML, to_stored

WORDS = {word: value for value, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())} | {"half": 0.5, "a": 1, "an": 1, "dozen": 12}
# "2 cans" says nothing about the weight, so a weight has to be next to it.
CONTAINERS = r"cans?|tins?|jars?|pack(?:age|et)?s?|bags?|box(?:es)?|blocks?|containers?|bottles?|cartons?|tubs?|pouch(?:es)?"

NUMBER = r"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
RANGE = rf"({NUMBER})(?:\s*(?:-|to|or)\s*({NUMBER}))?"
UNIT = "|".join(sorted((re.escape(unit) for unit in CONVERSIONS if unit), key=len, reverse=True))
WEIGHT = re.compile(rf"{RANGE}[\s-]*(g|grams?|kg|ml|l|lit(?:er|re)s?|oz|ounces?|lbs?|pounds?|fl oz|fluid ounces?)\b\.?")
METRIC = {"g", "ml"}
TWO_AMOUNTS = re.compile(rf"({NUMBER})\s*({UNIT})\b\.?\s*(?:plus|\+|and|&)\s*({NUMBER})\s*({UNIT})\b")


def plain(text: str) -> str:
    """Lower case, normal spaces and dashes, and fractions written as 1/2."""
    text = re.sub(r"[º˚∘]", "°", text)  # They only look like the sign for degrees.
    text = re.sub(r"(\d)([¼-¾⅐-⅞])", r"\1 \2", text)
    text = unicodedata.normalize("NFKC", text).lower().replace("⁄", "/")
    text = re.sub(r"[‐-―−]", "-", text)
    text = re.sub(r"(\d),(\d{3})\b", r"\1\2", text)
    text = re.sub(r"(\d),(\d)", r"\1.\2", text)
    return re.sub(r"\s+", " ", re.sub(r"[*_`’‘]", lambda m: "'" if m[0] in "’‘" else "", text)).strip()


def number(text: str) -> float:
    return float(sum(Fraction(part) for part in text.split()))


def numbers(text: str) -> set[float]:
    """All numbers in a text, also written as words. "a" and "one" do not count, they are too common."""
    text = plain(text)
    found = {round(number(n), 2) for n in re.findall(NUMBER, text)}
    return found | {float(WORDS[w]) for w in re.findall(r"[a-z]+", text) if w in WORDS and w not in ("a", "an", "one", "half")}


# "A few tablespoons parsley" and "a drizzle of oil" say no number, and "a" is not 1 here.
VAGUE = re.compile(r"^(?:an? )?(?:few|little|bit|drizzle|splash|sprinkle|sprinkling|touch|some|several)\b", re.I)


def _words_to_numbers(text: str) -> str:
    text = re.sub(r"^a couple(?: of)?\b", "2", text)
    text = re.sub(r"^(?:about|around|approximately|approx\.?|roughly|scant|heaped|heaping|generous|level)\s+", "", text)
    text = re.sub(r"^half (?:an? )?", "1/2 ", text)
    text = re.sub(r"^(a|an|one) half\b", "1/2", text)
    text = re.sub(rf"^({NUMBER}) whole (?={UNIT})", r"\1 ", text)  # 1 whole bunch
    text = re.sub(r"^(?:an? )?(pinch|dash|handful|knob|bunch)(?=es|s|\b)", r"1 \1", text)
    first = re.match(r"([a-z]+)\s", text)
    return f"{WORDS[first[1]]} {text[first.end():]}" if first and first[1] in WORDS else text


def read_amount(line: str) -> tuple[float, str] | None:
    """Amount and stored unit of an ingredient line, or None when the line does not say it clearly."""
    if VAGUE.match(plain(line)):
        return None
    text = _words_to_numbers(plain(line))
    start = re.match(rf"(?:juice|zest|zest and juice) of {RANGE}", text)
    if start:
        return number(start[1]), "piece"
    if both := TWO_AMOUNTS.match(text):  # 1 cup plus 2 tablespoons
        first, second = to_stored(number(both[1]), both[2]), to_stored(number(both[3]), both[4])
        if first and second and first[1] == second[1]:
            return round(first[0] + second[0], 2), first[1]
        if first and second and {first[1], second[1]} <= ML.keys():
            return float(round(first[0] * ML[first[1]] + second[0] * ML[second[1]])), "ml"
    if whole := re.match(rf"{WEIGHT.pattern}[\s-]*(?:{CONTAINERS})\b", text):  # 15 ounce can black beans
        return _times(1, whole[1], whole[3])
    start = re.match(rf"{RANGE}\s*", text)
    if not start:
        return None
    count, rest = number(start[1]), text[start.end():]
    if re.match(r"sticks?\b.*\b(?:butter|margarine)\b", rest):  # A stick of butter in the USA. A stick of celery is a piece.
        return round(count * 113.4), "g"

    several = re.match(rf"x\s*{WEIGHT.pattern}", rest)
    if several:
        return _times(count, several[1], several[3])
    unit = re.match(rf"-?({UNIT})\b\.?(?!-)", rest)
    size = re.match(rf"\(?\s*{WEIGHT.pattern}(?:\s+each)?\)?[\s-]*(?:\w+\s+){{0,2}}?(?:{CONTAINERS})\b", rest)
    if size:  # 2 (400 g) cans, 1 14-ounce can
        return _times(count, size[1], size[3])
    if re.match(rf"(?:\w+\s+){{0,2}}?(?:{CONTAINERS})\b", rest) and not (unit and unit[1] in ("g", "oz")):
        weight = WEIGHT.search(rest)
        return _times(count, weight[1], weight[3]) if weight else None

    name = unit[1] if unit else ""
    stored = to_stored(count, name)
    if stored and stored[1] in METRIC and name in ("g", "gram", "grams", "gr", "kg", "ml", "l"):
        return stored
    # "1 cup (200 g) rice" and "8 oz/225 g pasta": the page's own metric weight is better than a conversion.
    for other in WEIGHT.finditer(rest[:60]):
        metric = to_stored(number(other[1]), other[3])
        if other[3].startswith(("g", "kg", "ml")) and rest[max(0, other.start() - 1):other.start()] in ("(", "/", " ") and metric:
            each = re.match(r"\)?\s*each\b", rest[other.end():])
            if stored and stored[1] == "piece" or name:
                return (metric[0] * count if each else metric[0]), metric[1]
    if stored and name in ("oz", "ounce", "ounces", "lb", "lbs", "pound", "pounds"):
        return neat(stored[0]), "g"
    return (round(stored[0], 2), stored[1]) if stored else None


def piece_weight(line: str) -> tuple[float, float, bool | None] | None:
    """For "4 salmon fillets (6 oz each)": how many, the weight in grams, and whether that is for each one (None: not said)."""
    text = _words_to_numbers(plain(line))
    start = re.match(rf"{RANGE}\s*", text)
    if not start:
        return None
    count, rest = number(start[1]), text[start.end():]
    unit = re.match(rf"-?({UNIT})\b\.?(?!-)", rest)
    if (unit and CONVERSIONS[unit[1]][0] != "piece") or re.search(rf"\b(?:{CONTAINERS})\b", rest[:40]):
        return None
    for found in WEIGHT.finditer(rest[:90]):
        stored = to_stored(number(found[1]), found[3])
        if not stored or stored[1] != "g":
            continue
        grams = stored[0] if found[3] in ("g", "gram", "grams", "kg") else neat(stored[0])
        before, after = rest[:found.start()], rest[found.end():]
        each = (count == 1 or bool(re.fullmatch(r"\(?(?:about )?", before) or re.search(r"\beach\W*(?:about\W*)?$", before) or re.match(r"[\s)]*(?:/\s*[\d.]+\s*\w+[\s)]*)?(?:each|apiece)\b", after)))
        return count, grams, True if each else False if re.search(r"\btotal\b", f"{before[-15:]} {after[:12]}") else None
    return None


def _times(count: float, amount: str, unit: str) -> tuple[float, str] | None:
    stored = to_stored(number(amount), unit)
    if not stored:
        return None
    total = count * stored[0]
    return (total if unit in ("g", "ml", "kg", "l") else neat(total)), stored[1]


def neat(grams: float) -> float:
    """28.35 g sounds more exact than an ounce ever was."""
    step = 10 if grams >= 200 else 5 if grams >= 20 else 1
    return float(max(round(grams / step) * step, 1))


UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
DURATION = re.compile(rf"{RANGE}[\s-]*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b", re.I)


def read_time(text: str) -> tuple[int, str] | None:
    """Seconds for the timer (the shorter time, so people look in time) and the text to show."""
    text = plain(text)
    text = re.sub(r"\b(?:an?|one|another) (?=(?:hour|minute|day))", "1 ", re.sub(r"\bhalf (?:an? )hour", "30 minutes", text))
    text = re.sub(r"\b(" + "|".join(w for w in WORDS if w not in ("a", "an", "zero")) + r")\b(?=\s*(?:-|to|or|sec|min|hour))",
                  lambda m: str(WORDS[m[1]]), text)
    text = re.sub(r"overnight", "8 hours", text)
    parts = DURATION.findall(text)
    if not parts:
        return None
    low = high = 0.0
    for first, second, unit in parts[:2] if len(parts) > 1 and parts[0][2][0] == "h" and parts[1][2][0] == "m" else parts[:1]:
        low += number(first) * UNIT_SECONDS[unit[0]]
        high += number(second or first) * UNIT_SECONDS[unit[0]]
    if not low:
        return None
    return round(low), _time_text(low) if low == high else _range_text(low, high)


def _time_text(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    if not minutes or (rest and minutes < 5):
        return f"{round(seconds)} seconds"
    hours, minutes = divmod(minutes, 60)
    if hours >= 48 and not minutes and hours % 24 == 0:
        return f"{hours // 24} days"
    parts = [f"{hours} hour{'s' * (hours != 1)}"] * bool(hours) + [f"{minutes} minute{'s' * (minutes != 1)}"] * bool(minutes)
    return " ".join(parts)


def _range_text(low: float, high: float) -> str:
    first, last = _time_text(low), _time_text(high)
    if first.split()[-1].rstrip("s") == last.split()[-1].rstrip("s") and len(first.split()) == len(last.split()) == 2:
        return f"{first.split()[0]}–{last}"
    return f"{first} to {last}"


TEMPERATURE = re.compile(rf"({NUMBER})(?:\s*°?\s*(?:-|to)\s*({NUMBER}))?\s*(?:°|degrees?|deg)?\s*(c|f|celsius|fahrenheit)\b", re.I)
# "350 degrees" does not say which degrees. Below 100 it is mostly "turn it 90 degrees".
NO_SCALE = re.compile(r"(?<![\d.])(\d{3})(?:\s*°?\s*(?:-|to)\s*(\d{3}))?\s*(?:°|degrees?\b|deg\b)(?!\s*(?:c|f|celsius|fahrenheit|angle|fan)\b)", re.I)


def usual_scale(text: str) -> str | None:
    """Which degrees a page means when it does not say it: the ones it names somewhere else, or those of its other units."""
    text = plain(text)
    named = {mark[0] for _, _, mark in TEMPERATURE.findall(text)}
    if len(named) == 1:
        return named.pop()
    return "f" if re.search(r"\d\s*(?:cups?|oz|ounces?|lbs?|pounds?|inch(?:es)?)\b", text) else None


def read_temperature(text: str, scale: str | None = None) -> tuple[int, str] | None:
    """Degrees Celsius and the text to show. "scale" is what a number without C or F means."""
    text = plain(text)
    found = [(number(a), m) for a, _, m in TEMPERATURE.findall(text)]
    if not found and (bare := NO_SCALE.search(text) or re.fullmatch(r"(\d{3})(?:-\d{3})?", text)):
        found = [(float(bare[1]), scale or ("f" if float(bare[1]) >= 250 else "c"))]
    if not found:
        gas = re.search(rf"gas mark ({NUMBER})", text)
        return (round(121 + 14 * number(gas[1])), f"{round((121 + 14 * number(gas[1])) / 10) * 10} °C") if gas else None
    celsius = next((value for value, mark in found if mark[0] == "c"), None)
    if celsius is None:
        celsius = (found[0][0] - 32) / 1.8
        # Ovens go in steps of ten. Inside meat every degree counts, so there it is rounded up.
        celsius = round(celsius / 10) * 10 if celsius >= 100 else -int(-celsius // 1)
    return round(celsius), f"{round(celsius)} °C"


def in_centimetres(text: str) -> str:
    """Inches become centimetres. "9x13" and "9 by 13" baking dishes are always in inches."""
    def metric(match: re.Match) -> str:
        values = [f"{number(n) * 2.54:.1f}".removesuffix(".0") if number(n) * 2.54 < 10 else f"{number(n) * 2.54:.0f}"
                  for n in (match[1], match[2]) if n]
        values = [str(round(float(v) * 2) / 2).removesuffix(".0") or "0.5" for v in values]
        return "–".join(dict.fromkeys(values)) + " cm"

    def both(match: re.Match) -> str:
        sides, inches = [float(match[1]), float(match[2])], re.search(r"inch|\"", match[0])
        fits = inches or not known and all(5 <= side <= 18 for side in sides)
        return " x ".join(f"{side * 2.54:.0f}" for side in sides) + " cm" if fits else match[0]

    text = plain(text)
    known = re.search(r"\d\s*(?:cm|centimet)", text)
    text = re.sub(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)[\s-]*(?:inch(?:es)?|\")?\s*(?:x|by|×)\s*(\d{1,2}(?:\.\d+)?)\b(?:[\s-]*(?:inch(?:es)?\b|\"))?", both, text)
    return re.sub(rf"{RANGE}[\s-]*(?:inch(?:es)?\b|\"|in\b)", metric, text)


def read_other(text: str) -> str | None:
    """Sizes and counts such as "1-inch cubes"."""
    text = in_centimetres(text)
    text = re.sub(r"\d+/\d+", lambda m: f"{number(m[0]):.2f}".rstrip("0"), text)
    return text if numbers(text) or re.search(r"\d", text) else None
