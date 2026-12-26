"""Turns a dish name, a link or pasted text into a draft recipe. AI finds and words things, code decides, people approve."""
import asyncio
import math
import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from domain.exceptions import InvalidInputError
from domain.recipes.amounts import CONTAINERS, piece_weight, plain, read_amount
from domain.recipes.matching import RAW, Names, dish_words, is_cooked, same_name, tokens, without_amount
from domain.recipes.models import RecipeInput
from domain.recipes.rules import ON_THE_SIDE, PROTEIN_NAMES, Food, calculate
from domain.recipes.safety import add_cue, inside, mentions, rule_for
from domain.recipes.units import ML
from infrastructure.ai.base import AIBadAnswer, AILimitReached
from infrastructure.ai.service import TextAI
from infrastructure.database.models import ImportItem, Ingredient, Recipe, Technique
from services.ingredients.foods import search_foods, usual_density
from services.ingredients.ingredient_service import IngredientService
from services.pipeline import forms
from services.pipeline.checks import (
    OPTIONAL, OTHER_WAY, SERVING, card_problems, clean_facts, fact_problems, fill_in, problem, real_differences, sentences, slots_of, tidy_quotes,
)
from services.pipeline.pages import PageError, PageReader, page_text, site_of
from services.pipeline.photos import PhotoFinder
from services.recipes.recalculate import FOOD_FIELDS
from services.recipes.recipe_service import RecipeService, as_input
from services.settings.settings_service import PanelSettings

SITES_NEEDED = 3
STEPS = {
    "find": ("Find pages", "AI"), "read": ("Read pages", "Code"), "base": ("Choose base recipe", "Code"),
    "facts": ("Copy facts", "AI"), "check": ("Check facts", "Code"), "match": ("Match and calculate", "Code"),
    "write": ("Write cards", "AI"), "cards": ("Check and correct cards", "Code and AI"), "photos": ("Find photos", "Code and AI"),
}
BONES = re.compile(r"\bbone[- ]?in\b|\bon the bone\b|\bwhole (?:chicken|turkey|duck)\b|\bdrumsticks?\b|\bwings?\b|\bribs?\b", re.I)
CANNED = re.compile(rf"\b(?:{CONTAINERS}|canned|tinned|drained|juice|liquid)\b", re.I)
CHANGES_WHEN_COOKED = ("grain", "pulse", "meat", "poultry", "fish", "seafood")
HEAT = re.compile(r"\b(heat|boil|bake|fry|fried|oven|simmer|toast|grill|roast|microwave|cook|stove|sauté|saute|melt)", re.I)
PREHEAT = re.compile(r"\bpre-?heat\w*\b", re.I)
REHEATED = re.compile(r"\b(?:heated|hot|warm|warmed)\b[^.]*\bthrough\b", re.I)  # Then it was cooked on an earlier card.
DONE = re.compile(r"\b(cooked|done|pink|opaque|see-through|through|no longer red)\b", re.I)
CORRECTIONS = 2
ENOUGH_PROTEIN = 5  # grams in a portion. A smaller mistake is not worth a person's time.


