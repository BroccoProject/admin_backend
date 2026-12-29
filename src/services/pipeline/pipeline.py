"""Turns a dish name, a link or pasted text into a draft recipe. AI finds and words things, code decides, people approve."""
import asyncio
import math
import re
from collections import Counter
from functools import lru_cache
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from domain.exceptions import InvalidInputError
from domain.recipes.allergens import allergens_in, names_of, unlisted
from domain.recipes.amounts import CONTAINERS, NUMBER, neat, piece_weight, plain, read_amount
from domain.recipes.british import british
from domain.recipes.card_amounts import Food as Measured, add, fit, named, share_out
from domain.recipes.difficulty import difficulty
from domain.recipes.matching import RAW, Names, alike, dish_words, is_cooked, same_name, tokens, without_amount
from domain.recipes.models import LONGEST_TIMER, MOST_MINUTES, MOST_PORTIONS, RecipeInput
from domain.recipes.rules import ON_THE_SIDE, USUAL_KCAL, Calculated, Food, calculate, family
from domain.recipes.safety import MEANWHILE, add_cue, cooking_cards, hides_raw, inside, mentions, raise_low, rule_for, stays_raw
from domain.recipes.skills import main_first
from domain.recipes.units import ML
from infrastructure.ai.base import AIBadAnswer, AILimitReached, AIUnavailable
from infrastructure.ai.service import TextAI
from infrastructure.database.models import ImportBatch, ImportItem, Ingredient, Recipe, Technique
from services.ingredients.foods import search_foods, usual_density
from services.ingredients.ingredient_service import IngredientService
from services.pipeline import forms
from services.pipeline.catalogue import SITES_NEEDED, listed_pages
from services.pipeline.checks import (
    OPTIONAL, OTHER_WAY, SERVING, card_problems, clean_facts, fact_problems, fill_in, hands_on, is_heading, other_nutrition, problem, real_differences, sentences, slots_of, tidy_quotes,
    with_timers,
)
from services.pipeline.pages import PageError, PageReader, one_way, page_text, site_of, with_headings
from services.pipeline.photos import PhotoFinder
from services.pipeline.translate import is_english, translated
from services.recipes.recalculate import FOOD_FIELDS, recalculate_recipes
from services.recipes.recipe_service import BY_AI, RecipeService
from services.recipes.videos import VideoFinder
from services.settings.settings_service import PanelSettings

STEPS = {
    "find": ("Find pages", "Code, or AI"), "read": ("Read pages", "Code"), "base": ("Choose base recipe", "Code"),
    "facts": ("Copy facts", "AI"), "check": ("Check facts", "Code"), "match": ("Match and calculate", "Code"),
    "write": ("Write cards", "AI"), "cards": ("Check and correct cards", "Code and AI"), "photos": ("Find photos", "Code and AI"),
    "videos": ("Find videos", "Code, or AI"),
}
COLOUR = re.compile(r"\b(?:red|green|yellow|orange)\b", re.I)
SPICE = re.compile(r"black|white|ground|grind|crack|corn|mill|turn|twist|dash|shake", re.I)
BONES = re.compile(r"\bbone[- ]?in\b|\bon the bone\b|\bwhole (?:chicken|turkey|duck)\b(?! (?:breast|thigh|leg|wing))|\bdrumsticks?\b|\bwings?\b|\bribs?\b(?![- ]?eye)|\blegs?\b|\bshanks?\b", re.I)
# How much of the weight in the shop is bone. The first word that is in the line counts.
BONE_SHARE = [(re.compile(rf"\b(?:{words})", re.I), share) for words, share in (
    ("wing", 0.45), ("rib", 0.35), ("shank", 0.35), ("drumstick|leg", 0.3), ("whole", 0.32), ("thigh", 0.2), ("", 0.25))]
BONELESS = re.compile(r"\bboneless\b", re.I)
FAT_SHARE = re.compile(r"\b([6-9]\d)\s*(?:%|(?:/|-)\s*\d{1,2}\b)")  # "85% lean" and "80/20"
# Another recipe hides behind such a line, so the page alone is not enough to cook the dish.
OTHER_RECIPE = re.compile(r"^\W*(?:\d+|one|an?|½|⅓|¼|half)?\s*(?:recipe|batch)\b|\brecipe (?:follows|below|here|in (?:the )?notes)\b|\b(?:this|see) recipe\b(?! notes?\b)", re.I)
SKIN = re.compile(r"\bskin[- ]on\b|\bwith (?:the )?skin\b|\bbone[- ]?in\b", re.I)
LOAF = {"baguette": 250, "ciabatta": 300, "loaf": 450, "loaves": 450}  # Grams of a whole bread, when the line counts breads and not slices.
CANNED = re.compile(rf"\b(?:{CONTAINERS}|canned|tinned|drained|juice|liquid)\b", re.I)
CHANGES_WHEN_COOKED = ("grain", "pulse", "meat", "poultry", "fish", "seafood")
HEAT = re.compile(r"\b(heat|boil|bake|fry|fried|oven|simmer|toast|grill|roast|microwave|cook|stove|sauté|saute|melt)", re.I)
# What rests in a kitchen besides meat. "Rest meat" does not explain these.
NO_MEAT = r"(?:rice|lasagnes?|frittata|cake|bread|pancakes?|dumplings?|pasta)"
RESTS_TOO = re.compile(rf"\b(?:dough|batter|pastry)\b|\brest (?:the )?{NO_MEAT}\b|\b{NO_MEAT} (?:to )?rest\b")
PREHEAT = re.compile(r"\brinse\b|\bpre-?heat\w*\b|\bheat (?:up )?the (?:air ?-?fryer|oven|grill)\b", re.I)
REHEATED = re.compile(r"\b(?:heated|hot|warm|warmed)\b[^.]*\bthrough\b", re.I)  # Then it was cooked on an earlier card.
DONE = re.compile(r"\b(cooked|done|pink|opaque|see-through|through|no longer red|flak\w*)\b", re.I)
PART = re.compile(r"\b(?:serv|optional|topping|garnish|slaw|sauce|gravy|dressing|salsa|glaze|marinade|seasoning|rub|crust|dough|frosting|icing|streusel|filling)", re.I)
CORRECTIONS = 2
A_LITTLE = 5  # Grams. Nobody has to confirm the cooking spray for the pan.
HEAVIEST = 5000  # Grams. An estimate above this is a mistake.


class Stop(Exception):
    """This dish ends here. The message tells the user why."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def as_text(cards: list[dict]) -> str:
    return "\n".join((f"- KEEP {n}: " if c.get("keep") else "- ") + f"{c['title']}: {c['text']}" + (f" Done when: {c['done_when']}" if c["done_when"] else "") for n, c in enumerate(cards, 1))


def final_draft(results: dict) -> dict:
    """What AI wrote, with its corrections."""
    return results["cards"].get("draft") or results["write"]["draft"]


def final_lines(results: dict) -> list[dict]:
    """The ingredient list as the recipe gets it: without extras that no card names, and with those that only a card names."""
    unused = results["cards"].get("unused", [])
    return [*(line for line in results["match"]["lines"] if line["ingredient_id"] not in unused), *results["cards"].get("extras", [])]


CARD_NUMBERS = re.compile(r"\b(?:cards?|steps?)\s+(\d+(?:\s*(?:,|and|&|or|to|-|–)\s*\d+)*)", re.I)
KEPT = re.compile(r"\W*KEEP (\d+)\b", re.I)


def named_cards(wish: str) -> set[int]:
    """ "Make cards 1 and 3-5 shorter" """
    found = set()
    for listed in CARD_NUMBERS.findall(wish):
        for first, last in re.findall(r"(\d+)(?:\s*(?:to|-|–)\s*(\d+))?", listed):
            found |= set(range(int(first), min(int(last or first), 99) + 1))
    return found


def last_cards(results: dict, data: RecipeInput, wish: str) -> list[dict]:
    """The cards as the recipe has them now, for AI. "keep" is the step of a card that a person wrote or changed, so AI must not replace it."""
    made, draft = results["cards"]["cards"], final_draft(results)["cards"]
    now = {str(line.ingredient_id): (line.amount, line.unit) for line in data.ingredients}
    ours = {line["ingredient_id"]: (line["amount"], line["unit"]) for line in final_lines(results)}

    def same(a: tuple, b: tuple) -> bool:
        return a[1] == b[1] and abs(float(a[0] or 0) - float(b[0] or 0)) < 0.01

    def untouched(card: dict, step) -> bool:
        parts = {str(i.ingredient_id): (i.amount, i.unit) for i in step.ingredients}
        return (
            not card.get("step_id") and not (step.image_url and not step.image_is_ai)
            and (card["title"], card["instruction"], card["done_when"] or None, card["duration_seconds"], card["technique_id"])
            == (step.title, step.instruction, step.done_when or None, step.duration_seconds, str(step.technique_id) if step.technique_id else None)
            and {i for i in card["ingredients"] if i in now} == parts.keys()
            # When the list got another amount, the steps followed it by themselves.
            and all(same(part, card.get("amounts", {}).get(i) or (None, None)) for i, part in parts.items() if i in ours and same(now[i], ours[i])))

    free, pairs = list(range(len(made))), {}
    for fits in (lambda n, i, step: made[n].get("step_id") == str(step.id), lambda n, i, step: untouched(made[n], step),
                 lambda n, i, step: made[n]["title"] == step.title, lambda n, i, step: n == i and len(made) == len(data.steps)):
        for i, step in enumerate(data.steps):
            if i not in pairs and (found := next((n for n in free if fits(n, i, step)), None)) is not None:
                pairs[i] = found
                free.remove(found)
    cards, chosen = [], named_cards(wish)
    for i, step in enumerate(data.steps):
        old = draft[pairs[i]] if i in pairs else None
        if old and untouched(made[pairs[i]], step):
            cards.append(old)
            continue
        cards.append({"title": step.title, "text": step.instruction, "done_when": step.done_when, "from_steps": old["from_steps"] if old else [],
                      "ingredients": old["ingredients"] if old else [], **({} if i + 1 in chosen else {"keep": str(step.id), "draft": old})})
    return cards


def far_apart(ours: tuple[int, int], page: tuple[float, float]) -> bool:
    """Energy that differs by more than 40 %, or as much protein, if that is at least 10 g."""
    def off(a: float, b: float) -> bool:
        return not 0.7 <= (a or 0.1) / (b or 0.1) <= 1.43
    return abs(ours[0] - page[0]) >= 50 and off(ours[0], page[0]) or abs(ours[1] - page[1]) >= 10 and off(ours[1], page[1])


def size(page: dict) -> int:
    """How many ingredients the dish itself has. A long list for the sauce or for serving does not make it another dish."""
    return sum(not PART.search(heading) for heading in page.get("groups") or []) or len(page["ingredients"])


def is_heated(facts: dict) -> bool:
    return bool(HEAT.search(" ".join(s["quote"] for s in facts["steps"])) or any(s["temperatures"] for s in facts["steps"]))


def whole(amount: tuple[float | None, str | None] | None) -> tuple[float, str] | None:
    return (float(amount[0]), amount[1]) if amount and amount[0] else None


def poured(food: Ingredient) -> bool:
    return bool(food.food_group in ("liquid", "condiment") or re.search(r"oil|milk|buttermilk|\bcream$", food.name))


def by_weight(food: Ingredient, amount: float | None, unit: str | None) -> tuple[float | None, str | None]:
    """A cup of rice is easier to weigh. Milk and oil stay in millilitres."""
    if unit == "ml" and amount and not poured(food) and food.grams_per_ml:
        return round(amount * float(food.grams_per_ml) / 5) * 5 or 5, "g"
    return amount, unit


def said_in_steps(steps: list[dict], food: Measured, others: list[str]) -> tuple[float, str] | None:
    """All amounts that the steps name, for a list that only says "oil"."""
    total = None
    for said in [said for step in steps for said in named(step["quote"], food, others) if isinstance(said, tuple)]:
        total = add(total, said, food)
    return total


@lru_cache(maxsize=2000)
def said_as(words: str) -> re.Pattern:
    """ "chop the onion" is also "chop the red onions" and "chop onions", and "sear" is "searing". But "fluff" is not "fluffy", and "rest" is not "restaurant"."""
    parts = [re.escape(word) for word in plain(words).split()]
    last = parts[-1] if parts else r"(?!)"
    ending = rf"{last[:-1]}(?:e[sd]?|ing)" if last.endswith("e") else rf"{last}(?:s|es|ed|ing)?"
    text = " ".join([*parts[:-1], ending]).replace("the ", r"(?:(?:the|your) (?:[\w-]+ )?)?")
    return re.compile(rf"\b{text}(?!\w)")


def technique_for(techniques: list[Technique], title: str, text: str, with_meat: bool) -> tuple[Technique | None, bool]:
    """The technique that a card itself names, and whether its title does. The page's step is often split into several cards, so it proves nothing."""
    for part in (title, text):
        words = re.sub(r"\bthe rest\b", " ", plain(part))
        meat = with_meat and not RESTS_TOO.search(words)
        found = [(match.start(), n) for n, t in enumerate(techniques) if meat or not t.name.lower().endswith("meat")
                 for w in t.words if (match := said_as(w).search(words))]
        if found:
            return techniques[min(found)[1]], part is title
    return None, False


