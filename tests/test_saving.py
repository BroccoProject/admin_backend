"""Saving must not lose or damage data that belongs to someone else."""
import io
from uuid import UUID, uuid4

from PIL import Image
from sqlalchemy import select, text

from helpers import changed, ingredient, recipe
from infrastructure import storage
from infrastructure.database.models import Ingredient, Profile, RecipeStep, UserCompletedNode


async def test_roadmap_keeps_node_ids_and_finished_dishes(api, db):
    first, second, third = [await recipe(api, title) for title in ("One", "Two", "Three")]
    nodes = [{"recipe_id": r["id"], "title": "x", "x": i, "y": 0, "prerequisite_indices": [i - 1] if i else []}
             for i, r in enumerate((first, second))]
    roadmap = (await api.post("/categories", json={"title": "Basics", "nodes": nodes})).json()
    before = (await api.get(f"/categories/{roadmap['id']}/nodes")).json()
    ids = {n["recipe_id"]: n["id"] for n in before}
    user = uuid4()
    db.add(Profile(id=user))
    await db.flush()
    db.add(UserCompletedNode(user_id=user, node_id=UUID(ids[first["id"]])))
    await db.commit()

    # Reversed, one dish added, the second one removed. Sent without ids, like the old editor does.
    new = [{"recipe_id": third["id"], "title": "Three", "x": 0, "y": 0},
           {"recipe_id": first["id"], "title": "One", "x": 1, "y": 0, "prerequisite_indices": [0]}]
    assert (await api.patch(f"/categories/{roadmap['id']}", json={"nodes": new})).status_code == 200
    after = {n["recipe_id"]: n for n in (await api.get(f"/categories/{roadmap['id']}/nodes")).json()}
    assert set(after) == {first["id"], third["id"]}
    assert after[first["id"]]["id"] == ids[first["id"]]
    assert after[first["id"]]["prerequisite_ids"] == [after[third["id"]]["id"]]
    assert (await db.execute(select(UserCompletedNode))).scalars().one().node_id == UUID(ids[first["id"]])


async def test_same_dish_twice_on_a_roadmap_is_refused(api):
    node = {"recipe_id": (await recipe(api))["id"], "title": "x", "x": 0, "y": 0}
    response = await api.post("/categories", json={"title": "Twice", "nodes": [node, node]})
    assert response.status_code == 422 and "twice" in response.json()["detail"]


async def test_editing_keeps_translations_unless_the_text_changed(api, db):
    detail = await recipe(api)
    await db.execute(text("UPDATE recipe_steps SET instruction_i18n = jsonb_build_object('pl', instruction)"))
    await db.commit()
    data = changed(detail)
    data["steps"] = [{**data["steps"][1], "instruction": "Fry the chicken slowly."}, data["steps"][0]]
    assert (await api.put(f"/recipes/{detail['id']}", json=data)).status_code == 200
    steps = (await db.execute(select(RecipeStep).order_by(RecipeStep.step_number))).scalars().all()
    assert [s.instruction for s in steps] == ["Fry the chicken slowly.", "Boil the pasta."]
    assert [s.instruction_i18n for s in steps] == [{}, {"pl": "Boil the pasta."}]
    assert str(steps[1].id) == detail["data"]["steps"][0]["id"]


async def test_saved_recipe_comes_back_the_same(api):
    detail = await recipe(api, videos=[{"youtube_id": "dQw4w9WgXcQ", "title": "Video", "start_seconds": 5}])
    again = (await api.get(f"/recipes/{detail['id']}")).json()
    assert again["data"] == detail["data"]
    assert (await api.put(f"/recipes/{detail['id']}", json=detail["data"])).json()["data"] == detail["data"]
    # Saving without a change makes no new version: one from creating, one from filling it in.
    assert len((await api.get(f"/recipes/{detail['id']}/versions")).json()) == 2


async def test_going_back_to_an_earlier_version(api):
    detail = await recipe(api)
    await api.put(f"/recipes/{detail['id']}", json=changed(detail, title="Worse", steps=detail["data"]["steps"][:1]))
    versions = (await api.get(f"/recipes/{detail['id']}/versions")).json()
    assert [v["title"] for v in versions] == ["Worse", "Chicken pasta", "Chicken pasta"]
    back = (await api.post(f"/recipes/{detail['id']}/versions/{versions[1]['id']}/restore")).json()
    assert back["data"]["title"] == "Chicken pasta" and len(back["data"]["steps"]) == 2


async def test_wrong_lines_are_refused(api):
    detail = await recipe(api)
    line = detail["data"]["ingredients"][0]
    url = f"/recipes/{detail['id']}"
    assert "twice" in (await api.put(url, json=changed(detail, ingredients=[line, line]))).json()["detail"]
    assert "not on the list" in (await api.put(url, json=changed(detail, ingredients=[line]))).json()["detail"]
    assert (await api.put(url, json=changed(detail, skills=["flying"]))).status_code == 422
    assert (await api.put(url, json=changed(detail, title=" "))).status_code == 422
    assert (await api.get(url)).json()["data"] == detail["data"]


