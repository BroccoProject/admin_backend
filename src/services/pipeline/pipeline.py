"""Turns a dish name, a link or pasted text into a draft recipe. AI finds and words things, code decides, people approve."""
import asyncio
import math
import re
from statistics import median
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from domain.exceptions import InvalidInputError
from domain.recipes.amounts import plain, read_amount
from domain.recipes.matching import Names, dish_words, same_name, singular, tokens, without_amount
from domain.recipes.models import RecipeInput
from domain.recipes.rules import ON_THE_SIDE, PROTEIN_NAMES, Food, calculate
from domain.recipes.safety import add_cue, rule_for
from domain.recipes.units import ML
from infrastructure.ai.base import AIBadAnswer, AILimitReached
from infrastructure.ai.service import TextAI
from infrastructure.database.models import ImportItem, Ingredient, Recipe, Technique
from services.ingredients.foods import search_foods, usual_density
from services.ingredients.ingredient_service import IngredientService
from services.pipeline import forms
from services.pipeline.checks import card_problems, clean_facts, fact_problems, fill_in, problem, slots_of, tidy_quotes
from services.pipeline.pages import PageError, PageReader, page_text, site_of
from services.pipeline.photos import PhotoFinder
from services.recipes.recalculate import FOOD_FIELDS
from services.recipes.recipe_service import RecipeService, as_input
from services.settings.settings_service import PanelSettings

SITES_NEEDED = 3
STEPS = {
    "find": ("Find pages", "AI"), "read": ("Read pages", "Code"), "base": ("Choose base recipe", "Code"),
    "facts": ("Copy facts", "AI"), "check": ("Check facts", "Code"), "match": ("Match and calculate", "Code"),
    "write": ("Write cards", "AI"), "cards": ("Check cards", "Code and AI"), "photos": ("Find photos", "Code"),
}
HEAT = re.compile(r"\b(heat|boil|bake|fry|fried|oven|simmer|toast|grill|roast|microwave|cook|stove|sauté|saute|melt)", re.I)


IDEA = re.compile(r"\b(optional|if desired|if you (?:like|want|prefer)|you can also|feel free|instead|substitute|or use|garnish|top with|serve with|leftovers?)\b", re.I)