class Stop(Exception):
    """This dish ends here. The message tells the user why."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def as_text(cards: list[dict]) -> str:
    return "\n".join(f"- {c['title']}: {c['text']}" + (f" Done when: {c['done_when']}" if c["done_when"] else "") for c in cards)


def final_draft(results: dict) -> dict:
    """What AI wrote, with its corrections."""
    return results["cards"].get("draft") or results["write"]["draft"]


def family(name: str, group: str | None) -> str:
    """A wider name, so chicken thighs and chicken breast, or spaghetti and pasta, count as the same main ingredient."""
    for word, kind in PROTEIN_NAMES.get(group or "", []) if group in ("poultry", "meat") else []:
        if word in name:
            return kind
    last = tokens(name)[-1] if tokens(name) else name
    return {"spaghetti": "pasta", "sheet": "pasta"}.get(last, last)


class Pipeline:
    # Two dishes must not add the same new ingredient at the same moment.
    one_at_a_time = asyncio.Lock()

    def __init__(self, sessions: async_sessionmaker[AsyncSession], admin_sessions: async_sessionmaker[AsyncSession],
                 settings: PanelSettings, ai: TextAI, local_ai: TextAI | None, pages: PageReader, photos: PhotoFinder):
        self.sessions, self.admin_sessions, self.settings = sessions, admin_sessions, settings
        self.ai, self.local_ai, self.pages, self.photo_finder = ai, local_ai, pages, photos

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
        found = await self._known(item, given["url"] if given else item.link)
        links = await self._search(item.name, [site_of(item.link)] if item.link else [])
        return {"text": f"{plural(len(links), 'link')} found" + (", next to the given page" if given else ""), "links": links, "given": given,
                "problems": found}

    async def _known(self, item: ImportItem, url: str | None) -> list[dict]:
        async with self.sessions() as db:
            library = (await db.execute(select(Recipe.id, Recipe.title, Recipe.source_url))).all()
        problems = []
        for recipe_id, title, source in library:
            if recipe_id == item.recipe_id or item.results.get("anyway"):
                continue
            if dish_words(title) == dish_words(item.name) or (url and source == url):
                raise Stop("skipped", f"Already in the library: {title}")
            a, b = dish_words(title), dish_words(item.name)
            if len(a & b) / len(a | b) >= 0.6:
                problems.append(problem("similar", f"Looks like '{title}', which is already in the library"))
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
            pasted = {"url": item.link, "site": site_of(item.link or ""), "title": item.name, "text": f"{item.name}\n{item.pasted_text}",
                      "servings": None, "minutes": None, "ratings": 0, "ingredients": [], "steps": []}
        async with self.sessions() as db:
            known = (await db.execute(select(Ingredient))).scalars().all()
            sources = (await db.execute(select(Recipe.source_url).where(Recipe.source_url.is_not(None)))).scalars().all()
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

        used = [site_of(s) for s in sources]
        named = [p for p in pages if same_name(item.name, p["title"])]
        given = pasted or (item.results["find"]["given"] and pages[0])
        candidates = [given] if given else [p for p in named if used.count(p["site"]) < self.settings.recipes_per_site]
        best, best_points, best_group = None, -1.0, []
        for page in candidates:
            group = [p for p in named if p is not page and same(page, p)]
            readable = sum(read_amount(line) is not None for line in page["ingredients"]) / max(len(page["ingredients"]), 1)
            points = (len(group) + 2 * bool(page["servings"]) + 2 * bool(page["minutes"]) + 3 * readable + math.log10(page["ratings"] + 1))
            if points > best_points:
                best, best_points, best_group = page, points, group
        sites = {p["site"] for p in best_group} | ({best["site"]} if best and best["site"] else set())
        if len(sites) < SITES_NEEDED:
            raise Stop("failed", f"Not confirmed as a real dish. Only {len(sites)} of {SITES_NEEDED} needed sites have a complete recipe like this.")

        problems = []
        times = [p["minutes"] for p in best_group if p["minutes"]]
        if best["minutes"] and len(times) > 1:
            # The others differ a lot between themselves, so only a time far outside of all of them is odd.
            if not min(times) / 2 - 10 < best["minutes"] < max(times) * 2 + 10:
                problems.append(problem("time", f"The base recipe takes {best['minutes']} minutes, the others {min(times)} to {max(times)}"))
        if used.count(best["site"]) >= self.settings.recipes_per_site:
            problems.append(problem("dish", f"There are already {used.count(best['site'])} recipes from {best['site']}"))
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
        problems += [problem("numbers", f"The page does not say how much this is: '{i['quote'][:80]}'") for i in clean["ingredients"] if i["unclear"]]
        return {"text": plural(len(problems), "problem") if problems else "Every quote and number is on the page", "facts": clean, "problems": problems}

    # 6. Match ingredients and calculate
    async def match(self, item: ImportItem) -> dict:
        facts, page = item.results["check"]["facts"], item.results["base"]["page"]
        async with self.one_at_a_time, self.sessions() as db:
            known, problems, aliases = await self._ingredients(db, facts)
            lines = self._lines(facts, known)
            problems += self._weight_problems(lines, {str(i.id): i for i in known}, facts["servings"])
            every = (await db.execute(select(Ingredient))).scalars().all()
            listed = {word for i in facts["ingredients"] for word in tokens(i["quote"])} | {w for i in known for w in tokens(i.name)}
            names = Names.build((i, i.name, i.aliases) for i in every)
            also_listed = {i.id for fact in facts["ingredients"] for i in names.in_text(fact["quote"])} | {i.id for i in known}
            missing = []
            for sentence in (s for step in facts["steps"] for s in sentences(step["quote"])):
                named, optional, serving = names.in_text(sentence), OPTIONAL.search(sentence), SERVING.search(sentence)
                if serving:  # "Serve with lemon wedges": nobody needs to know how many.
                    for line in lines:
                        if line["amount"] is None and not ON_THE_SIDE.search(line["prep_note"] or "") and any(str(i.id) == line["ingredient_id"] for i in named):
                            line["prep_note"] = ", ".join(filter(None, [line["prep_note"], "to serve"]))
                if OTHER_WAY.search(sentence) or (serving and not optional):  # Only an idea of the author.
                    continue
                for extra, words in named.items():
                    if extra.id in also_listed or {tokens(extra.name)[0], tokens(extra.name)[-1], words[-1]} & listed or extra.name == "water":
                        continue
                    if extra.name in ("salt", "black pepper") or optional:  # Needs no amount.
                        lines.append({**self._line(extra, None, None, "optional" if optional else None, "Only named in the steps", []), "word": " ".join(words)})
                        also_listed.add(extra.id)
                        listed |= {words[-1]}
                    elif extra.name not in missing:
                        missing.append(extra.name)
            if missing:
                problems.append(problem("unlisted", f"The steps name something that is not on the ingredient list: {', '.join(missing)}"))
            foods = [Food(name=i.name, amount=line["amount"], unit=line["unit"], prep_note=line["prep_note"], **{k: getattr(i, k) for k in FOOD_FIELDS})
                     for line in lines for i in every if str(i.id) == line["ingredient_id"]]
        result = calculate(foods, facts["servings"], facts["minutes"], [], [])
        text = f"{result.protein_g} g protein, {result.kcal} kcal" if result.kcal is not None else "; ".join(result.problems)[:200]
        return {"text": text, "lines": lines, "problems": problems, "source": page["url"], "aliases": aliases}

    async def _ingredients(self, db: AsyncSession, facts: dict) -> tuple[list[Ingredient], list[dict], list[dict]]:
        """One ingredient from our list for every fact, in the same order. Missing ones are added, but not confirmed.
        Also what a person has to look at, and other names to remember once the recipe is published."""
        problems, aliases = [], []
        every = (await db.execute(select(Ingredient).order_by(Ingredient.name))).scalars().all()
        names = Names.build((i, i.name, i.aliases) for i in every)
        found, wanted = {}, []
        for fact in facts["ingredients"]:
            name, known = fact["name"], names.find(fact["name"]) or names.find(without_amount(fact["quote"]))
            # Cooked rice weighs almost three times as much as raw rice, so it is another entry.
            if known and is_cooked(fact["quote"]) and known.food_group in CHANGES_WHEN_COOKED and RAW.search(known.matched_to or ""):
                name = f"cooked {known.name}"
                known = names.by_words.get(tokens(name))
            wanted.append(name)
            found[name] = known
        if missing := [name for name, ingredient in found.items() if ingredient is None]:
            ours = {n: i for n, i in enumerate(every, 1)}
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
                    alias = {"alias": name.lower(), "ingredient_id": str(same.id)}
                    if self._same_food(name, guess, same):
                        aliases.append(alias)
                    else:
                        problems.append(problem("match", f"The page says '{name}'. We used {same.name}", **alias))
                    continue
                food = foods.get(guess.food_entry) if guess else None
                values = {"kcal": food.kcal, "protein_g": food.protein, "carbs_g": food.carbs, "fat_g": food.fat, "grams_per_ml": food.grams_per_ml,
                          "fdc_id": food.fdc_id, "matched_to": f"Closest: {food.name}"} if food else {}
                if values and not values["grams_per_ml"]:
                    values["grams_per_ml"] = usual_density(name.lower(), guess.food_group)
                about = {"food_group": guess.food_group, "contains_meat": guess.contains_meat, "allergens": sorted(set(guess.allergens))} if guess else {}
                try:
                    new_id = await IngredientService(db).save(None, {"name": name, "aliases": [], "confirmed": False, **values, **about})
                    found[name] = await db.get(Ingredient, new_id)
                except InvalidInputError:  # Two names that only differ in capital letters.
                    found[name] = (await db.execute(select(Ingredient).where(Ingredient.name == name.strip().lower()))).scalar_one()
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
    def _line(ingredient: Ingredient, amount: float | None, unit: str | None, prep: str | None, quote: str, facts: list[int]) -> dict:
        aside = ON_THE_SIDE.search(quote)
        if re.search(r"\boptional\b", quote, re.I) and "optional" not in (prep or "").lower():
            prep = f"{prep}, optional" if prep else "optional"
        elif amount is None and aside and not ON_THE_SIDE.search(prep or ""):
            prep = f"{prep}, {aside[1].lower()}" if prep else aside[1].lower()
        solid = not (ingredient.food_group in ("liquid", "condiment") or re.search(r"oil|milk|buttermilk|\bcream$", ingredient.name))
        if unit == "ml" and solid and ingredient.grams_per_ml:  # A cup of rice is easier to weigh.
            amount, unit = round(amount * float(ingredient.grams_per_ml) / 5) * 5 or 5, "g"
        return {"ingredient_id": str(ingredient.id), "name": ingredient.name, "amount": amount, "unit": unit, "prep_note": prep, "quotes": [quote],
                "facts": facts}

    @staticmethod
    def _weight_problems(lines: list[dict], known: dict[str, Ingredient], servings: int | None) -> list[dict]:
        """Weights that count something nobody eats. Only a person can say how much that is, so it is only asked when it matters."""
        problems = []
        for line in lines:
            ingredient = known.get(line["ingredient_id"])
            if not ingredient or line["unit"] != "g" or "with liquid" in (line["prep_note"] or ""):
                continue
            bones = ingredient.food_group in ("meat", "poultry") and next((q for q in line["quotes"] if BONES.search(q)), None)
            liquid = "drained solids" in (ingredient.matched_to or "") and next((q for q in line["quotes"] if CANNED.search(q)), None)
            too_much = line["amount"] * (0.25 if bones else 0.4) * float(ingredient.protein_g or 0) / 100 / (servings or 1)
            if ingredient.protein_g is not None and too_much < ENOUGH_PROTEIN:
                continue
            if bones:
                problems.append(problem("weight", f"The page weighs '{bones}' with the bone, so {ingredient.name} has too much protein and energy. "
                                                  "Often about a quarter is bone. Press Edit and enter the weight without it"))
            elif liquid and "drained weight" not in liquid.lower():
                problems.append(problem("weight", f"'{liquid}' may be the weight with the liquid. Our values for {ingredient.name} are without it. Check the amount"))
        return problems

    @staticmethod
    def _weighed(fact: dict, ingredient: Ingredient) -> tuple[float | None, str | None, str | None]:
        """Two chops can weigh 300 g or 700 g. When the page says it, its weight counts, not the usual weight of a piece."""
        found = piece_weight(fact["quote"])
        if not found:
            amount, prep = fact["amount"], fact["prep"]
            if fact["unit"] == "g" and "drained solids" in (ingredient.matched_to or "") and re.search(r"\bdrained\b(?! weight)", fact["quote"], re.I):
                # A 400 g can of beans holds about 240 g of beans, and our values are for the beans alone.
                share = 0.6 if ingredient.food_group == "pulse" else 0.7
                return round(amount * share / 10) * 10 or amount, "g", f"{prep or 'drained'} ({amount:g} g with liquid)"
            return amount, fact["unit"], prep
        count, grams, each = found
        usual = float(ingredient.grams_per_piece or 0)
        if each is None and usual:  # "4 fillets (170 g)": the weight that is closer to a usual fillet is the right one.
            each = abs(math.log(grams / usual)) < abs(math.log(grams / count / usual))
        total = grams * count if each else grams
        if usual and 0.9 < total / (count * usual) < 1.1:
            return count, "piece", fact["prep"]
        pieces = f"{count:g} pieces" if count > 1 else None
        return total, "g", ", ".join(filter(None, [fact["prep"], pieces])) or None

    def _lines(self, facts: dict, known: list[Ingredient]) -> list[dict]:
        lines: dict[str, dict] = {}
        for index, (fact, ingredient) in enumerate(zip(facts["ingredients"], known), 1):
            new = self._line(ingredient, *self._weighed(fact, ingredient), fact["quote"], [index])
            old = lines.setdefault(new["ingredient_id"], new)
            if old is new:
                continue
            # The same food twice, such as oil for the pan and for the sauce, becomes one line.
            old["quotes"].append(fact["quote"])
            old["facts"].append(index)
            if old["amount"] is None:
                old["amount"], old["unit"] = new["amount"], new["unit"]
            elif new["amount"] is not None and old["unit"] == new["unit"]:
                old["amount"] = round(old["amount"] + new["amount"], 2)
            elif new["amount"] is not None and {old["unit"], new["unit"]} <= ML.keys():
                old["amount"], old["unit"] = round(old["amount"] * ML[old["unit"]] + new["amount"] * ML[new["unit"]], 1), "ml"
            elif new["amount"] is not None:
                foods = [Food(ingredient.name, a, u, grams_per_piece=ingredient.grams_per_piece, grams_per_ml=ingredient.grams_per_ml)
                         for a, u in ((old["amount"], old["unit"]), (new["amount"], new["unit"]))]
                grams = [food.grams for food in foods]
                old["amount"], old["unit"] = (round(sum(grams)), "g") if None not in grams else (None, None)
        return list(lines.values())

    # 7. Write cards
    @staticmethod
    def _write_prompt(item: ImportItem) -> str:
        facts = item.results["check"]["facts"]
        extras = [line.get("word", line["name"]) for line in item.results["match"]["lines"] if not line["facts"] and "optional" in (line["prep_note"] or "")]

        def fact_line(number: int, step: dict) -> str:
            marks = [f"{{{slot['id']}}} = {slot['label']}" for kind in ("times", "temperatures", "others") for slot in step[kind]]
            return (f"{number}. {step['quote']}" + (f"\n   Placeholders: {', '.join(marks)}" if marks else "")
                    + (f"\n   Done when: {step['done_when']}" if step["done_when"] else ""))

        prompt = "\n".join([
            f"Dish: {item.name}", "", "Ingredients:",
            *(f"{n}. {i['name']}" + (" (optional)" if re.search(r"\boptional\b", i["quote"], re.I) else "") for n, i in enumerate(facts["ingredients"], 1)),
            *([f"Optional extras without a number: {', '.join(extras)}"] if extras else []),
            "", "Steps of the source:", *(fact_line(n, step) for n, step in enumerate(facts["steps"], 1))])
        if item.wish and (last := item.results.get("last_draft")):
            prompt += f"\n\nYour last cards:\n{as_text(last['cards'])}"
            prompt += f"\n\nA person read them and asks for this change. The rules and facts above still apply:\n{item.wish}"
        return prompt

    async def write(self, item: ImportItem) -> dict:
        draft = await self._ask(forms.CardsDraft, "cards", forms.WRITE, self._write_prompt(item))
        return {"text": f"{plural(len(draft.cards), 'card')}, with placeholders instead of numbers", "draft": draft.model_dump()}

    # 8. Check cards, and let AI correct them
    async def cards(self, item: ImportItem) -> dict:
        facts, lines = item.results["check"]["facts"], item.results["match"]["lines"]
        draft = forms.CardsDraft.model_validate(item.results["write"]["draft"])
        async with self.sessions() as db:
            techniques = (await db.execute(select(Technique).order_by(Technique.name))).scalars().all()
            ids = [UUID(line["ingredient_id"]) for line in lines]
            ingredients = {str(i.id): i for i in (await db.execute(select(Ingredient).where(Ingredient.id.in_(ids)))).scalars()}
        best, corrected = None, 0
        for attempt in range(CORRECTIONS + 1):
            made, problems = await self._check_cards(draft, facts, lines, techniques, ingredients)
            if best and len(problems) >= len(best[2]):
                break  # It did not help, and the same question gets the same answer.
            best, corrected = (draft, made, problems), attempt
            if not problems or attempt == CORRECTIONS:
                break
            try:
                draft = await self._ask(forms.CardsDraft, "cards", forms.WRITE, "\n".join([
                    self._write_prompt(item), "", "These cards are almost right:", as_text(draft.model_dump()["cards"]), "",
                    "A careful reader found these mistakes. Correct them and leave everything else as it is:", *(f"- {p['text']}" for p in problems)]))
            except AIBadAnswer:
                break
        draft, made, problems = best
        on_cards = {i for card in made for i in card["ingredients"]}
        text = plural(len(problems), "problem") if problems else "All ingredients, times and temperatures are used"
        return {"text": text + (f", after {plural(corrected, 'correction')}" if corrected else ""), "cards": made, "problems": problems, "draft": draft.model_dump(),
                # An optional extra that no card names is not worth a place on the list.
                "unused": [line["ingredient_id"] for line in lines if not line["facts"] and line["ingredient_id"] not in on_cards]}

    async def _check_cards(self, draft: forms.CardsDraft, facts: dict, lines: list[dict], techniques: list[Technique],
                           ingredients: dict[str, Ingredient]) -> tuple[list[dict], list[dict]]:
        """The finished cards, and what is wrong with them."""
        problems, slots = card_problems(draft, facts), slots_of(facts)
        raw = {line["ingredient_id"] for line in lines if rule_for(line["name"], ingredients[line["ingredient_id"]].food_group)}
        line_of = {fact: line for line in lines for fact in line["facts"]}
        cards = []
        for card in draft.cards:
            sources = [facts["steps"][n - 1] for n in card.from_steps if 1 <= n <= len(facts["steps"])]
            text = f"{card.title} {card.text}"
            times = [slots[m]["value"] for m in re.findall(r"\{(t\d+)\}", f"{text} {card.done_when or ''}") if m in slots]
            words = plain(" ".join([card.text, *(s["quote"] for s in sources)]))
            technique = next((t for t in techniques if any(re.search(rf"\b{re.escape(w)}", words) for w in t.words)), None)
            has_cue = any(s["done_when"] for s in sources)
            done = fill_in(card.done_when, slots) if card.done_when and has_cue else None
            used = [line_of[n]["ingredient_id"] for n in dict.fromkeys(card.ingredients) if n in line_of]
            cards.append({
                "title": fill_in(card.title, slots).rstrip("."), "instruction": fill_in(card.text, slots), "done_when": done,
                "done_from": "page" if done else None, "duration_seconds": max(times) if times else None,
                "technique_id": str(technique.id) if technique else None, "ingredients": list(dict.fromkeys(used)), "quotes": [s["quote"] for s in sources],
            })
            # What a technique says about "done" is about food in the pan, not about an empty oven. For meat and fish the safety table is better.
            if (not done and technique and technique.done_when and used and not raw & set(used) and not PREHEAT.search(text)
                    and any(w in plain(card.text) for w in technique.words)):
                cards[-1] |= {"done_when": technique.done_when, "done_from": "technique"}
        # Only these are compared with the page. The others come from our own lists.
        from_page = [c["done_when"] if c["done_from"] == "page" else None for c in cards]
        self._add_safety(cards, lines, ingredients)
        # What only a step names goes to the card that names it.
        for line in lines:
            if not line["facts"]:
                words = {tokens(line["name"])[-1], line.get("word", line["name"]).split()[-1]}
                target = next((c for c in cards if words & set(tokens(f"{c['title']} {c['instruction']}"))), None)
                if target or "optional" not in (line["prep_note"] or ""):
                    (target or cards[0])["ingredients"].append(line["ingredient_id"])

        listed = "\n".join(f"- {i['quote']}" for i in facts["ingredients"])
        page = "\n".join(f"{n}. {s['quote']}" for n, s in enumerate(facts["steps"], 1))
        ours = "\n".join(f"Card {n}: {c['title']}. {c['instruction']}" + (f" Done when: {cue}" if cue else "")
                         for n, (c, cue) in enumerate(zip(cards, from_page), 1))
        try:
            answer = await self._ask(forms.Differences, "compare", forms.COMPARE, f"Source recipe:\n{listed}\n\n{page}\n\nOur cards:\n{ours}")
            problems += real_differences(answer, listed, page)
        except AIBadAnswer:
            problems.append(problem("compare", "AI could not compare the cards with the page. Read them carefully"))
        return cards, problems

    @staticmethod
    def _add_safety(cards: list[dict], lines: list[dict], ingredients: dict[str, Ingredient]) -> None:
        """The card where raw meat or fish gets done says when it is safe to eat. A lower temperature from the page is replaced."""
        for line in lines:
            ingredient = ingredients[line["ingredient_id"]]
            rule = rule_for(ingredient.name, ingredient.food_group, " ".join(line["quotes"]))
            if not rule:
                continue
            name = f"{ingredient.name} {family(ingredient.name, ingredient.food_group)}"
            using = [c for c in cards if str(ingredient.id) in c["ingredients"] or mentions(c["instruction"], name)]
            if not using:
                continue
            measured = [c for c in using if inside(c["done_when"])]
            cooking = [c for c in using if c["duration_seconds"] or HEAT.search(c["instruction"])]
            cooking = [c for c in cooking if not REHEATED.search(c["done_when"] or "")] or cooking
            told = [c for c in cooking if c["done_from"] == "page" and DONE.search(c["done_when"]) and mentions(c["done_when"], name)]
            card = (measured or told or cooking or using)[-1]
            for c in using:
                if (low := inside(c["instruction"])) and low < rule[0]:
                    c["instruction"] = re.sub(rf"\b{low} °C", f"{rule[0]} °C", c["instruction"])
            before, card["done_when"] = card["done_when"], add_cue(card["done_when"], *rule)
            if card["done_when"] != before:
                kept = card["done_when"] != rule[1]
                card["done_from"] = f"{card['done_from']} and safety table" if kept else "safety table"

    # 9. Find photos
    async def photos(self, item: ImportItem) -> dict:
        names = [line["name"] for line in item.results["match"]["lines"] if "optional" not in (line["prep_note"] or "")]
        return await self.photo_finder.thumbnail(final_draft(item.results)["dish"], names, self._ask)

    async def save_recipe(self, item: ImportItem, by: str) -> None:
        """Makes the draft, or replaces only the steps when a person asked for a change."""
        results = item.results
        facts, cards = results["check"]["facts"], results["cards"]["cards"]
        lines = [line for line in results["match"]["lines"] if line["ingredient_id"] not in results["cards"].get("unused", [])]
        draft, page = final_draft(results), results["base"]["page"]
        steps = [{**{k: c[k] for k in ("title", "instruction", "done_when", "duration_seconds", "technique_id")},
                  "ingredients": [{"ingredient_id": i} for i in c["ingredients"]]} for c in cards]
        async with self.sessions() as db, self.admin_sessions() as admin_db:
            service = RecipeService(db, admin_db)
            if item.recipe_id:
                data = as_input(await service.repository.get(item.recipe_id)).model_dump(mode="json")
                listed = {line["ingredient_id"] for line in data["ingredients"]}
                for step in steps:
                    step["ingredients"] = [i for i in step["ingredients"] if i["ingredient_id"] in listed]
                await service.save(item.recipe_id, RecipeInput.model_validate({**data, "steps": steps}), by=by, why="Changed by AI")
                return
            source = page_text(page).lower()
            heated = HEAT.search(" ".join(s["quote"] for s in facts["steps"])) or any(s["temperatures"] for s in facts["steps"])
            fits = {"one_pan": True, "air_fryer": bool(re.search(r"air[ -]?fr", source)), "no_cook": not heated}
            hard = (len(lines) > 12) + (len(facts["steps"]) > 7) + ((facts["minutes"] or 0) > 60) + ((facts["minutes"] or 0) > 150)
            title = draft["dish"] if (item.link and not item.pasted_text) and same_name(draft["dish"], page["title"]) else item.name
            data = RecipeInput.model_validate({
                "title": title[:1].upper() + title[1:120], "description": draft["description"], "meal_type": draft["meal_type"],
                "difficulty_level": ("Beginner", "Beginner", "Intermediate", "Master Chef", "Master Chef")[hard],
                "duration_minutes": facts["minutes"], "servings": facts["servings"], "skills": draft["skills"][:3],
                "methods": [m for m in draft["methods"] if fits[m]], "occasions": draft["occasions"], "source_url": page["url"],
                "ingredients": [{**{k: line[k] for k in ("ingredient_id", "amount", "unit", "prep_note")}} for line in lines],
                "steps": steps, **(results["photos"]["chosen"] or {}),
            })
            # The dish keeps its own id, so a crash right here cannot leave a second copy behind.
            if await db.get(Recipe, item.id) is None:
                await service.create(data, origin="import", by=by, recipe_id=item.id)
            item.recipe_id = item.id