async def test_publishing_needs_all_checks(api):
    detail = await recipe(api, image_credit=None)
    url = f"/recipes/{detail['id']}"
    response = await api.post(f"{url}/publish")
    assert response.status_code == 422 and "credit" in response.json()["detail"]
    good = (await api.put(url, json=changed(detail, image_credit="Ann"))).json()
    assert all(c["ok"] for c in good["checks"])
    assert (await api.post(f"{url}/publish")).json()["status"] == "published"
    # A published recipe cannot be saved in a broken state.
    assert (await api.put(url, json=changed(good, description=""))).status_code == 422
    assert (await api.get(url)).json()["data"]["description"] == "Pasta with chicken."


async def test_unconfirmed_ingredient_blocks_publishing(api):
    detail = await recipe(api)
    pasta = next(i for i in (await api.get("/ingredients")).json() if i["name"] == "pasta")
    await api.put(f"/ingredients/{pasta['id']}", json={**pasta, "confirmed": False})
    response = await api.post(f"/recipes/{detail['id']}/publish")
    assert "Not confirmed: pasta" in response.json()["detail"]
    await api.post("/ingredients/confirm", json={"ids": [pasta["id"]]})
    assert (await api.post(f"/recipes/{detail['id']}/publish")).status_code == 200


async def test_changed_ingredient_updates_its_recipes(api):
    detail = await recipe(api)
    assert detail["calculated"]["kcal"] == 510 and detail["calculated"]["allergens"] == ["gluten"]
    pasta = next(i for i in (await api.get("/ingredients")).json() if i["name"] == "pasta")
    await api.put(f"/ingredients/{pasta['id']}", json={**pasta, "kcal": 400, "allergens": ["gluten", "eggs"]})
    row = (await api.get("/recipes")).json()["items"][0]
    assert row["kcal"] == 550
    assert (await api.get(f"/recipes/{detail['id']}")).json()["calculated"]["allergens"] == ["eggs", "gluten"]


async def test_a_name_belongs_to_one_ingredient(api):
    await ingredient(api, "spring onion", aliases=["Scallion"])
    response = await api.post("/ingredients", json={"name": "scallion"})
    assert response.status_code == 422 and "spring onion" in response.json()["detail"]


async def test_used_things_cannot_be_deleted(api):
    detail = await recipe(api)
    line = detail["data"]["ingredients"][0]["ingredient_id"]
    assert (await api.delete(f"/ingredients/{line}")).status_code == 422
    await api.post("/categories", json={"title": "Map", "nodes": [{"recipe_id": detail["id"], "title": "x", "x": 0, "y": 0}]})
    assert "Map" in (await api.delete(f"/recipes/{detail['id']}")).json()["detail"]


async def test_starting_list_never_changes_confirmed_ingredients(api, db):
    await ingredient(api, "butter", kcal=1)
    db.add(Ingredient(name="milk", name_i18n={"pl": "mleko"}))
    await db.commit()
    added = (await api.post("/ingredients/starting-list")).json()["added"]
    rows = {i["name"]: i for i in (await api.get("/ingredients")).json()}
    assert added == len(rows) - 1 and rows["butter"]["kcal"] == 1 and rows["milk"]["kcal"] == 61
    assert (await api.post("/ingredients/starting-list")).json()["added"] == 0
    assert (await api.post("/techniques/starting-list")).json()["added"] == len((await api.get("/techniques")).json())


async def test_recipe_list_filters(api):
    await recipe(api, "Slow", duration_minutes=90)
    await recipe(api, "Quick")
    names = lambda r: [i["title"] for i in r.json()["items"]]  # noqa: E731
    assert names(await api.get("/recipes?sort=duration_minutes&down=true")) == ["Slow", "Quick"]
    assert names(await api.get("/recipes?option=under_30")) == ["Quick"]
    assert names(await api.get("/recipes?search=SLO")) == ["Slow"]
    assert (await api.get("/recipes?search=%25")).json()["total"] == 0


async def test_photo_upload(api, tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "FOLDER", tmp_path)
    picture = io.BytesIO()
    Image.new("RGB", (3000, 1500), "green").save(picture, "JPEG")
    url = (await api.post("/photos", files={"file": ("a.jpg", picture.getvalue())})).json()["url"]
    with Image.open(tmp_path / url.removeprefix("/media/")) as saved:
        assert saved.size == (1600, 800)
    assert (await api.post("/photos", files={"file": ("a.jpg", b"not a photo")})).status_code == 422