def measured(food: Ingredient, *names: str) -> Measured:
    return Measured([*names, food.name], float(food.grams_per_piece or 0) or None, float(food.grams_per_ml or 0) or None)


def as_amount(food: Ingredient, grams: float) -> tuple[float, str]:
    """An estimated weight the way a cook measures this food: pieces of avocado, millilitres of milk, grams of everything else."""
    piece, density = float(food.grams_per_piece or 0), float(food.grams_per_ml or 0)
    if piece and grams >= 0.4 * piece:
        return max(round(grams / piece * 2) / 2, 0.5), "piece"
    return (neat(grams / density), "ml") if density and poured(food) else (neat(grams), "g")


def amount_text(amount: float, unit: str, grams: float | None) -> str:
    if unit == "piece":
        return f"{amount:g} piece{'s' * (amount > 1)} ({neat(grams):g} g)" if grams else f"{amount:g} piece{'s' * (amount > 1)}"
    return f"{amount:g} {unit}"


def measure(quote: str, name: str) -> str | None:
    """How the page measures it, such as "1 large scoop" of "1 large scoop vanilla ice cream". A cook may still want to know."""
    before = plain(quote).split(plain(name).split(" ")[0])[0].strip(" (")
    return before if re.fullmatch(rf"{NUMBER} [a-z]+(?: [a-z]+)?", before) and not re.search(r"\b(?:recipe|batch|portion|serving|homemade)", before) else None


ALCOHOL = re.compile(r"\b(?:wine|beer|ale|stout|lager|cider|vodka|rum|gin|whiske?y|bourbon|brandy|cognac|tequila|sherry|port|marsala|vermouth|sake|mirin|liqueur|prosecco|champagne)\b")


def right_values(e: forms.Estimate, name: str = "") -> bool:
    """Fat, carbohydrates and protein have to add up to the energy, otherwise the numbers are made up. Alcohol brings energy of its own."""
    parts, energy = (e.protein_g, e.carbs_g, e.fat_g), 4 * e.protein_g + 4 * e.carbs_g + 9 * e.fat_g
    fits = abs(energy - e.kcal) <= 0.25 * e.kcal + 20 or bool(ALCOHOL.search(name)) and energy <= e.kcal <= 350
    return min(parts) >= 0 and sum(parts) <= 101 and fits


def in_this_line(names: Names, name: str, known: Ingredient | None, fact: dict) -> tuple[str, Ingredient | None]:
    """The line of the page can say more than the name: the colour of a pepper, whether a thigh has its skin, or that rice is cooked."""
    if known is None:
        return name, None
    if known.name == "black pepper" and fact["unit"] == "piece" and fact["amount"] and not SPICE.search(fact["quote"]):
        colour = COLOUR.search(fact["quote"])  # "1 pepper" is a vegetable, "pepper" is a spice.
        known = names.find(f"{colour[0].lower() if colour else 'red'} pepper")
    elif known.name == "chicken thigh" and SKIN.search(fact["quote"]) and not re.search(r"skinless", fact["quote"], re.I):
        known = names.find("chicken thigh with skin") or known
    elif known.name in ("beef mince", "lean beef mince") and (lean := FAT_SHARE.search(fact["quote"])):  # Our lean one has 5 % fat, the other 20 %.
        known = names.find("lean beef mince" if int(lean[1]) >= 88 else "beef mince") or known
    # Cooked rice weighs almost three times as much as raw rice, so it is another entry.
    if known and is_cooked(fact["quote"]) and known.food_group in CHANGES_WHEN_COOKED and RAW.search(known.matched_to or ""):
        name = f"cooked {known.name}"
        known = names.by_words.get(tokens(name))
    return name, known


