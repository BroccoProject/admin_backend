"""Finding dishes on the page lists of recipe sites, and choosing a balanced mix of them."""
import gzip

import httpx
import pytest
from sqlalchemy import select

from domain.recipes.catalogue import Dish, choose, dish_of, is_candidate, kind_of, new_dishes, preview
from domain.recipes.matching import Names
from helpers import ingredient, recipe
from infrastructure.database.connection import AsyncSessionLocal
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import ImportItem, Recipe
from services.pipeline.catalogue import CatalogueReader, site_name
from services.pipeline.pages import PageError, PageReader
from services.pipeline.pipeline import Pipeline
from test_pipeline import FakeAI, commons, html, kitchen, picture, run, work  # noqa: F401


def test_the_same_dish_has_the_same_key_on_every_site():
    keys = {dish_of(f"https://a.com/{slug}")[0] for slug in (
        "best-chicken-parmesan-recipe", "chicken-parmesan", "recipes/easy-chicken-parmesan-2/", "2024/03/crispy-chicken-parmesan.html")}
    assert keys == {"chicken parmesan"}
    assert dish_of("https://a.com/easy-spaghetti-with-garlic-and-oil-recipe/")[1] == "Spaghetti with garlic and oil"
    assert dish_of("Shrimp fried rice")[0] == dish_of("https://a.com/prawn-fried-rice")[0]
    assert dish_of("https://a.com/pasta/") is None and dish_of("https://a.com/") is None
    assert dish_of("https://a.com/shakshuka/") == ("shakshuka", "Shakshuka")


@pytest.mark.parametrize("slug, fits", [
    ("butter-chicken", True), ("chicken-in-cream-sauce", True), ("banana-bread", True), ("shepherds-pie", True), ("turkey-chili", True),
    ("bbq-sauce", False), ("turkey-gravy-recipe", False), ("hot-chocolate", False), ("holiday-gift-guide", False), ("how-to-cut-a-mango", False),
    ("christmas-cookies", False), ("instant-pot-beef-stew", False), ("homemade-taco-seasoning", False)])
def test_what_is_not_a_meal_is_left_out(slug, fits):
    assert is_candidate(f"https://a.com/{slug}/") is fits


def test_the_kind_of_a_dish():
    def kind(title, category="", protein=None):
        return kind_of({"title": title, "category": category, "protein": protein})

    assert [kind("Chocolate cake", "Dessert"), kind("Apple pie"), kind("Banana bread", "Breakfast")] == ["sweet"] * 3
    assert [kind("Pancakes", "Breakfast"), kind("Crab cakes", "Dinner"), kind("Shepherd's pie", "Main Course"), kind("Chilli", "", 30)] == ["meal"] * 4
    assert [kind("Garlic bread", "Side Dish"), kind("Guacamole", "Appetizer, Snack"), kind("Roasted carrots")] == ["other"] * 3
    assert [kind("Cucumber salad", "Salad, Side Dish", 1), kind("Cobb salad", "Salad", 30), kind("Tuna salad", "Lunch", 4)] == ["other", "meal", "meal"]


def test_a_page_tells_which_options_a_dish_probably_fits():
    page = {"title": "One Pan Garlic Chicken", "steps": ["Fry the chicken in a skillet.", "Serve from the skillet."], "minutes": 20, "servings": 2, "ratings": 12, "category": "Dinner",
            "kcal": 400, "protein": 40, "ingredients": ["2 chicken breasts", "1 tsp salt", "2 tbsp butter"]}
    found = preview(page, Names.build([]))
    assert found["options"] == ["under_20", "under_30", "few_ingredients", "one_pan", "high_protein"] and found["main"] == "chicken"
    salad = preview({**page, "title": "Bean salad", "steps": ["Mix."], "minutes": 45, "protein": 9, "ingredients": ["1 can beans"]}, Names.build([]))
    assert "meat_free" not in preview({**page, "title": "Air fryer steak", "ingredients": ["2 (8 oz) pieces, at room temperature"]}, Names.build([]))["options"]
    assert salad["options"] == ["few_ingredients", "no_cook", "meat_free"]


