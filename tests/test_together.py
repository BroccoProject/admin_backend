"""Several people, the worker and AI work on the same recipes. Nobody may undo the work of somebody else."""
import asyncio

import pytest

from domain.exceptions import ChangedMeanwhileError, InvalidInputError
from helpers import changed, recipe, save
from infrastructure.database.connection import AsyncSessionLocal
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import ImportItem, Recipe
from services.recipes.recipe_service import RecipeService
from test_pipeline import FakeAI, kitchen, run, work  # noqa: F401


async def change(recipe_id: str, **values) -> None:
    """What the worker does when it finds a thumbnail."""
    async with AsyncSessionLocal() as db, AsyncAdminSessionLocal() as admin_db:
        await RecipeService(db, admin_db).change(recipe_id, lambda data: data.model_copy(update=values), by="worker", why="Test")


async def test_an_old_editor_cannot_undo_newer_changes(api):
    detail = await recipe(api)
    url = f"/recipes/{detail['id']}"
    await change(detail["id"], image_url="/media/new.webp")
    mine = {"revision": detail["revision"], "data": changed(detail, description="Mine.")}
    refused = await api.put(url, json=mine)
    assert refused.status_code == 409 and "Somebody changed this recipe" in refused.json()["detail"]
    now = (await api.get(url)).json()
    assert (now["data"]["image_url"], now["data"]["description"]) == ("/media/new.webp", "Pasta with chicken.")
    assert len((await api.get(f"{url}/versions")).json()) == 3, "A refused save makes no version"
    saved = await api.put(url, json={"revision": now["revision"], "data": {**now["data"], "description": "Mine."}})
    assert saved.status_code == 200 and saved.json()["data"]["image_url"] == "/media/new.webp"
    assert (await api.put(url, json={"revision": now["revision"], "data": saved.json()["data"]})).status_code == 200, "Saving the same thing twice hurts nobody"
    assert (await api.put(url, json=saved.json()["data"])).status_code == 422, "Nobody can save without saying what they saw"


async def test_new_nutrition_values_do_not_stop_an_editor(api):
    detail = await recipe(api)
    pasta = next(i for i in (await api.get("/ingredients")).json() if i["name"] == "pasta")
    await api.put(f"/ingredients/{pasta['id']}", json={**pasta, "kcal": 400})
    saved = await api.put(f"/recipes/{detail['id']}", json={"revision": detail["revision"], "data": changed(detail, description="New.")})
    assert saved.status_code == 200 and saved.json()["calculated"]["kcal"] == 550


async def test_changes_at_the_same_moment_are_all_kept(api):
    detail = await recipe(api)
    wanted = {"description": "New.", "image_url": "/media/new.webp", "servings": 3, "duration_minutes": 40, "source_url": "https://example.com/new"}
    await asyncio.gather(*(change(detail["id"], **{key: value}) for key, value in wanted.items()))
    data = (await api.get(f"/recipes/{detail['id']}")).json()["data"]
    assert {key: data[key] for key in wanted} == wanted


async def test_of_two_editors_at_the_same_moment_one_is_told(api):
    detail = await recipe(api)
    answers = await asyncio.gather(*(api.put(f"/recipes/{detail['id']}", json={"revision": detail["revision"], "data": changed(detail, title=t)}) for t in ("One", "Two")))
    assert sorted(a.status_code for a in answers) == [200, 409]


async def drafts(api, *names: str) -> list[dict]:
    return (await run(api, FakeAI(), *names))["items"]


async def test_publishing_together_is_all_or_nothing(kitchen):  # noqa: F811
    good = (await drafts(kitchen))[0]
    async with AsyncAdminSessionLocal() as db:  # A second finished dish, without another run.
        first = await db.get(ImportItem, good["id"])
        second = await recipe(kitchen, "Chicken pasta", image_url=None)
        other = ImportItem(batch_id=first.batch_id, position=1, name="Chicken pasta", status="review", recipe_id=second["id"], results=first.results, problems=[])
        db.add(other)
        await db.commit()
        ids = [good["id"], str(other.id)]
    assert (await kitchen.patch("/settings", json={"batch_publishing": True})).status_code == 200

    for order in (ids, ids[::-1]):
        refused = await kitchen.post("/imports/review/publish", json={"ids": order})
        assert refused.status_code == 422 and refused.json()["detail"] == "Nothing was published. Chicken pasta cannot be published yet. No thumbnail."
        assert {r["status"] for r in (await kitchen.get("/recipes")).json()["items"]} == {"draft"}
        assert {q["id"] for q in (await kitchen.get("/imports/review")).json()} == set(ids)
    await save(kitchen, second["id"], changed(second, image_url="/media/a.webp"))
    assert (await kitchen.post("/imports/review/publish", json={"ids": [*ids, ids[0]]})).json() == {"published": 2}
    assert {r["status"] for r in (await kitchen.get("/recipes")).json()["items"]} == {"published"}
    assert (await kitchen.get("/imports/review")).json() == []


async def test_nobody_edits_between_the_check_and_publishing(api):
    detail = await recipe(api)
    async with AsyncSessionLocal() as db, AsyncAdminSessionLocal() as admin_db:
        service = RecipeService(db, admin_db)
        locked = await service.locked([detail["id"]])
        spoil = asyncio.create_task(change(detail["id"], image_url=None))
        await asyncio.sleep(0.3)
        assert not spoil.done(), "It waits until the recipe is published"
        await service.publish(locked)
        with pytest.raises(InvalidInputError, match="No thumbnail"):  # Now it is published, so it cannot be broken any more.
            await spoil
    async with AsyncSessionLocal() as db:
        kept = await db.get(Recipe, detail["id"])
        assert kept.status == "published" and kept.image_url


async def test_ai_does_not_undo_what_changed_while_it_was_writing(kitchen):  # noqa: F811
    item = (await drafts(kitchen))[0]
    await kitchen.post(f"/imports/review/{item['id']}/change", json={"wish": "Make it shorter."})
    async with AsyncSessionLocal() as db, AsyncAdminSessionLocal() as admin_db:
        with pytest.raises(InvalidInputError, match="AI is writing"):
            await RecipeService(db, admin_db).change(item["recipe_id"], lambda data: data.model_copy(update={"servings": 9}), by="x", why="Test")
    await work(FakeAI())
    assert (await kitchen.get(f"/recipes/{item['recipe_id']}")).json()["data"]["servings"] == 2


def test_the_error_is_no_input_error():
    assert not issubclass(ChangedMeanwhileError, InvalidInputError), "The panel offers to put both changes together, so it has to know the difference"
