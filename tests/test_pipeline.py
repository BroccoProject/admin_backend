"""A whole run with a stand-in AI and stand-in websites: from a dish name to a published recipe."""
import io
import json

import httpx
import pytest
from PIL import Image

from domain.recipes.models import RecipeInput
from helpers import ingredient
from infrastructure.ai.base import AIBadAnswer, AILimitReached
from infrastructure.ai.service import TextAI
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from services.pipeline import checks, forms
from services.pipeline.pages import PageError, PageReader
from services.pipeline.photos import PhotoFinder, usable
from worker import Worker

INGREDIENTS = ["300 g chicken breast, diced", "1 cup rice", "2 tbsp olive oil", "1 tbsp olive oil, for the sauce", "Salt to taste"]
STEPS = ["Heat the oil and fry the chicken for 5 to 7 minutes until golden.", "Add the rice and bake at 400°F for 20 minutes.", "Season with salt and serve."]


def html(title: str, ingredients=INGREDIENTS, minutes=35) -> str:
    recipe = {"@context": "https://schema.org", "@type": "Recipe", "name": title, "recipeYield": "2 servings", "totalTime": f"PT{minutes}M",
              "recipeIngredient": ingredients, "recipeInstructions": [{"@type": "HowToStep", "text": s} for s in STEPS]}
    return f'<html><head><script type="application/ld+json">{json.dumps(recipe)}</script></head><body></body></html>'


def picture() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (900, 800), "green").save(out, "JPEG")
    return out.getvalue()


PAGES = {"a.com": "Chicken Rice Bake", "b.com": "The Best Chicken Rice Bake", "c.com": "Easy chicken and rice bake"}