class Stop(Exception):
    """This dish ends here. The message tells the user why."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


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

    async def _ask(self, form, task: str, system: str, prompt: str, web_search: bool = False):
        question = {"task": task, "version": forms.VERSION, "system": system, "prompt": prompt, "web_search": web_search}
        try:
            return await self.ai.ask(form, **question)
        except AILimitReached:
            if self.local_ai is None or web_search:
                raise
            return await self.local_ai.ask(form, **question)

    # 1. Find pages
    async def find(self, item: ImportItem) -> dict:
        given = None
        if item.link:
            try:
                given = await self.pages.read(item.link)
            except PageError as error:
                raise Stop("failed", f"{error}. Open the page yourself and use 'Paste recipe text'.") from None
            item.name = re.sub(r"\(.*?\)|\brecipe\b", "", re.split(r"\s+[|–—]\s+", given["title"])[0], flags=re.I).strip() or given["title"]
        found = await self._known(item, given["url"] if given else None)
        links = await self._search(item.name, [given["site"]] if given else [])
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
            await read_all(await self._search(item.name, sorted({p["site"] for p in pages} | {site_of(r["url"]) for r in refused})))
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
            middle = median(times)
            if abs(best["minutes"] - middle) >= 15 and not 0.5 < best["minutes"] / middle < 2:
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
            known, problems = await self._ingredients(db, facts)
            lines = self._lines(facts, known)
            # What is only an idea of the author does not have to be on the list.
            sentences = [s for step in facts["steps"] for s in re.split(r"(?<=[.!?])\s+", step["quote"]) if not IDEA.search(s)]
            every = (await db.execute(select(Ingredient))).scalars().all()
            listed = {word for i in facts["ingredients"] for word in tokens(i["quote"])} | {w for i in known for w in tokens(i.name)}
            names = Names.build((i, i.name, i.aliases) for i in every)
            also_listed = {i.id for fact in facts["ingredients"] for i in names.in_text(fact["quote"])} | {i.id for i in known}
            missing = []
            for extra in names.in_text(" . ".join(sentences)):
                if extra.id in also_listed or {tokens(extra.name)[0], tokens(extra.name)[-1]} & listed or extra.name == "water":
                    continue
                if extra.name in ("salt", "black pepper"):  # Often only named in a step. It needs no amount.
                    lines.append(self._line(extra, None, None, None, "Only named in the steps", []))
                else:
                    missing.append(extra.name)
            if missing:
                problems.append(problem("unlisted", f"The steps name something that is not on the ingredient list: {', '.join(missing)}"))
            foods = [Food(name=i.name, amount=line["amount"], unit=line["unit"], prep_note=line["prep_note"], **{k: getattr(i, k) for k in FOOD_FIELDS})
                     for line in lines for i in every if str(i.id) == line["ingredient_id"]]
        result = calculate(foods, facts["servings"], facts["minutes"], [], [])
        text = f"{result.protein_g} g protein, {result.kcal} kcal" if result.kcal is not None else "; ".join(result.problems)[:200]
        return {"text": text, "lines": lines, "problems": problems, "source": page["url"]}

    async def _ingredients(self, db: AsyncSession, facts: dict) -> tuple[list[Ingredient], list[dict]]:
        """One ingredient from our list for every fact, in the same order. Missing ones are added, but not confirmed."""
        problems = []
        every = (await db.execute(select(Ingredient).order_by(Ingredient.name))).scalars().all()
        names = Names.build((i, i.name, i.aliases) for i in every)
        found = {fact["name"]: names.find(fact["name"]) or names.find(without_amount(fact["quote"])) for fact in facts["ingredients"]}
        if missing := [name for name, ingredient in found.items() if ingredient is None]:
            ours = {n: i for n, i in enumerate(every, 1)}
            foods = {n: food for n, food in enumerate((f for name in missing for f in search_foods(name, 8)), 1)}
            quotes = {fact["name"]: fact["quote"] for fact in facts["ingredients"]}
            answer = await self._ask(forms.SuggestedFoods, "match", forms.MATCH, "\n".join([
                "Ingredients to match, with the line from the recipe:", *(f"- {name} ({quotes[name]})" for name in missing),
                "", "Our list:", ", ".join(f"{n} {i.name}" for n, i in ours.items()),
                "", "Food entries:", *(f"{n} {food.name}" for n, food in foods.items())]))
            suggested = {s.name.lower(): s for s in answer.foods}
            for name in missing:
                guess = suggested.get(name.lower())
                if guess and guess.same_as in ours:
                    found[name] = ours[guess.same_as]
                    problems.append(problem("match", f"The page says '{name}'. We used {found[name].name}", alias=name.lower(),
                                            ingredient_id=str(found[name].id)))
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
        return [found[fact["name"]] for fact in facts["ingredients"]], problems

    @staticmethod
    def _line(ingredient: Ingredient, amount: float | None, unit: str | None, prep: str | None, quote: str, facts: list[int]) -> dict:
        aside = ON_THE_SIDE.search(quote)
        if amount is None and aside and not ON_THE_SIDE.search(prep or ""):
            prep = f"{prep}, {aside[1].lower()}" if prep else aside[1].lower()
        solid = not (ingredient.food_group in ("liquid", "condiment") or re.search(r"oil|milk|buttermilk|\bcream$", ingredient.name))
        if unit == "ml" and solid and ingredient.grams_per_ml:  # A cup of rice is easier to weigh.
            amount, unit = round(amount * float(ingredient.grams_per_ml) / 5) * 5 or 5, "g"
        return {"ingredient_id": str(ingredient.id), "name": ingredient.name, "amount": amount, "unit": unit, "prep_note": prep, "quotes": [quote],
                "facts": facts}

    def _lines(self, facts: dict, known: list[Ingredient]) -> list[dict]:
        lines: dict[str, dict] = {}
        for index, (fact, ingredient) in enumerate(zip(facts["ingredients"], known), 1):
            new = self._line(ingredient, fact["amount"], fact["unit"], fact["prep"], fact["quote"], [index])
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
    async def write(self, item: ImportItem) -> dict:
        facts = item.results["check"]["facts"]

        def fact_line(number: int, step: dict) -> str:
            marks = [f"{{{slot['id']}}} = {slot['label']}" for kind in ("times", "temperatures", "others") for slot in step[kind]]
            return (f"{number}. {step['quote']}" + (f"\n   Placeholders: {', '.join(marks)}" if marks else "")
                    + (f"\n   Done when: {step['done_when']}" if step["done_when"] else ""))

        prompt = "\n".join([
            f"Dish: {item.name}", "", "Ingredients:", *(f"{n}. {i['name']}" for n, i in enumerate(facts["ingredients"], 1)),
            "", "Steps of the source:", *(fact_line(n, step) for n, step in enumerate(facts["steps"], 1))])
        if item.wish and (last := item.results.get("last_draft")):
            prompt += "\n\nYour last cards:\n" + "\n".join(f"- {c['title']}: {c['text']}" + (f" Done when: {c['done_when']}" if c["done_when"] else "")
                                                         for c in last["cards"])
            prompt += f"\n\nA person read them and asks for this change. The rules and facts above still apply:\n{item.wish}"
        draft = await self._ask(forms.CardsDraft, "cards", forms.WRITE, prompt)
        if mistakes := card_problems(draft, facts):
            again = await self._ask(forms.CardsDraft, "cards", forms.WRITE,
                                    f"{prompt}\n\nAn earlier answer had these mistakes. Avoid them:\n" + "\n".join(f"- {m['text']}" for m in mistakes))
            if len(card_problems(again, facts)) < len(mistakes):
                draft = again
        return {"text": f"{plural(len(draft.cards), 'card')}, with placeholders instead of numbers", "draft": draft.model_dump()}

    # 8. Check cards
    async def cards(self, item: ImportItem) -> dict:
        facts, lines = item.results["check"]["facts"], item.results["match"]["lines"]
        draft = forms.CardsDraft.model_validate(item.results["write"]["draft"])
        problems, slots = card_problems(draft, facts), slots_of(facts)
        async with self.sessions() as db:
            techniques = (await db.execute(select(Technique).order_by(Technique.name))).scalars().all()
            ids = [UUID(line["ingredient_id"]) for line in lines]
            ingredients = {str(i.id): i for i in (await db.execute(select(Ingredient).where(Ingredient.id.in_(ids)))).scalars()}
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
            if not done and technique and technique.done_when and any(w in plain(card.text) for w in technique.words):
                cards[-1] |= {"done_when": technique.done_when, "done_from": "technique"}
        # Only these are compared with the page. The others come from our own lists.
        from_page = [c["done_when"] if c["done_from"] == "page" else None for c in cards]
        self._add_safety(cards, ingredients)
        # Salt that only a step names goes to the card that names it.
        for line in lines:
            if not line["facts"]:
                word = tokens(line["name"])[-1]
                target = next((c for c in cards if word in tokens(c["instruction"])), cards[0])
                target["ingredients"].append(line["ingredient_id"])

        listed = "\n".join(f"- {i['quote']}" for i in facts["ingredients"])
        page = "\n".join(f"{n}. {s['quote']}" for n, s in enumerate(facts["steps"], 1))
        ours = "\n".join(f"Card {n}: {c['title']}. {c['instruction']}" + (f" Done when: {cue}" if cue else "")
                         for n, (c, cue) in enumerate(zip(cards, from_page), 1))
        try:
            answer = await self._ask(forms.Differences, "compare", forms.COMPARE, f"Source recipe:\n{listed}\n\n{page}\n\nOur cards:\n{ours}")
            problems += [problem("compare", f"Card {d.card}: {d.problem}") for d in answer.differences[:5]]
        except AIBadAnswer:
            problems.append(problem("compare", "AI could not compare the cards with the page. Read them carefully"))
        return {"text": plural(len(problems), "problem") if problems else "All ingredients, times and temperatures are used",
                "cards": cards, "problems": problems}

    @staticmethod
    def _add_safety(cards: list[dict], ingredients: dict[str, Ingredient]) -> None:
        """The last cooking card with raw meat or fish says when it is safe to eat."""
        for ingredient in ingredients.values():
            rule = rule_for(ingredient.name, ingredient.food_group)
            if not rule:
                continue
            word = family(ingredient.name, ingredient.food_group)
            names = {word, *(singular(w) for w in ingredient.name.split())}
            using = [c for c in cards if str(ingredient.id) in c["ingredients"] or names & set(tokens(c["instruction"]))]
            cooking = [c for c in using if c["duration_seconds"] or HEAT.search(c["instruction"])]
            if using:
                card = (cooking or using)[-1]
                card["done_when"], before = add_cue(card["done_when"], *rule), card["done_when"]
                card["done_from"] = card["done_from"] if card["done_when"] == before else f"{card['done_from']} and safety table" if before else "safety table"

    # 9. Find photos
    async def photos(self, item: ImportItem) -> dict:
        dish = item.results["write"]["draft"]["dish"]
        found, all_answered = await self.photo_finder.find(dish)
        for number, photo in enumerate(found):
            try:
                return {"text": plural(len(found), "candidate"), "candidates": found, "chosen": await self.photo_finder.save(photo), "number": number}
            except InvalidInputError:
                continue
        text = "No free photo found" if all_answered else "The photo services are busy. Search again later in Review"
        return {"text": text, "candidates": found, "chosen": None}

    async def save_recipe(self, item: ImportItem, by: str) -> None:
        """Makes the draft, or replaces only the steps when a person asked for a change."""
        results = item.results
        facts, lines, cards = results["check"]["facts"], results["match"]["lines"], results["cards"]["cards"]
        draft, page = results["write"]["draft"], results["base"]["page"]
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
