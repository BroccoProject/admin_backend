import hashlib
from collections.abc import Callable
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from domain.exceptions import ChangedMeanwhileError, InvalidInputError
from domain.recipes.card_amounts import fit
from domain.recipes.matching import Names
from domain.recipes.models import RecipeInput
from domain.recipes.rules import USUAL_KCAL, Calculated, publish_checks
from domain.recipes.skills import skills_of
from domain.taxonomy import CUISINES, DISH_TYPES, OPTIONS
from infrastructure.database.models import Category, ImportItem, Ingredient, Recipe, RecipeVersion, RoadmapNode, StepPhoto
from infrastructure.database.repositories.recipe_repository import LINES, RecipeRepository
from services.recipes.recalculate import foods_of, recalculate


BY_AI = "Changed by AI"  # The reason of a version.


def as_input(recipe: Recipe) -> RecipeInput:
    def lines(rows, *fields):
        return [{field: getattr(row, field) for field in fields} for row in rows]

    place = {line.ingredient_id: line.sort_order for line in recipe.ingredients}  # On a step they have the same order as on the list.
    # Recipes of the first app have other words in these two columns.
    labels = {field: value if (value := getattr(recipe, field)) in allowed else None for field, allowed in (("cuisine", CUISINES), ("dish_type", DISH_TYPES))}
    return RecipeInput(
        **{field: getattr(recipe, field) for field in RecipeInput.model_fields.keys() - LINES - labels.keys()}, **labels,
        ingredients=lines(sorted(recipe.ingredients, key=lambda i: i.sort_order), "ingredient_id", "amount", "unit", "prep_note"),
        steps=[{**lines([step], "id", "instruction", "done_when", "duration_seconds", "technique_id", "image_url", "image_is_ai")[0],
                "title": step.title or "", "ingredients": lines(sorted(step.ingredients, key=lambda i: place.get(i.ingredient_id, len(place))), "ingredient_id", "amount", "unit")}
               for step in sorted(recipe.steps, key=lambda s: s.step_number)],
        videos=lines(sorted(recipe.videos, key=lambda v: v.sort_order),
                     "youtube_id", "title", "channel", "thumbnail_url", "start_seconds", "note"),
    )


def revision_of(data: RecipeInput) -> str:
    """Tells if two people look at the same content. New nutrition values are no new content, so they never get in the way of saving."""
    return hashlib.sha256(data.model_dump_json().encode()).hexdigest()[:32]


def follow_list(before: RecipeInput, data: RecipeInput) -> RecipeInput:
    """When only the ingredient list got another amount, the amounts on the steps change with it. Steps that a person changed too stay as they are."""
    def amount(line) -> tuple[float, str] | None:
        return (float(line.amount), line.unit) if line.amount and line.unit else None

    def on_steps(recipe: RecipeInput) -> dict[UUID, list]:
        parts: dict[UUID, list] = {}
        for step in recipe.steps:
            for line in step.ingredients:
                parts.setdefault(line.ingredient_id, []).append(amount(line))
        return parts

    old, new = ({line.ingredient_id: amount(line) for line in recipe.ingredients} for recipe in (before, data))
    was, now = on_steps(before), on_steps(data)
    follow = {key for key in old.keys() & new.keys() if old[key] != new[key] and was.get(key) == now.get(key)}
    if not follow:
        return data
    data = data.model_copy(deep=True)
    for line in (line for step in data.steps for line in step.ingredients if line.ingredient_id in follow):
        line.amount, line.unit = fit(amount(line), old[line.ingredient_id], new[line.ingredient_id]) or (None, None)
    return data


def list_row(recipe: Recipe) -> dict:
    """The short form of a recipe, for lists and for the roadmap editor."""
    fields = ("id", "title", "image_url", "status", "duration_minutes", "difficulty_level", "main_protein", "protein_g", "kcal", "options", "updated_at")
    return {field: getattr(recipe, field) for field in fields}


