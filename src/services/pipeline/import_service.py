"""What the pages "Add recipes" and "Review" show and do. The work itself happens in worker.py."""
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from domain.exceptions import InvalidInputError
from domain.recipes.matching import dish_words
from domain.recipes.models import RecipeInput
from domain.recipes.rules import Food, has_meat
from domain.taxonomy import OPTIONS
from infrastructure.ai.base import AIError
from infrastructure.database.models import AppSetting, ImportBatch, ImportItem, Ingredient, Recipe, RecipeIngredient, RecipeVersion
from services.ingredients.ingredient_service import IngredientService
from services.pipeline import forms
from services.pipeline.checks import CHECKS, FIXABLE, not_checked, original, with_timers
from services.pipeline.photos import Busy, PhotoFinder
from services.pipeline.pipeline import STEPS, final_draft, final_lines, last_cards
from services.recipes.recalculate import FOOD_FIELDS
from services.recipes.recipe_service import BY_AI, RecipeService, as_input, together
from services.settings.settings_service import SettingsService

OPTION_HINTS = {
    "under_20": "ready in 20 minutes or less", "under_30": "ready in 30 minutes or less", "few_ingredients": "at most 6 ingredients, without oil, salt and spices",
    "one_pan": "cooked in a single pan, pot or tray", "air_fryer": "made in an air fryer", "no_cook": "nothing is heated",
    "high_protein": "a main dish with at least 30 g of protein in a portion", "meat_free": "without meat and fish, but filling",
}


def name_from_link(link: str) -> str:
    parts = [p for p in urlsplit(link).path.split("/") if re.search(r"[a-z]{3}", p, re.I)]
    return re.sub(r"[-_]+|\.html?$", " ", parts[-1]).strip().capitalize()[:80] if parts else link[:80]