class Pipeline:
    # Two dishes must not add the same new ingredient at the same moment.
    one_at_a_time = asyncio.Lock()
    # The sites of dishes that are being worked on. They count for the limit of a site before their recipe is saved.
    bases: dict[UUID, str] = {}

    def __init__(self, sessions: async_sessionmaker[AsyncSession], admin_sessions: async_sessionmaker[AsyncSession],
                 settings: PanelSettings, ai: TextAI, local_ai: TextAI | None, pages: PageReader, photos: PhotoFinder,
                 videos: VideoFinder | None = None, youtube_key: str | None = None):
        self.sessions, self.admin_sessions, self.settings = sessions, admin_sessions, settings
        self.ai, self.local_ai, self.pages, self.photo_finder = ai, local_ai, pages, photos
        self.video_finder, self.youtube_key = videos, youtube_key

    async def _ask(self, form, task: str, system: str, prompt: str, web_search: bool = False, picture: bytes | None = None):
        question = {"task": task, "version": forms.VERSION, "system": system, "prompt": prompt, "web_search": web_search, "picture": picture}
        try:
            return await self.ai.ask(form, **question)
        except AILimitReached:
            if self.local_ai is None or web_search:
                raise
            return await self.local_ai.ask(form, **question)

    # 1. Find pages
    async def find(self, item: ImportItem) -> dict:
        given = None
        # Text is pasted when a site cannot be read, so its link is only the source.
        if item.link and not item.pasted_text:
            try:
                given = await self.pages.read(item.link)
            except PageError as error:
                raise Stop("failed", f"{error}. Open the page yourself and use 'Paste recipe text'.") from None
            item.name = re.sub(r"\(.*?\)|\brecipe\b", "", re.split(r"\s+[|–—]\s+", given["title"])[0], flags=re.I).strip() or given["title"]
        given, pasted, unsure = await self._in_english(item, given)
        found = await self._known(item, given["url"] if given else item.link)
        async with self.admin_sessions() as db:
            links = [url for url in await listed_pages(db, item.name, item.results.get("sites", [])) if site_of(url) != site_of(item.link or "")][:8]
        listed = len(links) + bool(item.link) >= SITES_NEEDED
        if not listed:
            links = await self._search(item.name, [site_of(item.link)] if item.link else [])
        return {"text": ("Translated into English. " if pasted or given and "original" in given else "") + f"{plural(len(links), 'link')} {'on the saved sites' if listed else 'found'}" + (", next to the given page" if given else ""),
                "links": links, "given": given, "pasted": pasted, "problems": unsure + found}

    async def _in_english(self, item: ImportItem, given: dict | None) -> tuple[dict | None, dict | None, list[dict]]:
        """A page or a pasted text in another language is translated before anything else happens. The name of the dish too, because it is searched in English."""
        lines = [*given["groups"], *given["ingredients"], *given["steps"]] if given else (item.pasted_text or "").splitlines()
        lines = [re.sub(r"\s+", " ", line).strip() for line in lines]
        if not any(lines) or is_english("\n".join(lines)):
            return given, None, []
        english, problems = await translated([item.name, *filter(None, lines)], self._ask)
        ours = [english.get(line, "") for line in lines]
        if not is_english("\n".join(ours)):
            raise Stop("failed", "The recipe could not be translated. Paste it in English.")
        item.name = english[item.name]
        pairs = [[new, line] for line, new in zip(lines, ours) if line]
        if not given:
            return None, {"text": "\n".join(ours), "original": pairs}, problems
        groups, foods = ours[:len(given["groups"])], ours[len(given["groups"]):][:len(given["ingredients"])]
        # "1 blacha" is one tray and not one portion, but code only knows the English word.
        servings = given["servings"] if given["servings"] != 1 else None
        return {**given, "title": item.name, "servings": servings, "groups": groups, "ingredients": foods, "steps": one_way(ours[len(groups) + len(foods):]), "original": pairs}, None, problems

    async def _known(self, item: ImportItem, url: str | None) -> list[dict]:
        async with self.sessions() as db:
            library = (await db.execute(select(Recipe.id, Recipe.title, Recipe.source_url))).all()
        # Dishes that are still in the queue count too, but only those before this one. Otherwise two of them would wait for each other.
        async with self.admin_sessions() as db:
            mine = (await db.execute(select(ImportBatch.created_at).where(ImportBatch.id == item.batch_id))).scalar_one()
            queue = (await db.execute(select(ImportItem.id, ImportItem.name, ImportItem.link).join(ImportBatch).where(
                ImportItem.status.in_(("waiting", "running")), ImportItem.recipe_id.is_(None), ImportItem.id != item.id,
                tuple_(ImportBatch.created_at, ImportItem.position) < (mine, item.position)))).all()
        problems = []
        for rows, where in ((library, "in the library"), (queue, "in the queue")):
            for recipe_id, title, source in rows:
                if recipe_id == item.recipe_id or item.results.get("anyway"):
                    continue
                if dish_words(title) == dish_words(item.name) or (url and source == url):
                    raise Stop("skipped", f"Already {where}: {title}")
                if alike(dish_words(title), dish_words(item.name)):
                    problems.append(problem("similar", f"Looks like '{title}', which is already {where}"))
        return problems

    async def _search(self, dish: str, without: list[str]) -> list[str]:
        prompt = f"Find 8 recipe pages from 8 different websites for this dish: {dish}"
        if without:
            prompt += f"\nDo not use these websites: {', '.join(without)}"
        answer = await self._ask(forms.FoundPages, "find", forms.FIND, prompt, web_search=True)
        by_site = {site_of(link.url): link.url for link in reversed(answer.links) if link.url.startswith("http")}
        return [url for site, url in reversed(by_site.items()) if site and site not in without][:8]

    # 2. Read pages
    async def read(self, item: ImportItem) -> dict:
        found = item.results["find"]
        pages, refused = [found["given"]] if found["given"] else [], []

        async def read_all(links: list[str]) -> None:
            for link, result in zip(links, await asyncio.gather(*(self.pages.read(u) for u in links), return_exceptions=True)):
                if isinstance(result, PageError):
                    refused.append({"url": link, "why": str(result)})
                elif isinstance(result, BaseException):
                    raise result
                elif result["site"] not in {p["site"] for p in pages}:
                    pages.append(result)

        await read_all(found["links"])
        if len([p for p in pages if same_name(item.name, p["title"])]) < SITES_NEEDED:
            await read_all(await self._search(item.name, sorted({p["site"] for p in pages} | {site_of(url) for url in (*(r["url"] for r in refused), item.link or "")} - {""})))
        text = f"{plural(len(pages), 'complete recipe')}" + (f", {len(refused)} could not be read" if refused else "")
        return {"text": text, "pages": pages, "refused": refused}

    # 3. Confirm the dish and choose the base recipe
    async def base(self, item: ImportItem) -> dict:
        pages = item.results["read"]["pages"]
        pasted = None
        if item.pasted_text:
            english = item.results["find"].get("pasted") or {"text": item.pasted_text, "original": None}
            pasted = {"url": item.link, "site": site_of(item.link or ""), "title": item.name, "text": f"{item.name}\n{english['text']}", "original": english["original"],
                      "servings": None, "minutes": None, "ratings": 0, "ingredients": [], "steps": []}
        async with self.sessions() as db:
            known = (await db.execute(select(Ingredient))).scalars().all()
            sources = (await db.execute(select(Recipe.source_url).where(Recipe.source_url.is_not(None)))).scalars().all()
        async with self.admin_sessions() as db:
            site = ImportItem.results["base"]["page"]["site"].as_string()
            rows = (await db.execute(select(ImportItem.id, site).where(
                ImportItem.status.in_(("waiting", "running")), ImportItem.recipe_id.is_(None), site.is_not(None)))).all()
        running = {key: name for key, name in (dict(tuple(r) for r in rows) | self.bases).items() if key != item.id}
        names = Names.build((i, i.name, i.aliases) for i in known)

        def main(page: dict) -> set[str]:
            if "text" in page:
                found = names.in_text(page["text"])
            else:
                found = [names.find(without_amount(line)) or without_amount(line).split(",")[0] for line in page["ingredients"]]
            result = set()
            for entry in found:
                if isinstance(entry, str):
                    result |= {family(entry, None)} if entry else set()
                elif not entry.is_pantry and entry.food_group not in ("spice", "fat", "liquid"):
                    result.add(family(entry.name, entry.food_group))
            return result

        mains = {id(p): main(p) for p in [*pages, *([pasted] if pasted else [])]}

        def same(a: dict, b: dict) -> bool:
            x, y = mains[id(a)], mains[id(b)]
            return bool(x and y) and len(x & y) / min(len(x), len(y)) >= 0.5

        used, limit, chosen = Counter([*map(site_of, sources), *running.values()]), self.settings.recipes_per_site, item.results.get("sites")
        named = [p for p in pages if same_name(item.name, p["title"])]
        given = pasted or (item.results["find"]["given"] and pages[0])
        if given and used[given["site"]] >= limit:
            raise Stop("failed", f"There are already {used[given['site']]} recipes from {given['site']}, and {limit} is the limit for one site.")
        candidates = [given] if given else [p for p in named if used[p["site"]] < limit and (not chosen or p["site"] in chosen)]
        if named and not candidates:
            raise Stop("failed", f"No usable recipe on {', '.join(chosen)}." if chosen else f"All sites with this dish already have {limit} recipes.")
        best, best_points, best_group, mixed = None, -1.0, [], 0
        for page in candidates:
            group = [p for p in named if p is not page and same(page, p)]
            readable = sum(read_amount(line) is not None for line in page["ingredients"]) / max(len(page["ingredients"]), 1)
            # A page with far more ingredients than the others often has several versions of the dish in one list.
            sizes = sorted(map(size, group))
            if sizes and not given and size(page) > 1.6 * sizes[len(sizes) // 2] + 2:
                mixed += 1
                continue
            points = len(group) + 2 * bool(page["servings"]) + 2 * bool(page["minutes"]) + 3 * readable + math.log10(page["ratings"] + 1)
            points -= 3 * any(OTHER_RECIPE.search(line) for line in page["ingredients"])
            if points > best_points:
                best, best_points, best_group = page, points, group
        if mixed and best is None:
            raise Stop("failed", "The page has several versions of this dish in one list, and recipes are never mixed. Try it with other websites, or with a link.")
        sites = {p["site"] for p in best_group} | ({best["site"]} if best and best["site"] else set())
        if len(sites) < SITES_NEEDED:
            raise Stop("failed", f"Not confirmed as a real dish. Only {len(sites)} of {SITES_NEEDED} needed sites have a complete recipe like this.")

        problems = []
        times = [p["minutes"] for p in best_group if p["minutes"]]
        if best["minutes"] and len(times) > 1:
            # The others differ a lot between themselves, so only a time far outside of all of them is odd.
            if not min(times) / 2 - 10 < best["minutes"] < max(times) * 2 + 10:
                problems.append(problem("time", f"The base recipe takes {best['minutes']} minutes, the others {min(times)} to {max(times)}"))
        self.bases[item.id] = best["site"]
        return {"text": f"The dish is on {len(sites)} sites. Base: {best['site'] or 'pasted text'}", "page": best,
                "others": [{k: p[k] for k in ("url", "site", "title", "minutes", "servings")} for p in best_group], "problems": problems}

    # 4. Copy facts
    async def facts(self, item: ImportItem) -> dict:
        page = item.results["base"]["page"]
        text = page_text(page)
        prompt = f"Source recipe between the lines.\n---\n{text}\n---\nCopy out the portions, the total time, every ingredient, and every step in order."
        facts = tidy_quotes(await self._ask(forms.Facts, "facts", forms.COPY, prompt))
        if mistakes := fact_problems(facts, text, page):
            again = tidy_quotes(await self._ask(forms.Facts, "facts", forms.COPY,
                                    f"{prompt}\n\nAn earlier answer had these mistakes. Avoid them:\n" + "\n".join(f"- {m['text']}" for m in mistakes)))
            if len(fact_problems(again, text, page)) < len(mistakes):
                facts = again
        return {"text": f"{plural(len(facts.ingredients), 'ingredient')} and {plural(len(facts.steps), 'step')}, each with its sentence from the page",
                "facts": facts.model_dump()}

    # 5. Check facts
    async def check(self, item: ImportItem) -> dict:
        page, facts = item.results["base"]["page"], forms.Facts.model_validate(item.results["facts"]["facts"])
        problems = fact_problems(facts, page_text(page), page)
        clean = clean_facts(facts, page)
        return {"text": plural(len(problems), "problem") if problems else "Every quote and number is on the page", "facts": clean, "problems": problems}

    # 6. Match ingredients and calculate
    async def match(self, item: ImportItem) -> dict:
        facts, page = item.results["check"]["facts"], item.results["base"]["page"]
        details, unsaid = await self._missing_details(item, facts)
        facts = {**facts, **details}
        async with self.one_at_a_time, self.sessions() as db:
            known, problems, aliases = await self._ingredients(db, facts)
            problems = unsaid + problems
            lines = self._lines(facts, known)
            every = (await db.execute(select(Ingredient))).scalars().all()
            listed = {word for i in facts["ingredients"] for word in tokens(i["quote"])} | {w for i in known for w in tokens(i.name)}
            names = Names.build((i, i.name, i.aliases) for i in every)
            also_listed = {i.id for fact in facts["ingredients"] for i in names.in_text(fact["quote"])} | {i.id for i in known}
            named_only: dict[Ingredient, tuple[str, str]] = {}
            for sentence in (s for step in facts["steps"] for s in sentences(step["quote"])):
                named, optional, serving = names.in_text(sentence), OPTIONAL.search(sentence), SERVING.search(sentence)
                before_serving = names.in_text(sentence[:serving.start()]) if serving and optional else {}
                if serving:  # "Serve with lemon wedges": nobody needs to know how many.
                    for line in lines:
                        if line["amount"] is None and not ON_THE_SIDE.search(line["prep_note"] or "") and any(str(i.id) == line["ingredient_id"] for i in named):
                            line["prep_note"] = ", ".join(filter(None, [line["prep_note"], "to serve"]))
                if OTHER_WAY.search(sentence):  # Only an idea of the author.
                    continue
                # So is "if desired, serve over pasta or rice". What the sentence names before that is a real optional extra.
                for extra, words in (before_serving if serving else named).items():
                    if extra.id in also_listed or {tokens(extra.name)[0], tokens(extra.name)[-1], words[-1]} & listed or extra.name == "water":
                        continue
                    if extra.name in ("salt", "black pepper") or optional:  # Needs no amount.
                        lines.append({**self._line(extra, None, None, "optional" if optional else None, "Only named in the steps", []), "word": " ".join(words)})
                        also_listed.add(extra.id)
                        listed |= {words[-1]}
                    else:
                        named_only.setdefault(extra, (" ".join(words), sentence))
            by_id = {str(i.id): i for i in every}
            if named_only:
                problems += await self._named_only(item.name, facts, lines, named_only)
            problems += await self._estimate(db, item.name, facts, lines, by_id)
            self._only_toppings(page, facts, lines, by_id, problems)
            foods = [self._food(line, by_id[line["ingredient_id"]]) for line in lines]
        result = calculate(foods, facts["servings"], facts["minutes"], [], [])
        problems += await self._compare_nutrition(page, foods, lines, result, facts["servings"], *other_nutrition(item.results))
        text = f"{result.protein_g} g protein, {result.kcal} kcal" if result.kcal is not None else "; ".join(result.problems)[:200]
        return {"text": text, "lines": lines, "problems": problems, "source": page["url"], "aliases": aliases, "details": details}

    async def _missing_details(self, item: ImportItem, facts: dict) -> tuple[dict, list[dict]]:
        """A page without a time or portions gets the usual time of the other sites, or an estimate of AI. A person confirms it."""
        missing = [key for key in ("servings", "minutes") if not facts[key]]
        times = sorted(p["minutes"] for p in item.results["base"]["others"] if p["minutes"])
        found = {"minutes": times[len(times) // 2]} if "minutes" in missing and len(times) > 1 else {}
        if set(missing) - found.keys():
            guess = await self._ask(forms.MissingDetails, "estimate", forms.DETAILS, page_text(item.results["base"]["page"]))
            for key, value, most in (("servings", guess.portions, MOST_PORTIONS), ("minutes", guess.minutes, MOST_MINUTES)):
                if key in missing and key not in found and 1 <= value <= most:
                    found[key] = value
        texts = {"servings": "The page does not say how many portions it makes. We estimated {}", "minutes": "The page does not say how long it takes. We estimated {} minutes"}
        return found, [problem("estimate", texts[key].format(value), field=key, value=value) for key, value in found.items()]

    @staticmethod
    def _food(line: dict, ingredient: Ingredient) -> Food:
        return Food(name=ingredient.name, amount=line["amount"], unit=line["unit"], prep_note=line["prep_note"], **{k: getattr(ingredient, k) for k in FOOD_FIELDS})

    @staticmethod
    def _listed(lines: list[dict]) -> list[str]:
        return [f"{n}. {'; '.join(line['quotes']) if line['facts'] else line['name']}" for n, line in enumerate(lines, 1)]

    @staticmethod
    def _estimated(line: dict, text: str) -> dict:
        """A question with its answer already filled in. Changing the amount in the editor answers it too."""
        return problem("estimate", text, **{key: line[key] for key in ("ingredient_id", "amount", "unit")})

    async def _named_only(self, dish: str, facts: dict, lines: list[dict], named: dict[Ingredient, tuple[str, str]]) -> list[dict]:
        """Foods that only the steps name. Mostly the list has them under another name, or the page only has an idea for serving.
        What is really missing goes on the list, with an estimated amount."""
        answer = await self._ask(forms.NamedFoods, "named", forms.NAMED, "\n".join([
            f"Dish: {dish}, {facts['servings'] or 'unknown number of'} portions", "", "Ingredient list:", *self._listed(lines), "", "Steps:", *(f"- {s['quote']}" for s in facts["steps"]),
            "", "Foods to explain:", *(f"{n}. '{words}' in '{sentence}'" for n, (words, sentence) in enumerate(named.values(), 1))]))
        said, count, problems = {f.number: f for f in answer.named}, len(lines), []
        listed = [i["name"] for i in facts["ingredients"]]
        for number, (food, (words, _)) in enumerate(named.items(), 1):
            about = said.get(number)
            if about and (about.kind in ("made here", "only an idea") or about.kind == "on the list" and 1 <= (about.line or 0) <= count):
                continue
            if about and (exact := said_in_steps(facts["steps"], measured(food, words), listed)):  # The page says how much, so nobody has to confirm it.
                lines.append({**self._line(food, *exact, None, "Only named in the steps", []), "word": words})
                continue
            if not about or not 0 < (about.grams or 0) <= HEAVIEST:
                problems.append(problem("unlisted", f"The steps name something that is not on the ingredient list: {food.name}"))
                continue
            line = {**self._line(food, *as_amount(food, about.grams), None, "Only named in the steps", []), "word": words}
            lines.append(line)
            if about.grams > A_LITTLE:
                problems.append(self._estimated(line, f"The steps use {food.name}, but the page's list does not have it. "
                                                      f"We added {amount_text(line['amount'], line['unit'], self._food(line, food).grams)}"))
        return problems

    async def _estimate(self, db: AsyncSession, dish: str, facts: dict, lines: list[dict], by_id: dict[str, Ingredient]) -> list[dict]:
        """AI estimates what the page leaves open, because nobody could look it up. A person sees each value and confirms or changes it."""
        weighed = []
        for line in lines:
            food = by_id[line["ingredient_id"]]
            if line["amount"] and line["unit"] in ML and not food.grams_per_ml:
                food.grams_per_ml = usual_density(food.name, food.food_group) or 0.6
                weighed.append(food.id)
                for row in (line, *line.get("parts", [])):
                    row["amount"], row["unit"] = by_weight(food, row["amount"], row["unit"])
        vague = {n for n, fact in enumerate(facts["ingredients"], 1) if fact["unclear"]}
        still_open = {}
        for number, line in enumerate(lines, 1):
            food = self._food(line, by_id[line["ingredient_id"]])
            unsaid = line["amount"] is None and bool(vague & set(line["facts"])) and not ON_THE_SIDE.search(line["prep_note"] or "")
            if food.grams is None or unsaid or not food.has_values:
                still_open[number] = food.grams is None or unsaid
        problems = []
        if still_open:
            answer = await self._ask(forms.Estimates, "estimate", forms.ESTIMATE, "\n".join([
                f"Dish: {dish}, {facts['servings'] or 'unknown number of'} portions", "", "Ingredient list:", *self._listed(lines),
                "", "Lines to estimate:", *(f"{n}. {lines[n - 1]['name']}" for n in still_open)]))
            for e in answer.lines:
                if e.line not in still_open:
                    continue
                line, no_weight = lines[e.line - 1], still_open[e.line]
                food = by_id[line["ingredient_id"]]
                if not self._food(line, food).has_values and right_values(e, food.name):
                    await IngredientService(db).save(food.id, {"name": food.name, "aliases": food.aliases, "confirmed": False, "matched_to": "Estimated by AI",
                                                               **{k: round(getattr(e, k), 1) for k in ("kcal", "protein_g", "carbs_g", "fat_g")}})
                if no_weight and 0 <= e.grams <= HEAVIEST:
                    problems.append(self._weigh(line, food, e, facts))
        if weighed:
            await db.flush()
            await recalculate_recipes(db, using=weighed)
            await db.commit()
        return problems  # What is still open has no weight, and that already stops the recipe from being published.

    def _weigh(self, line: dict, food: Ingredient, e: forms.Estimate, facts: dict) -> dict:
        """Puts an estimated weight into the line, and says so."""
        quote = line["quotes"][0][:80]
        if e.grams < 0.5:
            line["amount"], line["unit"], line["prep_note"] = None, None, ", ".join(filter(None, [line["prep_note"], "optional"]))
            return self._estimated(line, f"'{quote}' looks like a note. We made {food.name} optional and count nothing for it")
        if line["amount"] is None:
            line["amount"], line["unit"] = as_amount(food, e.grams)
            return self._estimated(line, f"The page does not say how much {food.name} it needs. "
                                         f"We estimated {amount_text(line['amount'], line['unit'], self._food(line, food).grams)}") | {"unsaid": True}
        if e.counted and line["unit"] == "piece":  # Later recipes get the weight of a piece only after a person agreed.
            count, piece = float(line["amount"]), neat(e.grams / float(line["amount"]))
            line["amount"], line["unit"] = neat(count * piece), "g"
            line["prep_note"] = ", ".join(filter(None, [line["prep_note"], f"{count:g} piece{'s' * (count != 1)}"]))
            return self._estimated(line, f"'{quote}': we estimated that one weighs {piece:g} g") | {"piece": piece}
        name = facts["ingredients"][line["facts"][0] - 1]["name"] if line["facts"] else food.name
        line["amount"], line["unit"] = neat(e.grams), "g"
        line["prep_note"] = ", ".join(filter(None, [line["prep_note"], measure(line["quotes"][0], name)])) or None
        return self._estimated(line, f"The page says '{quote}'. We estimated {line['amount']:g} g")

    def _only_toppings(self, page: dict, facts: dict, lines: list[dict], by_id: dict[str, Ingredient], problems: list[dict]) -> None:
        """Avocado without an amount can be a part of the dish or only a topping. If the page's own energy fits better without it, the page
        does not count it either. Then it is there to serve, and nobody has to confirm an amount."""
        def kcal() -> int | None:
            return calculate([self._food(line, by_id[line["ingredient_id"]]) for line in lines], facts["servings"], None, [], []).kcal

        for guess in [p for p in problems if p.get("unsaid")]:
            line = next(line for line in lines if line["ingredient_id"] == guess["ingredient_id"])
            counted, before = kcal(), dict(line)
            line.update(amount=None, unit=None, prep_note=", ".join(filter(None, [line["prep_note"], "to serve"])))
            without = kcal()
            if page.get("kcal") and None not in (counted, without) and abs(without - page["kcal"]) + 20 < abs(counted - page["kcal"]):
                problems.remove(guess)
            else:
                line.update(before)

    async def _compare_nutrition(self, page: dict, foods: list[Food], lines: list[dict], result: Calculated, servings: int | None,
                                 given: tuple[float, float] | None, others: list[tuple[float, float]]) -> list[dict]:
        """Many pages give their own numbers. When ours are far away, one of the two is wrong. In a test with 316 pages it was mostly the page,
        so the other sites decide first. If they do not agree with us either, AI looks at our lines, and a line that could explain the difference
        is worth a question. Numbers that are far away from everything always are, and so is a portion that nobody would eat."""
        ours = (result.kcal, result.protein_g)
        usual = tuple(sorted(values)[len(values) // 2] for values in zip(*others)) if len(others) > 1 else None
        known = [values for values in (given, usual) if values]
        if ours[0] is None or any(not far_apart(ours, values) for values in known):
            return []
        odd = [] if USUAL_KCAL[0] <= ours[0] <= USUAL_KCAL[1] else [
            problem("nutrition", f"A portion has {ours[0]} kcal, which is unusual. Check the amounts and the {plural(servings, 'portion')}", unusual=True)]
        if not known:
            return odd
        page_values = known[0]
        told = f"The page says {page_values[0]:.0f} kcal and {page_values[1]:.0f} g protein for a portion." if given else ""
        if usual:
            told = f"{told} Other websites with this dish say about {usual[0]:.0f} kcal and {usual[1]:.0f} g protein.".strip()

        def adds(food: Food, grams: float) -> tuple[float, float]:
            return tuple(grams * float(value) / 100 / servings for value in (food.kcal, food.protein_g))

        def explains(food: Food, wrong: forms.WrongLine) -> bool:
            """AI's weight is never used, it only shows if this line can be the reason: the gap has to shrink by a third."""
            if wrong.kind == "another food":
                return adds(food, food.grams)[0] >= 0.3 * abs(ours[0] - page_values[0])
            changes = [new - old for new, old in zip(adds(food, max(wrong.eaten_grams, 0)), adds(food, food.grams))]
            return any(abs(mine + change - theirs) <= 0.67 * abs(mine - theirs) for mine, change, theirs, least in
                       zip(ours, changes, page_values, (50, 10)) if abs(mine - theirs) >= least)

        answer = await self._ask(forms.WrongLines, "nutrition", forms.COMPARE_NUTRITION, "\n".join([
            f"Recipe: {page['title']}, {plural(servings, 'portion')}",
            f"{told} We calculated {ours[0]} kcal and {ours[1]} g protein.", "",
            *(f"{n}. '{'; '.join(line['quotes'])}' -> {food.name}, {food.grams:.0f} g, adds {adds(food, food.grams)[0]:.0f} kcal and {adds(food, food.grams)[1]:.0f} g protein"
              for n, (food, line) in enumerate(zip(foods, lines), 1))]))
        found, says = [], " and ".join(f"{who} {values[0]:.0f} kcal and {values[1]:.0f} g" for who, values in (("the page says", given), ("other sites say", usual)) if values)
        for wrong in answer.wrong:
            if 1 <= wrong.line <= len(foods):
                food, line = foods[wrong.line - 1], lines[wrong.line - 1]
                if explains(food, wrong):
                    found.append(problem("nutrition", f"We get {ours[0]} kcal and {ours[1]} g protein, {says}. "
                                                      f"'{line['quotes'][0]}' counts as {food.grams:.0f} g {food.name}. {wrong.why}"))
        if not found and all(not 0.4 <= ours[0] / values[0] <= 2.5 for values in known):
            found.append(problem("nutrition", f"We get {ours[0]} kcal and {ours[1]} g protein, {says}. Check the amounts and the {plural(servings, 'portion')}"))
        return found[:2] or odd

    async def _ingredients(self, db: AsyncSession, facts: dict) -> tuple[list[Ingredient], list[dict], list[dict]]:
        """One ingredient from our list for every fact, in the same order. Missing ones are added, but not confirmed.
        Also what a person has to look at, and other names to remember once the recipe is published."""
        problems, aliases = [], []
        every = (await db.execute(select(Ingredient).order_by(Ingredient.name))).scalars().all()
        names = Names.build((i, i.name, i.aliases) for i in every)
        found, wanted, empty = {}, [], {}
        quoted = [fact["quote"] for fact in facts["ingredients"]]
        for fact in facts["ingredients"]:
            name = re.sub(r"[\"“”]", "", fact["name"])  # ground "meatloaf mix"
            known = names.find(name)
            if known is None and quoted.count(fact["quote"]) == 1:  # In "avocado, jalapeno and cheese" the line would say avocado for the cheese.
                known = names.find(without_amount(fact["quote"]))
            name, known = in_this_line(names, name, known, fact)
            if known and known.kcal is None and not known.confirmed:  # An earlier run found no values. Maybe there is a better match now.
                empty[name], known = known, None
            if known and found.get(name) not in (None, known):  # "1 pepper, sliced" and "salt and pepper" are two foods with one name.
                name = f"{name} ({fact['quote']})"
            wanted.append(name)
            found[name] = known
        if missing := [name for name, ingredient in found.items() if ingredient is None]:
            ours = {n: i for n, i in enumerate((i for i in every if i not in empty.values()), 1)}
            foods = {n: food for n, food in enumerate((f for name in missing for f in search_foods(name, 8)), 1)}
            quotes = {name: fact["quote"] for name, fact in zip(wanted, facts["ingredients"])}
            answer = await self._ask(forms.SuggestedFoods, "match", forms.MATCH, "\n".join([
                "Ingredients to match, with the line from the recipe:", *(f"- {name} ({quotes[name]})" for name in missing),
                "", "Our list:", ", ".join(f"{n} {i.name}" for n, i in ours.items()),
                "", "Food entries:", *(f"{n} {food.name}" for n, food in foods.items())]))
            suggested = {s.name.lower(): s for s in answer.foods}
            for name in missing:
                guess = suggested.get(name.lower())
                same = ours.get(guess.same_as) if guess else None
                if same and not (name.startswith("cooked ") and RAW.search(same.matched_to or "")):
                    found[name] = same
                    if hides_raw(name, same.name, same.food_group):  # True for this page at most, so the name is never remembered.
                        if rule_for(name, same.food_group, quotes[name]):
                            problems.append(problem("match", f"The page says '{name}'. We used {same.name}. Check that it is not raw", ingredient_id=str(same.id)))
                        continue
                    alias = {"alias": name.lower(), "ingredient_id": str(same.id)}
                    if self._same_food(name, guess, same):
                        aliases.append(alias)
                    else:
                        problems.append(problem("match", f"The page says '{name}'. We used {same.name}", **alias))
                    continue
                food = foods.get(guess.food_entry) if guess else None
                # "kidney beans in chilli sauce" fits no entry. The food without its sauce is close, but a person has to agree.
                if food is None and " in " in name and (plainer := names.find(name.split(" in ")[0])):
                    found[name] = plainer
                    problems.append(problem("match", f"The page says '{name}'. We used {plainer.name}", alias=name.lower(), ingredient_id=str(plainer.id)))
                    continue
                values = {"kcal": food.kcal, "protein_g": food.protein, "carbs_g": food.carbs, "fat_g": food.fat, "grams_per_ml": food.grams_per_ml,
                          "fdc_id": food.fdc_id, "matched_to": f"Closest: {food.name}"} if food else {}
                if values and not values["grams_per_ml"]:
                    values["grams_per_ml"] = usual_density(name.lower(), guess.food_group)
                about = {"food_group": guess.food_group, "contains_meat": guess.contains_meat} if guess else {}
                about["allergens"] = sorted({*(guess.allergens if guess else []), *allergens_in(name)})  # AI forgets some, so code adds the obvious ones.
                try:
                    old = empty.get(name)
                    new_id = await IngredientService(db).save(old and old.id, {
                        "name": old.name if old else re.sub(r"\s*\(.*?\)", "", name).strip() or name, "aliases": old.aliases if old else [], "confirmed": False, **values, **about})
                    found[name] = await db.get(Ingredient, new_id)
                except InvalidInputError:  # Two names that only differ in capital letters.
                    short = re.sub(r"\s*\(.*?\)", "", name).strip() or name
                    found[name] = (await db.execute(select(Ingredient).where(Ingredient.name == short.lower()))).scalar_one()
        return [found[name] for name in wanted], problems, aliases

    @staticmethod
    def _same_food(name: str, guess: forms.SuggestedFood, ours: Ingredient) -> bool:
        """AI says that two names mean the same food. Code agrees when it has the same kind and allergens, or when only a word was added,
        such as "paprika powder". "Almond butter" is not butter, because the allergens differ."""
        added = set(tokens(ours.name)) - {"ground", "dried", "fresh"} <= set(tokens(name))
        kind = guess.food_group == ours.food_group and guess.contains_meat == ours.contains_meat
        # AI often forgets sulphites. What the panel shows always comes from our own list.
        return set(guess.allergens) - {"sulphites"} == set(ours.allergens) - {"sulphites"} and (kind or added)

    @staticmethod
    def _line(ingredient: Ingredient, amount: float | None, unit: str | None, prep: str | None, quote: str, facts: list[int], heading: str = "") -> dict:
        """The heading above a line counts too: "Gravy (optional)" makes all its lines optional."""
        said = f"{quote} {heading}"
        aside = ON_THE_SIDE.search(said)
        if re.search(r"\boptional\b", said, re.I) and "optional" not in (prep or "").lower():
            prep = f"{prep}, optional" if prep else "optional"
        elif amount is None and aside and not ON_THE_SIDE.search(prep or ""):
            note = "to serve" if aside[1].lower() == "toppings" else aside[1].lower()
            prep = f"{prep}, {note}" if prep else note
        amount, unit = by_weight(ingredient, amount, unit)
        return {"ingredient_id": str(ingredient.id), "name": ingredient.name, "amount": amount, "unit": unit, "prep_note": prep, "quotes": [quote],
                "facts": facts}

    @staticmethod
    def _weighed(fact: dict, ingredient: Ingredient) -> tuple[float | None, str | None, str | None]:
        """Amount, unit and note. The page's own weight counts more than the usual weight of a piece. Only what people eat is weighed,
        so bones and the liquid of a can are taken off, and the note says what to buy."""
        quote, amount, unit, prep, usual = fact["quote"], fact["amount"], fact["unit"], fact["prep"], float(ingredient.grams_per_piece or 0)
        if amount and unit == "piece" and (bread := re.search(rf"^[^,(]*\b({'|'.join(LOAF)})\b", quote, re.I)) and not re.search(r"^[^,(]*\bslices?\b", quote, re.I):
            return amount * LOAF[bread[1].lower()], "g", prep
        if re.search(r"\b(?:bones?|carcass)$", fact.get("name", ""), re.I):  # A ham bone gives taste to the soup. What it weighs is not eaten.
            count = f"{amount:g} {'piece' if amount == 1 else 'pieces'} " if amount and unit == "piece" else ""
            return None, None, ", ".join(filter(None, [prep, f"{count}for the taste"]))
        pieces = None
        if found := piece_weight(quote):
            count, grams, each = found
            if each is None and usual:  # "4 fillets (170 g)": the weight that is closer to a usual fillet is the right one.
                each = abs(math.log(grams / usual)) < abs(math.log(grams / count / usual))
            amount, unit, pieces = grams * count if each else grams, "g", count
        if unit != "g" or not amount:
            return amount, unit, prep
        without, left = None, amount
        # "Bone-in thighs (see notes to use boneless)" have bones, and so has a "12 pound turkey".
        said = quote if BONES.search(quote) else f"{quote} {ingredient.name}"
        bones, boneless = BONES.search(said), BONELESS.search(quote)
        if ingredient.food_group in ("meat", "poultry") and bones and not (boneless and (boneless.start() < bones.start() or not re.match(r"bone|on the", bones[0], re.I))):
            without, left = "bones", amount * (1 - next(share for words, share in BONE_SHARE if words.search(said)))
        elif "drained solids" in (ingredient.matched_to or "") and CANNED.search(quote) and "drained weight" not in quote.lower():
            without, left = "liquid", amount * (0.6 if ingredient.food_group == "pulse" else 0.7)
        if pieces and usual and 0.9 < left / (pieces * usual) < 1.1:
            return pieces, "piece", prep
        notes = [prep or ("drained" if without == "liquid" else None), f"{pieces:g} pieces" if pieces and pieces > 1 else None]
        note = ", ".join(filter(None, notes))
        if without:
            left = round(left / 10) * 10 or amount
            note = f"{note} ({amount:g} g with {without})".strip()
        return left, "g", note or None

    def _lines(self, facts: dict, known: list[Ingredient]) -> list[dict]:
        lines: dict[str, dict] = {}
        for index, (fact, ingredient) in enumerate(zip(facts["ingredients"], known), 1):
            new = self._line(ingredient, *self._weighed(fact, ingredient), fact["quote"], [index], fact.get("group", ""))
            new["parts"] = [{"fact": index, "amount": new["amount"], "unit": new["unit"]}]
            old = lines.setdefault(new["ingredient_id"], new)
            if old is new:
                continue
            # The same food twice, such as oil for the pan and for the sauce, becomes one line. The cards still need both amounts.
            for key in ("quotes", "facts", "parts"):
                old[key] += new[key]
            both = [(line["amount"], line["unit"]) if line["amount"] is not None else None for line in (old, new)]
            old["amount"], old["unit"] = add(*both, measured(ingredient)) or (None, None)
            if ON_THE_SIDE.search(old["prep_note"] or "") and not ON_THE_SIDE.search(new["prep_note"] or ""):  # Only one of them is optional.
                old["prep_note"] = ", ".join(note for note in old["prep_note"].split(", ") if not ON_THE_SIDE.search(note)) or new["prep_note"]
        by_id = {str(i.id): i for i in known}
        for key, line in lines.items():
            if line["amount"] is None and not ON_THE_SIDE.search(line["prep_note"] or ""):
                own = [facts["ingredients"][n - 1]["name"] for n in line["facts"]]
                if said := said_in_steps(facts["steps"], measured(by_id[key], *own), [i["name"] for i in facts["ingredients"] if i["name"] not in own]):
                    line["amount"], line["unit"] = by_weight(by_id[key], *said)
                    line["parts"] = [{"fact": line["facts"][0], "amount": line["amount"], "unit": line["unit"]}]
        return list(lines.values())

    # 7. Write cards
    @staticmethod
    def _write_prompt(item: ImportItem) -> str:
        facts = item.results["check"]["facts"]
        ours = {number: line["name"] for line in item.results["match"]["lines"] for number in line["facts"]}

        def name(number: int, fact: dict) -> str:
            # Only "pepper" could also be the spice.
            return ours[number] if re.match(r"peppers?\b", fact["name"], re.I) and ours.get(number, "").endswith("pepper") else fact["name"]

        extras = [line.get("word", line["name"]) for line in item.results["match"]["lines"] if not line["facts"] and "optional" in (line["prep_note"] or "")]

        def fact_line(number: int, step: dict) -> str:
            marks = [f"{{{slot['id']}}} = {slot['label']}" for kind in ("times", "temperatures", "others") for slot in step[kind]]
            return (f"{number}. {step['quote']}" + (f"\n   Placeholders: {', '.join(marks)}" if marks else "")
                    + (f"\n   Done when: {step['done_when']}" if step["done_when"] else ""))

        twice = Counter(i["name"].lower() for i in facts["ingredients"])

        def ingredient(number: int, fact: dict) -> str:
            line = f"{number}. {name(number, fact)}" + (" (optional)" if re.search(r"\boptional\b", fact["quote"], re.I) else "")
            waits = ", ".join(f"{{{slot['id']}}} = {slot['label']}" for slot in fact.get("times", []))  # Such as noodles that have to soak first.
            return line + (f" (the line '{fact['quote']}')" if waits or twice[fact["name"].lower()] > 1 else "") + (f"\n   Placeholders: {waits}" if waits else "")

        prompt = "\n".join([
            f"Dish: {item.name}", *([f"The page calls the cuisine: {cuisine}"] if (cuisine := item.results["base"]["page"].get("cuisine")) else []), "", "Ingredients:",
            *with_headings([(i.get("group", ""), ingredient(n, i)) for n, i in enumerate(facts["ingredients"], 1)]),
            *([f"Optional extras without a number: {', '.join(extras)}"] if extras else []),
            "", "Steps of the source:", *(fact_line(n, step) for n, step in enumerate(facts["steps"], 1))])
        if item.wish and (last := item.results.get("last_draft")):
            prompt += f"\n\nYour last cards:\n{as_text(last['cards'])}"
            if any(card.get("keep") for card in last["cards"]):
                prompt += ("\n\nA person wrote the cards marked KEEP. They stay exactly as they are. Where such a card belongs, answer with a card that has only "
                           'its mark as the title, such as "KEEP 2", and an empty text. Every mark has to be there exactly once.')
            prompt += f"\n\nA person read them and asks for this change. The rules and facts above still apply:\n{item.wish}"
        return prompt

    @staticmethod
    def _with_kept(item: ImportItem, draft: forms.CardsDraft) -> tuple[forms.CardsDraft, dict[int, str]]:
        """AI only says where the cards of a person belong. The checks see AI's own earlier card there, because its numbers are placeholders.
        Also which card numbers belong to which steps of the recipe."""
        last = item.results["last_draft"]["cards"] if item.wish and "last_draft" in item.results else []
        wanted = {n: card for n, card in enumerate(last, 1) if card.get("keep")}
        marks = [int(m[1]) if (m := KEPT.match(card.title)) else None for card in draft.cards]
        if sorted(m for m in marks if m) != sorted(wanted):
            raise AIBadAnswer("AI left out a card that you wrote yourself.")
        cards = [card if mark is None else forms.CardDraft.model_validate(wanted[mark]["draft"] or wanted[mark]) for card, mark in zip(draft.cards, marks)]
        return draft.model_copy(update={"cards": cards}), {n: wanted[mark]["keep"] for n, mark in enumerate(marks, 1) if mark}

    async def write(self, item: ImportItem) -> dict:
        prompt = self._write_prompt(item)
        draft = await self._ask(forms.CardsDraft, "cards", forms.WRITE, prompt)
        try:
            self._with_kept(item, draft)
        except AIBadAnswer:
            draft = await self._ask(forms.CardsDraft, "cards", forms.WRITE, f"{prompt}\n\nAn earlier answer did not have every KEEP mark exactly once. Check that.")
            self._with_kept(item, draft)
        return {"text": f"{plural(len(draft.cards), 'card')}, with placeholders instead of numbers", "draft": draft.model_dump()}

    # 8. Check cards, and let AI correct them
    async def cards(self, item: ImportItem) -> dict:
        facts, lines = item.results["check"]["facts"], item.results["match"]["lines"]
        answer = forms.CardsDraft.model_validate(item.results["write"]["draft"])
        draft, kept = self._with_kept(item, answer)
        async with self.sessions() as db:
            techniques = (await db.execute(select(Technique).order_by(Technique.name))).scalars().all()
            every = (await db.execute(select(Ingredient).order_by(Ingredient.name))).scalars().all()
        library = Names.build((i, i.name, i.aliases or []) for i in every)
        ids = {line["ingredient_id"] for line in lines}
        ingredients = {str(i.id): i for i in every if str(i.id) in ids}
        best, corrected = None, 0
        for attempt in range(CORRECTIONS + 1):
            made, problems, unsafe = await self._check_cards(draft, facts, lines, techniques, ingredients)
            for number, step_id in kept.items():
                made[number - 1]["step_id"] = step_id
            extras, unknown = self._only_on_cards(made, lines, ingredients, library, item.name, kept)
            problems += unknown
            problems = [p for p in problems if p.get("card") not in kept]  # Nobody will read our version of these cards.
            if best and len(problems) >= len(best[2]):
                break  # It did not help, and the same question gets the same answer.
            best, corrected = (draft, made, problems, unsafe, extras), attempt
            if not problems or attempt == CORRECTIONS:
                break
            try:
                answer = await self._ask(forms.CardsDraft, "cards", forms.WRITE, "\n".join([
                    self._write_prompt(item), "", "These cards are almost right:", as_text(answer.model_dump()["cards"]), "",
                    "A careful reader found these mistakes. Correct them and leave everything else as it is:", *(f"- {p['text']}" for p in problems)]))
                draft, kept = self._with_kept(item, answer)
            except AIBadAnswer:
                break
        draft, made, problems, unsafe, extras = best
        for extra in extras:
            on_card = made[extra["card"] - 1]["ingredients"]
            on_card += {extra["line"]["ingredient_id"]} - set(on_card)
        listed = {line["ingredient_id"] for line in lines}
        # "Every ingredient is used in a step" and "Every allergen is on the list" are checked again after every change, so they are no problems of their own.
        problems = [p for p in problems if not p.pop("publishing", False)] + unsafe  # AI never gets the last ones. It would start to cook sushi.
        on_cards = {i for card in made for i in card["ingredients"]}
        text = plural(len(problems), "problem") if problems else "All ingredients, times and temperatures are used"
        return {"text": text + (f", after {plural(corrected, 'correction')}" if corrected else ""), "cards": made, "problems": problems, "draft": draft.model_dump(),
                "extras": list({extra["line"]["ingredient_id"]: extra["line"] for extra in extras if extra["line"]["ingredient_id"] not in listed}.values()),
                # An optional extra that no card names is not worth a place on the list.
                "unused": [line["ingredient_id"] for line in lines if not line["facts"] and line["ingredient_id"] not in on_cards]}

    def _only_on_cards(self, cards: list[dict], lines: list[dict], ingredients: dict[str, Ingredient], library: Names, dish: str, kept: dict[int, str]) -> tuple[list[dict], list[dict]]:
        """Foods with an allergen that a card names and the list does not have. "Serve with peanuts if you like" puts peanuts on the list as an extra,
        so the app warns about them. Anywhere else the card is wrong, and AI corrects it."""
        on_cards = {i for card in cards for i in card["ingredients"]}
        foods = [ingredients[line["ingredient_id"]] for line in lines if line["facts"] or line["ingredient_id"] in on_cards]
        listed, known = [name for food in foods for name in (food.name, *(food.aliases or []))], {a for food in foods for a in food.allergens or []}
        extras, problems = [], []
        for number, card in enumerate(cards, 1):
            if number in kept:
                continue  # Nobody will read our version of this card.
            for sentence in sentences(f"{card['title']}. {card['instruction']} {card['done_when'] or ''}"):
                optional = OPTIONAL.search(sentence)
                for food in unlisted(sentence, listed, known, library, dish):
                    if food.key and (optional or SERVING.search(sentence)):
                        line = {**self._line(food.key, None, None, "optional" if optional else "to serve", "Only named in the steps", []), "word": food.words}
                        extras.append({"card": number, "line": line})
                    else:
                        problems.append(problem("cards", f"Card {number} names {food.words}, which is not on the ingredient list ({names_of(food.allergens)}). Leave it out", card=number, publishing=True))
        return extras, problems

    async def _check_cards(self, draft: forms.CardsDraft, facts: dict, lines: list[dict], techniques: list[Technique],
                           ingredients: dict[str, Ingredient]) -> tuple[list[dict], list[dict], list[dict]]:
        """The finished cards, what is wrong with them, and what could be unsafe to eat."""
        problems, slots = card_problems(draft, facts), slots_of(facts)
        raw = {line["ingredient_id"] for line in lines if rule_for(line["name"], ingredients[line["ingredient_id"]].food_group, line["quotes"][0])}
        amounts = self._card_amounts(draft, facts, lines, ingredients)
        line_of = {fact: line for line in lines for fact in line["facts"]}
        with_meat = any(i.food_group in ("meat", "poultry", "fish") for i in ingredients.values())
        cards = []
        for card, needs in zip(draft.cards, amounts):
            sources = [facts["steps"][n - 1] for n in card.from_steps if 1 <= n <= len(facts["steps"])]
            text = f"{card.title}. {card.text}"
            times = [slots[m] for m in re.findall(r"\{(t\d+)\}", f"{text} {card.done_when or ''}") if m in slots]
            times = [t for t in times if t["value"] <= LONGEST_TIMER and not t.get("per_weight")]  # "Keeps for 3 days" is not a timer.
            # "1 hour, or up to 8 hours" is 1 hour, and "you can also chill it overnight" needs no timer.
            needed = [t for t in times if t.get("needed", True)]
            times = [t["value"] for t in needed or [t for t in times if t["value"] <= 3600]]
            technique, in_title = technique_for(techniques, card.title, card.text, with_meat)
            has_cue = any(s["done_when"] for s in sources)
            done = fill_in(card.done_when, slots) if card.done_when and has_cue else None
            used = [line_of[n]["ingredient_id"] for n in dict.fromkeys(card.ingredients) if n in line_of]
            cards.append({
                "title": fill_in(card.title, slots).rstrip("."), "instruction": fill_in(card.text, slots), "done_when": done,
                "done_from": "page" if done else None, "duration_seconds": max(times) if times else None, "extra_time": bool(times) and not needed,
                "technique_id": str(technique.id) if technique else None, "ingredients": list(dict.fromkeys(used)), "amounts": needs, "quotes": [s["quote"] for s in sources],
            })
            # What a technique says about "done" only fits a card that is about nothing else, and not an empty oven. For meat and fish the safety table is better.
            if not done and in_title and technique.done_when and used and not raw & set(used) and not PREHEAT.search(card.title):
                cards[-1] |= {"done_when": technique.done_when, "done_from": "technique"}
        # Only what comes from the page is compared with it, and not what our own lists add or replace.
        ours = "\n".join(f"Card {n}: {c['title']}. {c['instruction']}" + (f" Done when: {c['done_when']}" if c["done_from"] == "page" else "") for n, c in enumerate(cards, 1))
        unsafe = self._add_safety(cards, lines, ingredients, heated=is_heated(facts))
        # What only a step names goes to the card that names it.
        for line in lines:
            if not line["facts"]:
                words = {tokens(line["name"])[-1], line.get("word", line["name"]).split()[-1]}
                target = next((c for c in cards if words & set(tokens(f"{c['title']} {c['instruction']}"))), None)
                if target or "optional" not in (line["prep_note"] or ""):
                    (target or cards[0])["ingredients"].append(line["ingredient_id"])
                    (target or cards[0])["amounts"][line["ingredient_id"]] = [line["amount"], line["unit"]]

        listed = "\n".join(with_headings([(i.get("group", ""), f"- {i['quote']}") for i in facts["ingredients"]]))
        page = "\n".join(f"{n}. {s['quote']}" for n, s in enumerate(facts["steps"], 1))
        try:
            answer = await self._ask(forms.Differences, "compare", forms.COMPARE, f"Source recipe:\n{listed}\n\n{page}\n\nOur cards:\n{ours}")
            problems += real_differences(answer, listed, page)
        except AIBadAnswer:
            problems.append(problem("compare", "AI could not compare the cards with the page. Read them carefully"))
        return cards, problems, unsafe

    @staticmethod
    def _card_amounts(draft: forms.CardsDraft, facts: dict, lines: list[dict], ingredients: dict[str, Ingredient]) -> list[dict[str, list]]:
        """For every card: how much of each ingredient it needs. An ingredient without an amount here is only named on the card."""
        quotes, result = [s["quote"] for s in facts["steps"]], [{} for _ in draft.cards]
        for line in lines:
            ingredient = ingredients[line["ingredient_id"]]
            parts = [(p["fact"], whole((p["amount"], p["unit"]))) for p in line.get("parts", [])]
            before = None
            for _, part in parts:
                before = add(before, part, measured(ingredient))
            now = whole((line["amount"], line["unit"]))
            if "with bones)" in (line["prep_note"] or ""):
                continue  # Our weight is without them, and that is not what lies in the pan.
            for number, part in parts:
                fact = facts["ingredients"][number - 1]
                on = [i for i, card in enumerate(draft.cards) if number in card.ingredients]
                others = [f["name"] for n, f in enumerate(facts["ingredients"], 1) if n not in line["facts"]]
                shares = share_out(fit(part, before, now), fact["quote"], measured(ingredient, fact["name"]),
                                   [draft.cards[i].from_steps for i in on], quotes, others)
                for i, share in zip(on, shares):
                    if share:
                        have = result[i].get(line["ingredient_id"])
                        both = add(tuple(have) if have else None, share, measured(ingredient))
                        result[i][line["ingredient_id"]] = list(both) if both else None
        return [{key: value for key, value in card.items() if value} for card in result]

    @staticmethod
    def _add_safety(cards: list[dict], lines: list[dict], ingredients: dict[str, Ingredient], heated: bool = True) -> list[dict]:
        """The card where raw meat or fish gets done says when it is safe to eat. A lower temperature from the page is replaced.
        What no card cooks is a question for a person: it can be sushi, or a mistake."""
        problems, page_cues = [], [c["done_when"] or "" for c in cards]
        for line in lines:
            ingredient, quotes = ingredients[line["ingredient_id"]], " ".join(line["quotes"])
            name = f"{ingredient.name} {family(ingredient.name, ingredient.food_group)}"
            using = [i for i, c in enumerate(cards) if str(ingredient.id) in c["ingredients"] or mentions(f"{MEANWHILE.sub(' ', c['instruction'])} {page_cues[i]}", name)]
            hot = cooking_cards(cards, using, name)
            if ingredient.food_group == "egg" and not re.search(r"boiled|cooked|pasteuri[sz]ed", f"{ingredient.name} {quotes}", re.I):
                if not heated:
                    problems.append(problem("safety", f"Nothing is heated, so the {ingredient.name} stays raw. Check that it is safe to eat like this"))
                elif using and not hot:  # Tiramisu heats the coffee, and not the eggs.
                    problems.append(problem("safety", f"No card cooks the {ingredient.name}. Check that it is safe to eat like this"))
            rule = rule_for(ingredient.name, ingredient.food_group, quotes)
            if not rule:
                continue
            if not hot:
                if stays_raw(ingredient.name, ingredient.food_group, quotes) and "optional" not in (line.get("prep_note") or ""):
                    problems.append(problem("safety", f"No card cooks the {ingredient.name}. Check that it is safe to eat like this"))
                continue
            measured = [c for c in hot if inside(c["done_when"])]
            cooking = [c for c in hot if not REHEATED.search(c["done_when"] or "")] or hot
            told = [c for c in cooking if c["done_from"] == "page" and DONE.search(c["done_when"]) and mentions(c["done_when"], name)]
            card = (measured or told or cooking)[-1]
            for c in [cards[i] for i in using] + hot:
                if (low := inside(c["instruction"])) and low < rule[0]:
                    c["instruction"] = raise_low(c["instruction"], rule[0])
            before, card["done_when"] = card["done_when"], add_cue(card["done_when"], *rule)
            if card["done_when"] != before:
                kept = card["done_when"] != rule[1]
                card["done_from"] = f"{card['done_from']} and safety table" if kept else "safety table"
        return problems

    # 9. Find photos
    async def photos(self, item: ImportItem) -> dict:
        names = [line["name"] for line in item.results["match"]["lines"] if "optional" not in (line["prep_note"] or "")]
        return await self.photo_finder.thumbnail(final_draft(item.results)["dish"], names, self._ask)

    # 10. Find videos
    async def videos(self, item: ImportItem) -> dict:
        """The pages of this dish often show their own video. Only when none does, YouTube is searched."""
        base = item.results["base"]
        shown = {page["url"]: page.get("videos", []) for page in item.results["read"]["pages"]}
        links = [f"https://youtu.be/{video}" for page in (base["page"], *base["others"]) for video in shown.get(page["url"], [])]
        found, where = await self.video_finder.fitting(item.name, list(dict.fromkeys(links))), "from the recipe pages"
        if not found:
            found, where = await self.video_finder.fitting(item.name, await self._search_videos(item.name)), "found on YouTube"
        return {"text": f"{plural(len(found), 'video')} {where}" if found else "No fitting video", "found": found}

    async def _search_videos(self, dish: str) -> list[str]:
        try:
            if self.youtube_key:
                return await self.video_finder.search(dish, self.youtube_key)
        except InvalidInputError:  # The key is wrong, or used up for today.
            pass
        try:
            answer = await self._ask(forms.FoundVideos, "videos", forms.VIDEOS, f"Find up to 5 YouTube videos for this dish: {dish}", web_search=True)
        except (AIBadAnswer, AIUnavailable):  # A recipe is complete without a video.
            return []
        return [video.url for video in answer.videos]

    @staticmethod
    def _with_new_cards(now: RecipeInput, steps: list[dict], cards: list[dict], lines: list[dict], extras: list[dict], videos: list[dict]) -> RecipeInput:
        """The recipe as it is now, with the cards that AI wrote again. What a person changed on the list or wrote on a card stays."""
        data = now.model_dump(mode="json")
        have = {line["ingredient_id"] for line in data["ingredients"]}
        data["ingredients"] += [{k: line[k] for k in ("ingredient_id", "amount", "unit", "prep_note")} for line in extras if line["ingredient_id"] not in have]
        listed, ours = ({line["ingredient_id"]: (line["amount"], line["unit"]) for line in rows} for rows in (data["ingredients"], lines))
        current, texts = {step["id"]: step for step in data["steps"]}, {}
        for step in data["steps"]:
            texts.setdefault((step["title"], step["instruction"]), step)
        mine = {c["step_id"] for c in cards if c.get("step_id") in current}
        for number, (step, card) in enumerate(zip(steps, cards)):
            if card.get("step_id") in current:
                steps[number] = current[card["step_id"]]
                continue
            old = texts.pop((step["title"], step["instruction"]), None)
            if old and old["id"] not in mine:  # The same card keeps its photo and translation.
                step |= {k: old[k] for k in ("id", "image_url", "image_is_ai")}
            step["ingredients"] = [i for i in step["ingredients"] if i["ingredient_id"] in listed]
            for i in step["ingredients"]:  # A person may have changed the amount on the list.
                part = fit((i["amount"], i["unit"]) if i.get("amount") else None, *(whole(rows.get(i["ingredient_id"])) for rows in (ours, listed)))
                i["amount"], i["unit"] = part or (None, None)
        return RecipeInput.model_validate({**data, "steps": steps, "videos": data["videos"] or videos})

    async def save_recipe(self, item: ImportItem, by: str) -> None:
        """Makes the draft, or replaces only the steps when a person asked for a change."""
        results = item.results
        facts, cards = {**results["check"]["facts"], **results["match"].get("details", {})}, results["cards"]["cards"]
        lines = final_lines(results)
        draft, page = final_draft(results), results["base"]["page"]
        steps = [{**{k: c[k] for k in ("title", "instruction", "done_when", "duration_seconds", "technique_id")},
                  "ingredients": [{"ingredient_id": i, **dict(zip(("amount", "unit"), c.get("amounts", {}).get(i, ())))} for i in c["ingredients"]]} for c in cards]
        videos = results.get("videos", {}).get("found", [])
        async with self.sessions() as db, self.admin_sessions() as admin_db:
            service = RecipeService(db, admin_db)
            if item.recipe_id:
                def edit(now: RecipeInput) -> RecipeInput:
                    return self._with_new_cards(now, steps, cards, lines, results["cards"].get("extras", []), videos)
                await service.change(item.recipe_id, edit, by=by, why=BY_AI)
                return
            source = page_text(page).lower()
            fits = {"one_pan": True, "air_fryer": bool(re.search(r"air[ -]?fr", source)), "no_cook": not is_heated(facts)}
            # AI's estimate stays as it is, because a person is asked about exactly this number.
            minutes = facts["minutes"] if "minutes" in results["match"].get("details", {}) else with_timers(facts["minutes"], cards)
            named = {UUID(c["technique_id"]) for c in cards if c["technique_id"]}
            techniques = dict((await db.execute(select(Technique.name, Technique.difficulty).where(Technique.id.in_(named)))).all())
            hard = difficulty(len(lines), sum(not is_heading(s["quote"]) for s in facts["steps"]), hands_on(minutes, cards), techniques)
            title = british(draft["dish"] if (item.link and not item.pasted_text) and same_name(draft["dish"], page["title"]) else item.name, name=True)
            data = RecipeInput.model_validate({
                "title": title[:1].upper() + title[1:120], "description": british(draft["description"]), "meal_type": draft["meal_type"],
                "cuisine": draft.get("cuisine"), "dish_type": draft.get("dish_type"), "difficulty_level": hard,
                "duration_minutes": minutes, "servings": facts["servings"], "skills": main_first(draft["skills"]),
                "methods": [m for m in draft["methods"] if fits[m]], "occasions": draft["occasions"], "source_url": page["url"],
                "ingredients": [{**{k: line[k] for k in ("ingredient_id", "amount", "unit", "prep_note")}} for line in lines],
                "steps": steps, "videos": videos, **(results["photos"]["chosen"] or {}),
            })
            # The dish keeps its own id, so a crash right here cannot leave a second copy behind.
            if await db.get(Recipe, item.id) is None:
                await service.create(data, origin="import", by=by, recipe_id=item.id)
            item.recipe_id = item.id