def dish(name, *options, sites=3, kind="meal", main=None, ratings=0):
    return Dish(dish_of(name)[0], name, sites, {"kind": kind, "options": list(options), "main": main, "ratings": ratings, "minutes": 20, "protein": 30})


def test_the_choice_fills_the_gaps_first():
    dishes = [dish("Beef stew", "high_protein", sites=5), dish("Tuna wraps", "no_cook"), dish("Pea soup", "meat_free"), dish("Beef stew pot", "high_protein")]
    chosen = choose(dishes, {"high_protein": 15}, 15, 2)
    assert {d.name for d in chosen} == {"Tuna wraps", "Pea soup"}
    wings, whole = dish("Air fryer chicken wings"), dish("Air fryer whole chicken")
    assert len(choose([wings, whole], {}, 15, 5)) == 2 and len(choose([dish("Chicken soup"), dish("Chicken noodle soup")], {}, 15, 5)) == 1
    # Never two that are almost the same dish.
    assert [d.name for d in choose(dishes, {}, 15, 10)].count("Beef stew") + [d.name for d in choose(dishes, {}, 15, 10)].count("Beef stew pot") == 1


def test_about_one_in_ten_is_sweet():
    names = ["Lemon", "Plum", "Fig", "Oat", "Pear", "Date", "Nut", "Mint", "Lime", "Kiwi", "Rye", "Honey"]
    dishes = [dish(f"{n} brownies", "something_sweet", "meat_free", "no_cook", sites=9, kind="sweet") for n in names] + [dish(f"{n} curry") for n in names]
    chosen = choose(dishes, {}, 15, 10)
    assert len(chosen) == 10 and sum(d.facts["kind"] == "sweet" for d in chosen) == 1
    assert not any(d.facts["kind"] == "sweet" for d in choose(dishes, {"something_sweet": 15}, 15, 10))


def test_dishes_we_have_and_side_dishes_are_not_offered():
    dishes = [dish("Chicken parmesan"), dish("Beef tacos", sites=6), dish("Garlic bread", kind="other"), dish("Pea soup")]
    assert [d.name for d in new_dishes(dishes, ["Easy Chicken Parmesan"])] == ["Beef tacos", "Pea soup"]


def test_names_and_links_of_sites():
    assert {site_name(t) for t in ("Pinch of Yum", "pinchofyum.com", "https://www.pinchofyum.com/soup", "PinchOfYum")} == {"pinchofyum.com"}
    assert site_name("Love & Lemons") == "loveandlemons.com"


SLUGS = ["chicken-rice-bake", "beef-tacos", "bbq-sauce", "gift-guide"]