class ImportService:
    def __init__(self, db: AsyncSession, admin_db: AsyncSession, settings: SettingsService, photos: PhotoFinder):
        self.db, self.admin_db, self.settings, self.photos = db, admin_db, settings, photos
        self.recipes = RecipeService(db, admin_db)

    # Adding
    async def start(self, lines: list[str], option: str | None, by: str, sites: list[str] | None = None) -> UUID:
        lines = list(dict.fromkeys(re.sub(r"\s+", " ", line).strip() for line in lines if line.strip()))
        if not lines:
            raise InvalidInputError("Enter at least one dish name or link.")
        items = []
        for position, line in enumerate(lines):
            link = line if re.match(r"https?://\S+$", line, re.I) else None
            if re.fullmatch(r"(?:https?://)?[\w-]+(?:\.[\w-]+)+/?", line, re.I):
                raise InvalidInputError(f"{line} is a whole website. Add it under 'Dishes from websites'.")
            if not link and len(line) > 100:
                raise InvalidInputError(f"Line {position + 1} is too long for a dish name. Use 'Paste recipe text' for a whole recipe.")
            items.append(ImportItem(position=position, name=name_from_link(link) if link else line, link=link, results={"sites": sites} if sites else {}))
        dishes = f"{len(items)} dishes" if len(items) > 1 else items[0].name
        return await self._add(f"{OPTIONS[option]}, {dishes}" if option in OPTIONS else dishes, items, by)

    async def paste(self, name: str, text: str, link: str | None, by: str) -> UUID:
        if len(text) < 100:
            raise InvalidInputError("This is too short for a recipe. Paste the ingredients and all steps.")
        return await self._add(name, [ImportItem(position=0, name=name, pasted_text=text[:20_000], link=link or None)], by)

    async def _add(self, name: str, items: list[ImportItem], by: str) -> UUID:
        batch = ImportBatch(name=name, created_by=by, items=items)
        self.admin_db.add(batch)
        await self.admin_db.commit()
        return batch.id

    async def suggest(self, option: str | None, without: list[str]) -> list[str]:
        titles = (await self.db.execute(select(Recipe.title).order_by(Recipe.created_at.desc()).limit(300))).scalars().all()
        known = [*titles, *without]
        wish = f"{OPTIONS[option]} ({OPTION_HINTS.get(option, 'a dish for this occasion')})" if option in OPTIONS else "different kinds of main dishes"
        try:
            answer = await (await self.settings.text_ai()).ask(
                forms.DishNames, task="suggest", version=forms.VERSION, system=forms.SUGGEST, timeout=90,
                prompt=f"Suggest 8 dishes for: {wish}\nWe already have these, suggest others: {', '.join(known) or 'nothing yet'}")
        except AIError as error:
            raise InvalidInputError(str(error)) from None
        have = [dish_words(name) for name in known]
        return [name for name in dict.fromkeys(answer.names) if dish_words(name) not in have][:5]

    # Runs
    async def _states(self, items: list[ImportItem]) -> dict[UUID, tuple[str, int, dict | None]]:
        """The state people see: a finished dish is ready, or it still has problems that somebody has to look at."""
        finished = [i for i in items if i.status == "review"]
        recipes = await self.recipes.summaries([i.recipe_id for i in finished if i.recipe_id])
        states = {i.id: (i.status, 0, None) for i in items}
        for item in finished:
            recipe = recipes.get(item.recipe_id)
            if recipe is None:
                states[item.id] = ("discarded", 0, None)
            elif recipe["status"] == "published":
                states[item.id] = ("published", 0, recipe)
            else:
                count = sum(not p["solved"] for p in item.problems) + len(recipe["failed"])
                states[item.id] = ("check" if count else "ready", count, recipe)
        return states

    async def runs(self) -> dict:
        batches = (await self.admin_db.execute(
            select(ImportBatch).options(selectinload(ImportBatch.items)).order_by(ImportBatch.created_at.desc()).limit(20))).scalars().all()
        states = await self._states([i for b in batches for i in b.items])
        return {"runs": [self._summary(b, states) for b in batches], **await self.status()}

    @staticmethod
    def _summary(batch: ImportBatch, states: dict) -> dict:
        counts = Counter(states[i.id][0] for i in batch.items)
        return {"id": batch.id, "name": batch.name, "created_at": batch.created_at, "paused": batch.paused, "counts": counts,
                "running": bool(counts["waiting"] + counts["running"])}

    async def status(self) -> dict:
        """Is the worker running, and how much of today's limit is left?"""
        row = await self.admin_db.get(AppSetting, "worker")
        value = row.value if row else {}
        seen = datetime.fromisoformat(value["seen"]) if value.get("seen") else None
        return {"worker": bool(seen and datetime.now(timezone.utc) - seen < timedelta(seconds=45)), "note": value.get("note"),
                "today": await started_today(self.admin_db), "per_day": (await self.settings.settings()).recipes_per_day}

    async def run(self, batch_id: UUID) -> dict:
        batch = await self.admin_db.get(ImportBatch, batch_id, options=[selectinload(ImportBatch.items)])
        if batch is None:
            raise InvalidInputError("This run does not exist.")
        states = await self._states(batch.items)
        return {**self._summary(batch, states), **await self.status(), "items": [
            {"id": i.id, "name": i.name, "state": states[i.id][0], "message": i.message, "recipe_id": i.recipe_id, "log": self._log(i)} for i in batch.items]}

    @staticmethod
    def _log(item: ImportItem) -> list[dict]:
        return [{"key": key, "name": name, "by": by, "text": item.results.get(key, {}).get("text")} for key, (name, by) in STEPS.items()]

    async def pause(self, batch_id: UUID, paused: bool) -> None:
        batch = await self.admin_db.get(ImportBatch, batch_id)
        if batch:
            batch.paused = paused
            await self.admin_db.commit()

    async def again(self, item_id: UUID) -> None:
        """Failed dishes go on at the step that failed. Skipped ones are added although a similar recipe exists."""
        item = await self._item(item_id, ("failed", "skipped"))
        results = dict(item.results)
        if item.status == "skipped":
            results["anyway"] = True
        elif "base" not in results:  # Look for other pages.
            results = {k: v for k, v in results.items() if k in ("anyway", "sites")}
        elif "cards" in results:  # The recipe could not be saved, so something in these results is wrong. Most AI answers are remembered, so this is quick.
            results = {k: v for k, v in results.items() if k not in ("check", "match", "write", "cards")}
        item.results, item.status, item.message, item.attempts, item.not_before = results, "waiting", None, 0, None
        await self.admin_db.commit()

    # Review
    async def _item(self, item_id: UUID, statuses: tuple[str, ...] = ("review",), lock: bool = False) -> ImportItem:
        """Who needs a lock on the recipe too takes that one first. Two databases cannot notice when two people wait for each other."""
        item = await self.admin_db.get(ImportItem, item_id, populate_existing=lock, with_for_update=lock or None)
        if item is None or item.status not in statuses:
            raise InvalidInputError("Somebody already finished this one. Reload the page.")
        return item

    async def queue(self) -> list[dict]:
        items = (await self.admin_db.execute(
            select(ImportItem).where(ImportItem.status == "review").order_by(ImportItem.finished_at))).scalars().all()
        states = await self._states(items)
        return [{"id": i.id, "title": recipe["title"], "image_url": recipe["image_url"], "state": state, "problems": count}
                for i in items for state, count, recipe in [states[i.id]] if state in ("ready", "check")]

    async def item(self, item_id: UUID) -> dict:
        item = await self._item(item_id)
        results, recipe = item.results, await self.recipes.detail(item.recipe_id)
        data: RecipeInput = recipe["data"]
        cards, lines = results["cards"]["cards"], {line["ingredient_id"]: line for line in final_lines(results)}
        known = {i.id: i for i in (await self.db.execute(
            select(Ingredient).where(Ingredient.id.in_([line.ingredient_id for line in data.ingredients])))).scalars()}
        same_length, page = len(cards) == len(data.steps), results["base"]["page"]

        def card(index: int, step) -> dict:
            made = cards[index] if same_length else next((c for c in cards if c["title"] == step.title), {"quotes": []})
            changed = made.get("instruction") != step.instruction or made.get("done_when") != step.done_when
            return {"title": step.title, "instruction": step.instruction, "done_when": step.done_when, "duration_seconds": step.duration_seconds,
                    "ingredients": [{"name": known[i.ingredient_id].name, "amount": i.amount, "unit": i.unit} for i in step.ingredients],
                    "quotes": made["quotes"], "original": original(page, made["quotes"]), "done_from": None if changed else made["done_from"], "changed": changed}

        def ingredient(line) -> dict:
            row = known[line.ingredient_id]
            grams = Food(name=row.name, amount=line.amount, unit=line.unit, prep_note=line.prep_note, **{k: getattr(row, k) for k in FOOD_FIELDS}).grams
            return {"id": row.id, "name": row.name, "confirmed": row.confirmed, "matched_to": row.matched_to, "allergens": row.allergens, "amount": line.amount, "unit": line.unit,
                    "quotes": (quotes := lines.get(str(row.id), {"quotes": []})["quotes"]), "original": original(page, quotes), "grams": None if grams is None else round(grams),
                    "protein_g": None if grams is None or row.protein_g is None else round(grams * float(row.protein_g) / 100, 1)}

        open_by_check = {}
        for p in item.problems:
            if not p["solved"]:
                open_by_check.setdefault(p["check"], []).append(p["text"])
        page_minutes, skipped = results["check"]["facts"].get("page_minutes"), not_checked(results)
        added = page_minutes not in (with_timers(results["check"]["facts"]["minutes"], cards), data.duration_minutes)
        return {
            "id": item.id, "recipe": recipe, "page_minutes": page_minutes if added else None, "problems": [{**p, "fixable": p["check"] in FIXABLE} for p in item.problems],
            "base": {k: results["base"]["page"].get(k) for k in ("url", "site", "title", "kcal", "protein")}, "others": results["base"]["others"],
            "cards": [card(i, s) for i, s in enumerate(data.steps)], "ingredients": [ingredient(line) for line in data.ingredients],
            "photos": results["photos"]["candidates"],
            "checks": [{"text": text, "by": by, "ok": key not in open_by_check, "problem": "; ".join(open_by_check.get(key, [])),
                        "skipped": skipped.get(key) if key not in open_by_check else None}
                       for key, (text, by) in CHECKS.items()] + [{**{k: c[k] for k in ("text", "ok", "problem")}, "by": "Code", "skipped": None} for c in recipe["checks"]],
        }

    async def solve(self, item_id: UUID, key: str) -> None:
        item = await self._item(item_id)
        items = [item]
        for problem in item.problems:
            if problem["key"] == key and not problem["solved"] and problem.get("piece"):  # From now on every recipe can count this food in pieces.
                food = await self.db.get(Ingredient, UUID(problem["ingredient_id"]))
                if food and not food.grams_per_piece:
                    await IngredientService(self.db).save(food.id, {"name": food.name, "aliases": food.aliases, "grams_per_piece": problem["piece"]})
            if problem["key"] == key and not problem["solved"] and problem.get("alias"):
                await IngredientService(self.db).add_alias(UUID(problem["ingredient_id"]), problem["alias"])
                # The answer is the same for every recipe that has this question.
                items = (await self.admin_db.execute(select(ImportItem).where(ImportItem.status == "review"))).scalars().all()
        for each in items:
            each.problems = [{**p, "solved": p["solved"] or p["key"] == key} for p in each.problems]
        await self.admin_db.commit()

    async def new_ingredients(self) -> list[dict]:
        """Everything about ingredients that a person has to confirm, once for all waiting recipes, with the words of the pages."""
        items = (await self.admin_db.execute(
            select(ImportItem).where(ImportItem.status == "review").order_by(ImportItem.finished_at))).scalars().all()
        used: dict[UUID, set[str]] = {}
        for recipe_id, ingredient_id in (await self.db.execute(select(RecipeIngredient.recipe_id, RecipeIngredient.ingredient_id).where(
                RecipeIngredient.recipe_id.in_([i.recipe_id for i in items])))).all():
            used.setdefault(recipe_id, set()).add(str(ingredient_id))
        rows: dict[tuple, dict] = {}
        for item in items:
            asked = {p["ingredient_id"]: p for p in item.problems if p.get("alias") and not p["solved"]}
            for line in final_lines(item.results):
                if line["ingredient_id"] not in used.get(item.recipe_id, ()):
                    continue  # Removed by hand.
                question = asked.get(line["ingredient_id"])
                row = rows.setdefault((line["ingredient_id"], question and question["key"]), {
                    "quotes": [], "recipes": [], "alias": question and question["alias"], "key": question and question["key"], "item": item.id, "recipe_id": item.recipe_id})
                row["quotes"] += [q for q in line["quotes"] if q not in row["quotes"]]
                row["recipes"].append(item.name)
        known = {str(i.id): i for i in (await self.db.execute(select(Ingredient).where(Ingredient.id.in_({UUID(key) for key, _ in rows})))).scalars()}
        return [{**row, **{k: getattr(known[key], k) for k in ("id", "name", "confirmed", "matched_to", "kcal", "protein_g", "allergens", "food_group")},
                 "contains_meat": has_meat(known[key].food_group, known[key].allergens, known[key].contains_meat)}
                for (key, question), row in rows.items() if question or not known[key].confirmed]

    async def find_photos(self, item_id: UUID, words: str) -> None:
        item = await self._item(item_id)
        try:
            found = await self.photos.find(words)
        except Busy:
            raise InvalidInputError("The photo service is busy. Try again in a minute.") from None
        if not found:
            raise InvalidInputError("No photo found with these words that we may certainly use.")
        known = {photo["url"]: photo for photo in [*found, *item.results["photos"]["candidates"]]}
        item.results = {**item.results, "photos": {**item.results["photos"], "candidates": list(known.values())[:16]}}
        await self.admin_db.commit()

    async def choose_photo(self, item_id: UUID, number: int, by: str) -> None:
        item = await self._item(item_id)
        candidates = item.results["photos"]["candidates"]
        if not 0 <= number < len(candidates):
            raise InvalidInputError("This photo does not exist.")
        photo = await self.photos.save(candidates[number])
        await self.recipes.change(item.recipe_id, lambda data: data.model_copy(update=photo), by=by, why="Other photo")

    async def publish_recipe(self, recipe_id: UUID) -> dict:
        """From the editor. A dish that is still in Review is published there, so its open questions count here too."""
        rows = dict((await self.admin_db.execute(select(ImportItem.status, ImportItem.id).where(
            ImportItem.recipe_id == recipe_id, ImportItem.status.in_(("waiting", "running", "review"))))).all())
        if rows.keys() & {"waiting", "running"}:
            raise InvalidInputError("AI is writing the cards of this recipe again. Wait until it is back in Review.")
        if "review" not in rows:
            return await self.recipes.set_status(recipe_id, published=True)
        await self.publish([rows["review"]])
        return await self.recipes.detail(recipe_id)

    async def publish(self, ids: list[UUID]) -> int:
        if len(ids) > 1 and not (await self.settings.settings()).batch_publishing:
            raise InvalidInputError("Publishing several recipes at once is switched off. See Connections and limits.")
        ids = sorted(set(ids))
        # Everything stays locked while it is checked, so what is published is what was checked.
        recipes = {r.id: r for r in await self.recipes.locked([(await self._item(item_id)).recipe_id for item_id in ids])}
        items = [await self._item(item_id, lock=True) for item_id in ids]
        failed = await self.recipes.problems(list(recipes.values()))
        problems = [f"{item.name} still has open problems in Review." if any(not p["solved"] for p in item.problems) else failed.get(item.recipe_id) for item in items]
        if found := [p for p in problems if p]:
            raise InvalidInputError(together(found) if len(ids) == 1 else f"Nothing was published. {together(found)}")
        for item in items:
            edits = select(func.count()).where(RecipeVersion.recipe_id == item.recipe_id, RecipeVersion.why.in_(("Edited", BY_AI)))
            item.status, item.changed_by_hand = "published", bool((await self.admin_db.execute(edits)).scalar_one())
        # Two databases have two commits. All that can fail happens before the first one, and Review already hides a dish whose recipe is published.
        await self.admin_db.flush()
        await self.recipes.publish(list(recipes.values()))
        await self.admin_db.commit()
        for item in items:
            await self._remember_names(item)
        return len(items)

    async def _remember_names(self, item: ImportItem) -> None:
        """A person looked at the recipe, so the next page with "paprika powder" finds paprika without AI."""
        used = {str(line.ingredient_id) for line in (await self.recipes.detail(item.recipe_id))["data"].ingredients}
        for new in item.results["match"].get("aliases", []):
            if new["ingredient_id"] in used and re.fullmatch(r"[^\W\d_]+(?:[ -][^\W\d_]+){0,3}", new["alias"]) and " or " not in new["alias"]:
                try:
                    await IngredientService(self.db).add_alias(UUID(new["ingredient_id"]), new["alias"])
                except InvalidInputError:
                    pass  # Another ingredient has this name by now.

    async def discard(self, item_id: UUID) -> None:
        item = await self._item(item_id)
        await self.recipes.delete(item.recipe_id)
        item.status, item.recipe_id = "discarded", None
        await self.admin_db.commit()

    async def fix(self, item_id: UUID) -> None:
        """AI corrects all open problems in the text of the cards at once."""
        item = await self._item(item_id)
        checks = (await self.recipes.detail(item.recipe_id))["checks"]
        texts = [f"- {p['text']}" for p in item.problems if not p["solved"] and p["check"] in FIXABLE]
        texts += [f"- {c['problem']}. Every ingredient has to be on a card" for c in checks if c["key"] == "used" and not c["ok"]]
        texts += [f"- {c['problem']}. Leave out what is not on the list" for c in checks if c["key"] == "allergens" and not c["ok"]]
        if not texts:
            raise InvalidInputError("There is nothing here that AI can fix.")
        await self.change(item_id, "\n".join(["Correct these mistakes and leave everything else as it is:", *texts]), choose=False)

    async def change(self, item_id: UUID, wish: str, choose: bool = True) -> None:
        """AI writes the cards again. It gets the original facts, the cards as they are now and the wish, never only the wish.
        Cards that a person edited stay as they are, except when the wish names them: "make card 2 shorter"."""
        [recipe] = await self.recipes.locked([(await self._item(item_id)).recipe_id])  # Nobody edits it between here and the new status.
        item, data = await self._item(item_id, lock=True), as_input(recipe)
        before = {k: item.results[k] for k in ("write", "cards")}  # Comes back when AI cannot do it.
        item.results = {**{k: v for k, v in item.results.items() if k not in before}, "before": before,
                        "last_draft": {**final_draft(item.results), "cards": last_cards(item.results, data, wish if choose else "")}}
        item.wish, item.status, item.attempts = wish.strip(), "waiting", 0
        await self.admin_db.commit()
        await self.db.commit()

    async def trust(self) -> dict:
        """How often a recipe needed a change before it was published. It tells when publishing in groups is safe."""
        rows = (await self.admin_db.execute(select(ImportItem.changed_by_hand).where(ImportItem.status == "published"))).scalars().all()
        return {"published": len(rows), "changed": sum(bool(r) for r in rows)}


async def started_today(db: AsyncSession) -> int:
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return (await db.execute(select(func.count()).where(ImportItem.started_at >= midnight))).scalar_one()