def web(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    if host == "api.openverse.org":
        return httpx.Response(200, json={"results": [
            {"title": "Chicken rice bake", "url": "https://img.com/1.jpg", "foreign_landing_url": "https://img.com/1", "creator": "Ann", "source": "x",
             "license": "by", "license_version": "4.0", "width": 1200, "height": 900, "tags": []}]})
    if host == "commons.wikimedia.org":
        return httpx.Response(503)
    if host == "img.com":
        return httpx.Response(200, content=picture())
    if request.url.path == "/robots.txt":
        return httpx.Response(200, text="User-agent: *\nDisallow: /private/")
    if host == "refuses.com":
        return httpx.Response(403)
    return httpx.Response(200, html=html(PAGES[host])) if host in PAGES else httpx.Response(404)


def facts() -> dict:
    def step(quote, **more):
        return {"action": quote, "times": [], "temperatures": [], "other_numbers": [], "done_when": None, "quote": quote, **more}

    names = [("chicken breast", "300", "g"), ("rice", "1", "cup"), ("olive oil", "2", "tbsp"), ("olive oil", "1", "tbsp"), ("salt", None, None)]
    return {"servings": {"value": 2, "quote": "Portions: 2"}, "total_minutes": {"value": 35, "quote": "Total time: 35 minutes"},
            "ingredients": [{"name": n, "amount": a, "unit": u, "prep": None, "quote": q} for (n, a, u), q in zip(names, INGREDIENTS)],
            "steps": [step(STEPS[0], times=["5 to 7 minutes"], done_when="until golden"), step(STEPS[1], times=["20 minutes"], temperatures=["400°F"]), step(STEPS[2])]}


def cards() -> dict:
    return {"dish": "Chicken rice bake", "description": "A warm dinner from the oven.", "meal_type": "main", "skills": ["roasting"], "methods": ["one_pan", "no_cook"],
            "occasions": [], "cards": [
                {"title": "Brown the chicken", "text": "Warm the oil. Brown the chicken for {t1}.", "done_when": "The chicken is golden.", "from_steps": [1], "ingredients": [1, 3]},
                {"title": "Bake it", "text": "Stir in the rice and the rest of the oil. Bake the chicken at {c1} for {t2}.", "done_when": "It looks nice.", "from_steps": [2], "ingredients": [2, 4]},
                {"title": "Season", "text": "Add salt until you like it.", "done_when": None, "from_steps": [3], "ingredients": [5]}]}


class FakeAI:
    key, model = "fake", "fake-1"

    def __init__(self, **answers):
        self.prompts = []
        self.answers = {"links": {"links": [{"url": f"https://{h}/recipe", "dish": "x"} for h in [*PAGES, "refuses.com"]]}, "servings": facts(), "dish": cards(),
                        "differences": {"differences": []}, "foods": {"foods": []}, "names": {"names": []}} | answers

    async def answer(self, question, timeout):
        self.prompts.append(question.prompt)
        answer = next(a for field, a in self.answers.items() if field in question.schema["properties"])
        answer = answer.pop(0) if isinstance(answer, list) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
async def kitchen(api):
    await ingredient(api, "chicken breast", food_group="poultry", contains_meat=True, protein_g=23, kcal=110)
    await ingredient(api, "white rice", food_group="grain", aliases=["rice"], grams_per_ml=0.8, kcal=360, protein_g=7)
    await ingredient(api, "olive oil", food_group="fat", is_pantry=True, grams_per_ml=0.92, kcal=880, protein_g=0)
    await ingredient(api, "salt", food_group="spice", is_pantry=True, kcal=0, protein_g=0)
    return api


async def work(ai: FakeAI, transport=web) -> None:
    async def text_ai(key=None):
        return TextAI(ai, AsyncAdminSessionLocal)

    transport = httpx.MockTransport(transport)
    worker = Worker(PageReader(transport), PhotoFinder(transport), text_ai)
    while item := await worker.take():
        await worker.work(item)


async def run(api, ai, *lines, transport=web) -> dict:
    started = await api.post("/imports", json={"lines": lines or ["Chicken rice bake"]})
    assert started.status_code == 200, started.text
    await work(ai, transport)
    return (await api.get(f"/imports/{started.json()['id']}")).json()


async def test_from_a_name_to_a_published_recipe(kitchen):
    result = await run(kitchen, FakeAI())
    item = result["items"][0]
    assert item["state"] == "ready", (item["message"], item["log"], (await kitchen.get(f"/imports/review/{item['id']}")).json())
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    data, first, second = detail["recipe"]["data"], *detail["cards"][:2]

    assert [(i["amount"], i["unit"]) for i in data["ingredients"]] == [(300, "g"), (190, "g"), (3, "tbsp"), (None, None)]
    assert first["instruction"] == "Warm the oil. Brown the chicken for 5–7 minutes." and first["duration_seconds"] == 300
    assert first["done_when"] == "The chicken is golden." and first["done_from"] == "page"
    # AI made this cue up, so it is gone. The safe temperature comes from our table.
    assert second["done_when"].startswith("The thickest part has reached 74") and second["done_from"] == "safety table"
    assert "200 °C" in second["instruction"] and second["quotes"] == [STEPS[1]]
    assert data["methods"] == ["one_pan"], "It is baked, so it is not a no cook dish"
    assert data["image_url"].startswith("/media/") and data["image_license"] == "CC BY 4.0"
    assert detail["base"]["site"] in PAGES and len(detail["others"]) == 2

    assert (await kitchen.post("/imports/review/publish", json={"ids": [item["id"]]})).status_code == 200
    assert (await kitchen.get("/imports/review")).json() == []
    assert (await kitchen.get("/imports/trust")).json() == {"published": 1, "changed": 0}


async def test_a_dish_that_too_few_sites_have_is_refused(kitchen):
    ai = FakeAI(links=[{"links": [{"url": "https://a.com/x", "dish": "x"}]}, {"links": [{"url": "https://nowhere.com/x", "dish": "x"}]}])
    item = (await run(kitchen, ai))["items"][0]
    assert item["state"] == "failed" and "Not confirmed as a real dish" in item["message"]
    assert "Do not use these websites: a.com" in ai.prompts[1]


async def test_another_dish_with_the_same_name_does_not_count(kitchen):
    other = html("Chicken rice bake", ["200 g tofu", "3 carrots", "2 potatoes", "1 leek"])
    item = (await run(kitchen, FakeAI(), transport=lambda r: httpx.Response(200, html=other) if r.url.host == "c.com" and r.url.path != "/robots.txt" else web(r)))["items"][0]
    assert item["state"] == "failed" and "Only 2 of 3" in item["message"]


async def test_dishes_we_have_are_skipped(kitchen):
    await run(kitchen, FakeAI())
    item = (await run(kitchen, FakeAI(), "easy chicken rice bakes"))["items"][0]
    assert item["state"] == "skipped" and item["message"] == "Already in the library: Chicken rice bake"
    await kitchen.post(f"/imports/items/{item['id']}/again")
    await work(FakeAI())
    assert len((await kitchen.get("/imports/review")).json()) == 2


async def test_wrong_facts_are_asked_again_and_then_shown(kitchen):
    wrong = facts()
    wrong["ingredients"][0]["amount"] = "500"
    wrong["steps"][1]["quote"] = "Bake until done."
    ai = FakeAI(servings=[wrong, wrong])
    item = (await run(kitchen, ai))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    texts = " ".join(p["text"] for p in detail["problems"])
    assert item["state"] == "check" and "500 g chicken breast" in texts and "Bake until done" in texts
    assert detail["recipe"]["data"]["ingredients"][0]["amount"] == 300, "The amount always comes from the page"
    refused = await kitchen.post("/imports/review/publish", json={"ids": [item["id"]]})
    assert refused.status_code == 422
    for p in detail["problems"]:
        detail = (await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": p["key"]})).json()
    assert all(p["solved"] for p in detail["problems"])


async def test_new_ingredients_wait_for_a_person(kitchen):
    changed = facts()
    changed["ingredients"][0]["name"] = "poussin"
    changed["ingredients"][1]["name"] = "long rice thing"
    white_rice = [i["name"] for i in (await kitchen.get("/ingredients")).json()].index("white rice") + 1
    foods = {"foods": [{"name": "poussin", "same_as": None, "food_entry": 1, "food_group": "poultry", "contains_meat": True, "allergens": []},
                       {"name": "long rice thing", "same_as": white_rice, "food_entry": None, "food_group": "grain", "contains_meat": False, "allergens": []}]}

    def other_names(request):
        page = html("Chicken rice bake", ["300 g poussin, diced", "1 cup long rice thing", *INGREDIENTS[2:]])
        return httpx.Response(200, html=page) if request.url.host in PAGES and request.url.path != "/robots.txt" else web(request)

    for line, name in zip(changed["ingredients"], ("300 g poussin, diced", "1 cup long rice thing")):
        line["quote"] = name
    item = (await run(kitchen, FakeAI(servings=changed, foods=foods), transport=other_names))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert [p["text"] for p in detail["problems"]] == ["The page says 'long rice thing'. We used white rice"]
    assert "Not confirmed: poussin" in [c["problem"] for c in detail["checks"]]
    await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": detail["problems"][0]["key"]})
    rice = next(i for i in (await kitchen.get("/ingredients")).json() if i["name"] == "white rice")
    assert "long rice thing" in rice["aliases"]


async def test_a_change_by_ai_gets_the_facts_and_keeps_other_edits(kitchen):
    item = (await run(kitchen, FakeAI()))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    edited = {**detail["recipe"]["data"], "description": "My own words."}
    await kitchen.put(f"/recipes/{detail['recipe']['id']}", json=edited)
    assert (await kitchen.post(f"/imports/review/{item['id']}/change", json={"wish": "Shorter titles"})).status_code == 204
    new = cards()
    new["cards"][0]["title"] = "Brown it"
    ai = FakeAI(dish=new)
    await work(ai)
    prompt = next(p for p in ai.prompts if "Shorter titles" in p)
    assert STEPS[0] in prompt and "Brown the chicken" in prompt, "AI needs the source and its last cards, not only the wish"
    after = (await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["data"]
    assert after["steps"][0]["title"] == "Brown it" and after["description"] == "My own words."


async def test_a_reached_limit_waits_and_continues_at_the_same_step(kitchen):
    ai = FakeAI(servings=[AILimitReached("limit"), facts()])
    result = await run(kitchen, ai)
    assert result["items"][0]["state"] == "waiting" and "Trying again at" in result["items"][0]["message"]
    asked = len(ai.prompts)
    await work(ai)
    assert (await kitchen.get(f"/imports/{result['id']}")).json()["items"][0]["state"] == "ready"
    assert len(ai.prompts) - asked == 3, "Finding pages is not done again"


async def test_one_broken_dish_does_not_stop_the_others(kitchen):
    result = await run(kitchen, FakeAI(servings=[AIBadAnswer("no")] * 3 + [facts()]), "Chicken rice bake", "Baked chicken rice")
    assert {i["state"] for i in result["items"]} == {"failed", "ready"} or {i["state"] for i in result["items"]} == {"failed", "check"}


async def test_daily_limit(kitchen):
    await kitchen.patch("/settings", json={"recipes_per_day": 1})
    result = await run(kitchen, FakeAI(), "Chicken rice bake", "Rice bake with chicken and cheese")
    assert [i["state"] for i in result["items"]] == ["ready", "waiting"]


async def test_pages_that_refuse_and_private_addresses():
    reader = PageReader(httpx.MockTransport(web))
    with pytest.raises(PageError, match="refused"):
        await reader.read("https://refuses.com/x")
    with pytest.raises(PageError, match="does not allow"):
        await reader.read("https://a.com/private/x")
    for url in ("http://127.0.0.1:8000/api", "http://localhost/x", "file:///C:/x", "http://192.168.0.1/"):
        with pytest.raises(PageError):
            await PageReader().read(url)


def test_card_mistakes_are_found():
    clean = checks.clean_facts(forms.Facts.model_validate(facts()), {"servings": 2, "minutes": 35})
    bad = cards()
    bad["cards"][0]["text"] = "Heat the oil and fry the chicken for 5 to 7 minutes until it is golden."
    bad["cards"][2] |= {"from_steps": [], "ingredients": []}
    texts = " | ".join(p["text"] for p in checks.card_problems(forms.CardsDraft.model_validate(bad), clean))
    for expected in ("Card 1 has a typed number: 5", "Card 1 copies the page", "No card has {t1}", "No card uses ingredient 5 (salt)", "Step 3 of the page is on no card"):
        assert expected in texts
    assert checks.card_problems(forms.CardsDraft.model_validate(cards()), clean) == []


def test_left_out_times_and_lines_are_found():
    given = facts()
    given["steps"][1]["temperatures"] = []
    given["ingredients"].pop(1)
    page = {"ingredients": INGREDIENTS, "steps": STEPS}
    texts = " | ".join(p["text"] for p in checks.fact_problems(forms.Facts.model_validate(given), "\n".join(INGREDIENTS + STEPS), page))
    assert "a time or temperature with 400 was left out" in texts and "left out: '1 cup rice'" in texts


def test_list_marks_are_not_part_of_a_quote():
    assert [checks.without_marks(q) for q in ("- 1 lb steak", "1. Heat the oil", "▢ ½ cup milk", "1.5 kg flour", "(400 g) beans")] == [
        "1 lb steak", "Heat the oil", "½ cup milk", "1.5 kg flour", "(400 g) beans"]


def test_photo_licences():
    photo = {"title": "Shakshuka", "url": "u", "page": "p", "side": 900, "words": "Shakshuka in a pan", "license": "CC BY-SA 4.0"}
    assert usable(photo, "Shakshuka")
    assert not usable({**photo, "license": "CC BY-NC 2.0"}, "Shakshuka") and not usable({**photo, "license": "Fair use"}, "Shakshuka")
    assert not usable({**photo, "words": "Horse carriage"}, "Shakshuka") and not usable({**photo, "side": 300}, "Shakshuka")
    assert RecipeInput(title="x").image_url is None
