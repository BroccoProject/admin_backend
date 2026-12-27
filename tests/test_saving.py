"""Saving must not lose or damage data that belongs to someone else."""
import io
from uuid import uuid4

from PIL import Image
from sqlalchemy import select, text

from helpers import changed, ingredient, recipe
from infrastructure import storage
from infrastructure.database.models import Ingredient, RecipeStep, RecipeVersion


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
    # A skill is never missing: code fills it in.
    without = (await api.put(url, json=changed(good, skills=[]))).json()
    assert without["data"]["skills"] and without["status"] == "published" and all(c["ok"] for c in without["checks"])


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


async def test_many_recipes_are_deleted_together(api, admin_db):
    one, two, used, other = [(await recipe(api, title))["id"] for title in ("One", "Two", "Used", "Other")]
    await api.post(f"/recipes/{two}/publish")
    await api.post("/roadmaps", json={"title": "Map", "stages": [{"dishes": [used]}]})
    result = (await api.post("/recipes/delete", json={"ids": [one, two, used, str(uuid4())]})).json()  # The last one is already gone.
    assert result == {"deleted": 2, "kept": [{"title": "Used", "roadmaps": ["Map"]}]}
    assert [r["title"] for r in (await api.get("/recipes")).json()["items"]] == ["Other", "Used"]
    left = {str(i) for i in (await admin_db.execute(select(RecipeVersion.recipe_id))).scalars()}
    assert left == {used, other}, "Earlier versions are deleted too"
    assert (await api.post("/recipes/delete", json={"ids": []})).status_code == 422


async def test_used_things_cannot_be_deleted(api):
    detail = await recipe(api)
    line = detail["data"]["ingredients"][0]["ingredient_id"]
    assert (await api.delete(f"/ingredients/{line}")).status_code == 422
    await api.post("/roadmaps", json={"title": "Map", "stages": [{"dishes": [detail["id"]]}]})
    assert "Map" in (await api.delete(f"/recipes/{detail['id']}")).json()["detail"]


async def test_starting_list_never_changes_confirmed_ingredients(api, db):
    await ingredient(api, "butter", kcal=1)
    db.add(Ingredient(name="milk", name_i18n={"pl": "mleko"}))
    db.add(Ingredient(name="mixed berries", kcal=40, grams_per_ml=0.6, aliases=["blackberries", "berries"]))  # From an older list.
    db.add(Ingredient(name="chicken drumstick", kcal=160, protein_g=18, carbs_g=0, fat_g=9, aliases=["chicken legs", "drumsticks"]))
    db.add(Ingredient(name="brown mushrooms", kcal=1, aliases=[]))  # AI added it. The list knows it as another name of mushrooms.
    db.add(Ingredient(name="magic dust", kcal=1))  # AI added it, so a person has to look at its allergens.
    await db.commit()
    added = (await api.post("/ingredients/starting-list")).json()["added"]
    rows = {i["name"]: i for i in (await api.get("/ingredients")).json()}
    assert added == len(rows) - 2 and rows["butter"]["kcal"] == 1 and rows["milk"]["kcal"] == 61
    assert rows["butter"]["aliases"] == ["salted butter"] and rows["butter"]["confirmed"] and "whole milk" in rows["milk"]["aliases"]
    assert rows["mixed berries"]["aliases"] == ["berries", "frozen berries"] and rows["blackberries"]["kcal"] == 43
    assert rows["chicken drumstick"]["aliases"] == ["drumsticks"] and "chicken legs" in rows["chicken leg"]["aliases"]
    assert rows["crab stick"]["confirmed"] and rows["milk"]["confirmed"] and not rows["magic dust"]["confirmed"], "Nobody has to check our own list"
    assert (rows["brown mushrooms"]["kcal"], rows["brown mushrooms"]["confirmed"]) == (rows["mushrooms"]["kcal"], True)
    await api.put(f"/ingredients/{rows['butter']['id']}", json={**rows["butter"], "aliases": []})
    assert (await api.post("/ingredients/starting-list")).json()["added"] == 0
    assert next(i for i in (await api.get("/ingredients")).json() if i["name"] == "butter")["aliases"] == []  # Stays away.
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


async def test_a_recipe_opens_after_the_rules_changed(api, db):
    detail = await recipe(api)
    await db.execute(text("UPDATE recipes SET options = '{no_cook}', kcal = 1"))  # As older rules would have left it.
    await db.commit()
    again = await api.get(f"/recipes/{detail['id']}")
    assert again.status_code == 200 and again.json()["calculated"] == detail["calculated"]


async def test_an_ingredient_needs_a_group_and_code_marks_meat(api):
    fish = {"name": "herring", "kcal": 160, "protein_g": 18, "carbs_g": 0, "fat_g": 9}
    refused = await api.post("/ingredients", json={**fish, "confirmed": True})
    assert refused.status_code == 422 and "Choose a food group for herring" in refused.json()["detail"]
    new = (await api.post("/ingredients", json=fish)).json()["id"]
    refused = await api.post("/ingredients/confirm", json={"ids": [new]})
    assert refused.status_code == 422 and "herring has no food group yet" in refused.json()["detail"]
    assert (await api.put(f"/ingredients/{new}", json={**fish, "food_group": "fish", "contains_meat": False})).status_code == 200
    assert (await api.post("/ingredients/confirm", json={"ids": [new]})).status_code == 200
    row = (await api.get("/ingredients")).json()[0]
    assert row["contains_meat"] and row["confirmed"]


async def test_a_published_recipe_keeps_its_nutrition(api):
    detail = await recipe(api)
    pasta = next(i for i in (await api.get("/ingredients")).json() if i["name"] == "pasta")
    url = f"/ingredients/{pasta['id']}"
    assert (await api.put(url, json={**pasta, "kcal": None})).status_code == 200, "A draft can wait for its values"
    await api.put(url, json=pasta)
    assert (await api.post(f"/recipes/{detail['id']}/publish")).status_code == 200
    for change in ({"kcal": None}, {"confirmed": False}):
        refused = await api.put(url, json={**pasta, **change})
        assert refused.status_code == 422 and "Published recipes need the values of pasta: Chicken pasta" in refused.json()["detail"]
    kept = (await api.get(f"/recipes/{detail['id']}")).json()
    assert kept["calculated"]["kcal"] == 510 and all(c["ok"] for c in kept["checks"])
    assert (await api.put(url, json={**pasta, "kcal": 400})).status_code == 200, "Better values are welcome"
    assert (await api.get(f"/recipes/{detail['id']}")).json()["calculated"]["kcal"] == 550