def together(problems: list[str], most: int = 5) -> str:
    """One message about several recipes that were chosen together."""
    if len(problems) == 1:
        return problems[0]
    more = f" And {len(problems) - most} more." if len(problems) > most else ""
    return f"{' '.join(problems[:most])}{more}"


class RecipeService:
    """db holds what the app shows, admin_db what only the panel needs, such as earlier versions."""

    def __init__(self, db: AsyncSession, admin_db: AsyncSession):
        self.db, self.admin_db = db, admin_db
        self.repository = RecipeRepository(db)

    async def find(self, **filters) -> dict:
        rows, total = await self.repository.find(**filters)
        return {"items": [{**list_row(recipe), "roadmaps": maps} for recipe, maps in rows], "total": total}

    async def detail(self, recipe_id: UUID) -> dict:
        recipe = await self.repository.get(recipe_id)
        checks = self._checks(recipe, await self._library())
        await self.db.commit()
        await self.db.refresh(recipe, ["updated_at"])  # The database sets it when the rules gave new values.
        maps = await self.db.execute(select(Category.id, Category.title).join(RoadmapNode).where(RoadmapNode.recipe_id == recipe_id))
        calculated = ("kcal", "protein_g", "carbs_g", "fat_g", "options", "allergens", "main_protein")
        data = as_input(recipe)
        return {
            "id": recipe.id, "status": recipe.status, "origin": recipe.origin, "updated_at": recipe.updated_at,
            "revision": revision_of(data), "data": data, "calculated": {key: getattr(recipe, key) for key in calculated},
            "checks": checks,
            "roadmaps": [{"id": i, "title": t} for i, t in maps],
        }

    async def create(self, data: RecipeInput, *, origin: str, by: str, recipe_id: UUID | None = None) -> UUID:
        recipe = await self.repository.add(data.title, origin, recipe_id)
        await self._write(recipe, data, by, "Created")
        return recipe.id

    async def change(self, recipe_id: UUID, edit: Callable[[RecipeInput], RecipeInput], *, by: str, why: str) -> dict:
        """The only way to change a recipe. "edit" gets it as it is now and returns it as it should be.
        The recipe is locked in between, so the server, the worker and other people cannot undo each other's changes."""
        recipe = await self.repository.get(recipe_id, lock=True)
        now = as_input(recipe)
        data = edit(now.model_copy(deep=True))
        if data != now:
            if why != BY_AI:
                await self._refuse_while_ai_writes(recipe_id)
            await self._write(recipe, data, by, why)
        return await self.detail(recipe_id)

    async def save(self, recipe_id: UUID, data: RecipeInput, revision: str, *, by: str) -> dict:
        """A whole recipe from the editor. "revision" says what the person saw when they started."""
        def edit(now: RecipeInput) -> RecipeInput:
            if data != now and revision != revision_of(now):
                raise ChangedMeanwhileError("Somebody changed this recipe after you opened it, so nothing was saved.")
            return data
        return await self.change(recipe_id, edit, by=by, why="Edited")

    async def _refuse_while_ai_writes(self, recipe_id: UUID) -> None:
        if (await self.admin_db.execute(select(ImportItem.id).where(ImportItem.recipe_id == recipe_id, ImportItem.status.in_(("waiting", "running"))).limit(1))).first():
            raise InvalidInputError("AI is writing the cards of this recipe again. Wait until it is back in Review.")

    async def _write(self, recipe: Recipe, data: RecipeInput, by: str, why: str) -> None:
        await self.repository.write(recipe, follow_list(as_input(recipe), data))
        recipe = await self.repository.get(recipe.id)
        self._calculate(recipe)
        recipe.updated_at = datetime.now(timezone.utc)
        if recipe.status == "published" and (problem := (await self.problems([recipe])).get(recipe.id)):
            raise InvalidInputError(problem)
        # The published app reads name and photo from the roadmap, so they follow the recipe.
        await self.db.execute(update(RoadmapNode).where(RoadmapNode.recipe_id == recipe.id).values(title=recipe.title, preview_image_url=recipe.image_url))
        # First the recipe: an extra version without a change would be confusing, a missing one is not.
        await self.db.commit()
        self.admin_db.add(RecipeVersion(recipe_id=recipe.id, data=as_input(recipe).model_dump(mode="json"), created_by=by, why=why))
        await self._answer_questions(recipe)
        await self.admin_db.commit()

    async def _answer_questions(self, recipe: Recipe) -> None:
        """Who changes an estimate or a card in the editor has seen it, so Review does not ask about it any more."""
        now = {str(line.ingredient_id): (float(line.amount or 0), line.unit) for line in recipe.ingredients}
        details = {"servings": recipe.servings, "minutes": recipe.duration_minutes}
        texts = {(step.title, step.instruction, step.done_when) for step in recipe.steps}
        for item in (await self.admin_db.execute(select(ImportItem).where(ImportItem.recipe_id == recipe.id, ImportItem.status == "review"))).scalars():
            cards = {number: (c["title"], c["instruction"], c["done_when"]) for number, c in enumerate(item.results["cards"]["cards"], 1)}

            def answered(p: dict) -> bool:
                if p["check"] == "estimate":
                    return details[p["field"]] != p["value"] if "field" in p else now.get(p["ingredient_id"]) != (float(p["amount"] or 0), p["unit"])
                if p["check"] == "match":  # Somebody chose another ingredient, so ours was wrong and its name must not be learned.
                    return p["ingredient_id"] not in now
                if p.get("unusual"):
                    return recipe.kcal is not None and USUAL_KCAL[0] <= recipe.kcal <= USUAL_KCAL[1]
                return p.get("card") in cards and cards[p["card"]] not in texts

            if any(answered(p) for p in item.problems if not p["solved"]):
                item.problems = [{**p, "solved": p["solved"] or answered(p)} for p in item.problems]

    @staticmethod
    def _calculate(recipe: Recipe) -> Calculated:
        steps = " ".join(f"{step.title}. {step.instruction}" for step in recipe.steps)
        skills = skills_of(recipe.skills, recipe.title, recipe.meal_type, recipe.methods, steps)
        if skills != recipe.skills:
            recipe.skills = skills
        return recalculate(recipe)

    async def _library(self) -> Names:
        """The names of all our ingredients, to find those that a step names."""
        rows = (await self.db.execute(select(Ingredient).order_by(Ingredient.name))).scalars()
        return Names.build((row, row.name, row.aliases or []) for row in rows)

    def _checks(self, recipe: Recipe, library: Names) -> list[dict]:
        used = {row.ingredient.name for step in recipe.steps for row in step.ingredients}
        return publish_checks(recipe, foods_of(recipe), self._calculate(recipe).problems, used, library)

    async def summaries(self, ids: list[UUID]) -> dict[UUID, dict]:
        """What the review list needs about many recipes at once."""
        library = await self._library()
        return {recipe.id: {"title": recipe.title, "image_url": recipe.image_url, "status": recipe.status,
                            "failed": [c["problem"] for c in self._checks(recipe, library) if not c["ok"]]}
                for recipe in await self.repository.get_many(ids)}

    async def locked(self, ids: list[UUID]) -> list[Recipe]:
        """These recipes, and nobody else can change them until the next commit."""
        recipes = await self.repository.get_many(ids, lock=True)
        if len(recipes) < len(set(ids)):
            raise InvalidInputError("This recipe does not exist any more." if len(ids) == 1 else "Some of these recipes do not exist any more. Reload the page.")
        return recipes

    async def problems(self, recipes: list[Recipe]) -> dict[UUID, str]:
        """Why recipes cannot be published. Those that can are not in the answer."""
        library = await self._library()
        failed = {recipe.id: next((c["problem"] for c in self._checks(recipe, library) if not c["ok"]), None) for recipe in recipes}
        return {recipe.id: f"{recipe.title} cannot be published yet. {failed[recipe.id]}." for recipe in recipes if failed[recipe.id]}

    async def publish(self, recipes: list[Recipe]) -> None:
        """Publishes all of these locked recipes in one transaction, or none of them."""
        if problems := await self.problems(recipes):
            raise InvalidInputError(together(list(problems.values())))
        for recipe in recipes:
            recipe.status, recipe.published_at = "published", recipe.published_at or datetime.now(timezone.utc)
        await self.db.commit()

    async def set_status(self, recipe_id: UUID, published: bool) -> dict:
        [recipe] = await self.locked([recipe_id])
        if published:
            await self.publish([recipe])
        else:
            maps = (await self.db.execute(select(Category.title).join(RoadmapNode).where(
                RoadmapNode.recipe_id == recipe_id, Category.status == "published"))).scalars().all()
            if maps:
                raise InvalidInputError(f"Take the dish off these published roadmaps first: {', '.join(maps)}.")
            recipe.status = "draft"
            await self.db.commit()
        return await self.detail(recipe_id)

    async def delete(self, recipe_id: UUID) -> None:
        await self.repository.get(recipe_id)
        if kept := (await self.delete_many([recipe_id]))["kept"]:
            raise InvalidInputError(f"Take the dish off these roadmaps first: {', '.join(kept[0]['roadmaps'])}.")

    async def delete_many(self, ids: list[UUID]) -> dict:
        """Dishes on a roadmap stay, because the roadmap would get a hole. The answer names them."""
        maps: dict[UUID, list[str]] = {}
        for recipe_id, title in await self.db.execute(
                select(RoadmapNode.recipe_id, Category.title).join(Category).where(RoadmapNode.recipe_id.in_(ids)).order_by(Category.title)):
            maps.setdefault(recipe_id, []).append(title)
        names = dict((await self.db.execute(select(Recipe.id, Recipe.title).where(Recipe.id.in_(ids)).order_by(Recipe.title))).all())
        gone = [recipe_id for recipe_id in names if recipe_id not in maps]
        await self.db.execute(delete(Recipe).where(Recipe.id.in_(gone)))
        await self.db.commit()
        for model in (RecipeVersion, StepPhoto):
            await self.admin_db.execute(delete(model).where(model.recipe_id.in_(gone)))
        await self.admin_db.commit()
        return {"deleted": len(gone), "kept": [{"title": names[i], "roadmaps": maps[i]} for i in names if i in maps]}

    async def versions(self, recipe_id: UUID) -> list[dict]:
        rows = await self.admin_db.execute(
            select(RecipeVersion).where(RecipeVersion.recipe_id == recipe_id).order_by(RecipeVersion.created_at.desc()).limit(50))
        return [{"id": v.id, "created_at": v.created_at, "created_by": v.created_by, "why": v.why, "title": v.data["title"],
                 "steps": len(v.data["steps"]), "ingredients": len(v.data["ingredients"])} for v in rows.scalars()]

    async def restore(self, recipe_id: UUID, version_id: UUID, *, by: str) -> dict:
        version = await self.admin_db.get(RecipeVersion, version_id)
        if version is None or version.recipe_id != recipe_id:
            raise InvalidInputError("This version does not exist.")
        data = RecipeInput.model_validate(version.data)
        return await self.change(recipe_id, lambda _: data, by=by, why=f"Back to {version.created_at:%d %b %H:%M}")

    async def overview(self) -> dict:
        published = Recipe.status == "published"
        option = func.unnest(Recipe.options).label("option")
        counts = dict((await self.db.execute(select(option, func.count()).where(published).group_by(option))).all())
        return {
            "published": (await self.db.execute(select(func.count()).where(published))).scalar_one(),
            "drafts": (await self.db.execute(select(func.count()).where(~published))).scalar_one(),
            "unconfirmed": (await self.db.execute(select(func.count()).where(~Ingredient.confirmed))).scalar_one(),
            "options": {key: counts.get(key, 0) for key in OPTIONS},
        }