def web(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, request.url.path
    if host == "commons.wikimedia.org":
        return httpx.Response(200, json={"query": {"pages": {"0": commons(0, "Chicken rice bake", "Own work")}}})
    if host == "img.com":
        return httpx.Response(200, content=picture())
    if path == "/robots.txt":
        closed = "/" if host == "closed.com" else "/private/"
        extra = "User-agent: anthropic-ai\nDisallow: /" if host == "noclaude.com" else ""
        return httpx.Response(200, text=f"User-agent: *\nDisallow: {closed}\nSitemap: https://{host}/sitemap_index.xml\n\n{extra}")
    if host == "nolist.com":
        return httpx.Response(404)
    if path == "/sitemap_index.xml":
        return httpx.Response(200, text="<sitemapindex>" + "".join(f"<loc>https://{host}/{n}</loc>" for n in ("post-sitemap.xml.gz", "category-sitemap.xml")))
    if path == "/post-sitemap.xml.gz":
        text = "<urlset>" + "".join(f"<url><loc><![CDATA[https://{host}/easy-{s}/]]></loc></url>" for s in SLUGS) + "<loc>https://elsewhere.com/beef-tacos</loc></urlset>"
        return httpx.Response(200, content=gzip.compress(text.encode()), headers={"content-type": "application/gzip"})
    if path == "/easy-beef-tacos/":
        return httpx.Response(404)
    if path == "/easy-chicken-rice-bake/":
        return httpx.Response(200, html=html("Chicken Rice Bake").replace('"@type": "Recipe"', '"@type": "Recipe", "recipeCategory": "Dinner"'))
    raise AssertionError(f"Nobody should open {request.url}")


async def read_everything() -> None:
    reader = CatalogueReader(AsyncSessionLocal, AsyncAdminSessionLocal, PageReader(httpx.MockTransport(web)))
    while await reader.next():
        pass


async def test_sites_become_a_list_of_dishes(kitchen):  # noqa: F811
    for name in ("a.com", "b.com", "https://www.c.com/x", "noclaude.com", "closed.com", "nolist.com"):
        assert (await kitchen.post("/sites", json={"site": name})).status_code == 200
    assert "already" in (await kitchen.post("/sites", json={"site": "a.com"})).json()["detail"]
    await read_everything()

    overview = (await kitchen.get("/sites")).json()
    assert {s["name"]: (s["status"], s["message"], s["pages"]) for s in overview["sites"]} == {
        "a.com": ("ready", None, 2), "b.com": ("ready", None, 2), "c.com": ("ready", None, 2),
        "noclaude.com": ("unusable", "The site does not allow Claude", 0), "closed.com": ("unusable", "The site does not allow automated reading", 0),
        "nolist.com": ("unusable", "The site has no page list that we can read", 0)}
    assert (overview["dishes"], overview["looked_at"], overview["to_look_at"]) == (2, 2, 2)

    found = (await kitchen.get("/sites/dishes?count=5")).json()
    assert [(d["name"], d["sites"], d["chosen"]) for d in found["dishes"]] == [("Chicken rice bake", 3, True)]  # The page about tacos does not work.
    assert (await kitchen.get("/sites/dishes?site=d.com")).json()["dishes"] == []

    await kitchen.delete("/sites/a.com")
    assert (await kitchen.get("/sites")).json()["dishes"] == 0


async def test_a_dish_from_the_saved_sites_needs_no_search(kitchen):  # noqa: F811
    for name in ("a.com", "b.com", "c.com"):
        await kitchen.post("/sites", json={"site": name})
    await read_everything()
    ai = FakeAI(links=AssertionError("There was a search"))
    started = await kitchen.post("/imports", json={"lines": ["Chicken rice bake"], "sites": ["b.com"]})
    await work(ai, web)
    result = (await kitchen.get(f"/imports/{started.json()['id']}")).json()
    assert result["items"][0]["state"] in ("ready", "check"), result["items"][0]["message"]
    assert result["items"][0]["log"][0]["text"] == "3 links on the saved sites"
    async with AsyncSessionLocal() as db:
        assert (await db.execute(select(Recipe.source_url).where(Recipe.title == "Chicken rice bake"))).scalar_one() == "https://b.com/easy-chicken-rice-bake/"
    assert (await kitchen.get("/sites/dishes")).json()["dishes"] == []  # We have it now.
    async with AsyncSessionLocal() as db:
        recipe_id = (await db.execute(select(Recipe.id).where(Recipe.title == "Chicken rice bake"))).scalar_one()
    assert (await kitchen.delete(f"/recipes/{recipe_id}")).status_code == 204
    assert [d["name"] for d in (await kitchen.get("/sites/dishes?count=5000")).json()["dishes"]] == ["Chicken rice bake"], "A deleted dish can be made again"


async def test_the_limit_of_a_site_is_a_hard_stop(kitchen):  # noqa: F811
    await kitchen.patch("/settings", json={"recipes_per_site": 1})
    for host in ("a.com", "b.com", "c.com"):
        await recipe(kitchen, f"Something from {host}", source_url=f"https://{host}/x")
    result = await run(kitchen, FakeAI())
    assert result["items"][0]["message"] == "All sites with this dish already have 1 recipes."
    result = await run(kitchen, FakeAI(), "https://a.com/recipe")
    assert result["items"][0]["message"] == "There are already 1 recipes from a.com, and 1 is the limit for one site."


async def test_a_whole_website_is_not_a_recipe_link(kitchen):  # noqa: F811
    for line in ("natashaskitchen.com", "https://www.natashaskitchen.com/"):
        assert "whole website" in (await kitchen.post("/imports", json={"lines": [line]})).json()["detail"]


async def test_claude_never_gets_pages_of_sites_that_block_it():
    with pytest.raises(PageError, match="does not allow Claude"):
        await PageReader(httpx.MockTransport(web)).read("https://noclaude.com/easy-chicken-rice-bake/")


async def test_pepper_can_be_a_vegetable_or_a_spice(kitchen):  # noqa: F811
    await ingredient(kitchen, "black pepper", food_group="spice", is_pantry=True, aliases=["pepper"])
    await ingredient(kitchen, "red pepper", food_group="vegetable", aliases=["bell pepper"])
    await ingredient(kitchen, "orange", food_group="fruit")
    await ingredient(kitchen, "kidney beans", food_group="pulse")
    await ingredient(kitchen, "kidney beans in chilli sauce", kcal=None, confirmed=False)  # From an earlier run, without values.
    pipeline = Pipeline(AsyncSessionLocal, AsyncAdminSessionLocal, None, None, None, None, None)

    class Nothing:
        foods = []

    async def ask(*_, **__):
        return Nothing
    pipeline._ask = ask

    def fact(name, quote, amount=1, unit="piece"):
        return {"name": name, "quote": quote, "amount": amount, "unit": unit}
    async with AsyncSessionLocal() as db:
        found, problems, _ = await pipeline._ingredients(db, {"ingredients": [
            fact("Pepper (red, yellow or orange)", "1 Pepper (red, yellow or orange)"), fact("pepper", "1 tsp pepper", 1, "tsp"), fact("pepper", "pepper to taste", None, None),
            fact("kidney beans in water", "400 g kidney beans in water"), fact("kidney beans in chilli sauce", "400 g kidney beans in chilli sauce", 400, "g")]})
    assert [i.name for i in found] == ["red pepper", "black pepper", "black pepper", "kidney beans", "kidney beans"]
    assert [p["text"] for p in problems] == ["The page says 'kidney beans in chilli sauce'. We used kidney beans"]


async def test_ingredients_are_confirmed_once_for_all_recipes(kitchen):  # noqa: F811
    question = {"key": "match: x", "check": "match", "text": "x", "solved": False, "alias": "long rice"}
    await run(kitchen, FakeAI())
    rice = next(i for i in (await kitchen.get("/ingredients")).json() if i["name"] == "white rice")
    async with AsyncAdminSessionLocal() as db:
        first = (await db.execute(select(ImportItem))).scalar_one()
        first.problems = [{**question, "ingredient_id": rice["id"]}]
        other = ImportItem(batch_id=first.batch_id, position=1, name="Other dish", status="review", results=first.results, problems=first.problems, recipe_id=first.recipe_id)
        db.add(other)
        await db.commit()
    rows = (await kitchen.get("/imports/review/ingredients")).json()
    assert [(r["name"], r["alias"], r["quotes"], r["recipes"]) for r in rows] == [("white rice", "long rice", ["1 cup rice"], ["Chicken rice bake", "Other dish"])]
    await kitchen.post(f"/imports/review/{rows[0]['item']}/solve", json={"key": rows[0]["key"]})
    assert (await kitchen.get("/imports/review/ingredients")).json() == []
    async with AsyncAdminSessionLocal() as db:
        assert all(p["solved"] for i in (await db.execute(select(ImportItem))).scalars() for p in i.problems)
