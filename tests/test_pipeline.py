"""A whole run with a stand-in AI and stand-in websites: from a dish name to a published recipe."""
import io
import json
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from domain.recipes.models import RecipeInput
from helpers import ingredient
from infrastructure.ai.base import AIBadAnswer, AILimitReached
from infrastructure.ai.service import TextAI
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import Ingredient
from services.pipeline import checks, forms
from services.pipeline.pages import PageError, PageReader
from services.pipeline.photos import PhotoFinder, certain, other_spelling, shows
from services.pipeline.pipeline import Pipeline
from services.recipes.videos import VideoFinder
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


def commons(index: int, title: str, credit: str, *categories: str) -> dict:
    meta = {"LicenseShortName": "CC BY 4.0", "Artist": "<b>Ann</b>", "Credit": f"<span>{credit}</span>"}
    return {"index": index, "title": f"File:{title}.jpg", "categories": [{"title": f"Category:{c}"} for c in categories], "imageinfo": [{
        "thumburl": f"https://img.com/{index}.jpg", "descriptionurl": f"https://img.com/{index}", "width": 1200, "height": 900, "mime": "image/jpeg",
        "extmetadata": {key: {"value": value} for key, value in meta.items()}}]}


VIDEOS = {"aaaaaaaaaaa": ("Chicken Rice Bake | easy", "Ann Cooks"), "bbbbbbbbbbb": ("My new cookbook", "Ann Cooks"),
          "ccccccccccc": ("How to make a chicken rice bake", "Ben"), "ddddddddddd": ("12 easy chicken rice bake recipes", "Ben")}


def web(request: httpx.Request) -> httpx.Response:
    host = request.url.host
    if host == "commons.wikimedia.org":
        return httpx.Response(200, json={"query": {"pages": {str(n): commons(n, *photo) for n, photo in enumerate([
            ("Chicken rice bake with bread", "Own work"), ("Chicken rice bake", "Own work"), ("Chicken rice bake 2", "https://unsplash.com/x", "Images from Unsplash (review needed)"),
            ("Chicken soup", "Own work")])}}})
    if host == "www.youtube.com":
        video = VIDEOS.get(request.url.params["url"][-11:])
        return httpx.Response(200, json={"title": video[0], "author_name": video[1], "thumbnail_url": "https://i.ytimg.com/x.jpg"}) if video else httpx.Response(404)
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
                        "differences": {"differences": []}, "foods": {"foods": []}, "names": {"names": []}, "good": {"good": [2]},
                        "named": {"named": []}, "lines": {"lines": []}, "videos": {"videos": []}} | answers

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
    worker = Worker(PageReader(transport), PhotoFinder(transport), text_ai, VideoFinder(transport))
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
    assert second["done_when"] == "Check the chicken breast: 74 °C in the largest piece, with no pink left." and second["done_from"] == "safety table"
    assert "200 °C" in second["instruction"] and second["quotes"] == [STEPS[1]]
    assert data["methods"] == ["one_pan"], "It is baked, so it is not a no cook dish"
    assert data["image_url"].startswith("/media/") and data["image_license"] == "CC BY 4.0"
    assert data["image_source_url"] == "https://img.com/1", "AI saw that the second photo shows the dish"
    assert [p["page"] for p in detail["photos"]] == ["https://img.com/1", "https://img.com/0"], "Only photos that we may certainly use"
    assert detail["base"]["site"] in PAGES and len(detail["others"]) == 2

    assert (await kitchen.post("/imports/review/publish", json={"ids": [item["id"]]})).status_code == 200
    assert (await kitchen.get("/imports/review")).json() == []
    assert (await kitchen.get("/imports/trust")).json() == {"published": 1, "changed": 0}


async def test_pasted_text_never_opens_its_link(kitchen):
    """People paste because the site refuses the panel."""
    opened = []

    def watched(request):
        opened.append(request.url.host)
        return web(request)
    text = "\n".join(["Serves 2. Ready in 40 minutes.", *INGREDIENTS, *STEPS])
    started = await kitchen.post("/imports/paste", json={"name": "Chicken rice bake", "text": text, "link": "https://refuses.com/my-recipe"})
    ai = FakeAI(links={"links": [{"url": f"https://{h}/recipe", "dish": "x"} for h in PAGES]})
    await work(ai, watched)
    item = (await kitchen.get(f"/imports/{started.json()['id']}")).json()["items"][0]
    assert item["state"] in ("ready", "check"), item["message"]
    assert "refuses.com" not in opened and "Do not use these websites: refuses.com" in ai.prompts[0]
    assert (await kitchen.get(f"/imports/review/{item['id']}")).json()["base"]["url"] == "https://refuses.com/my-recipe"


async def test_a_dish_that_too_few_sites_have_is_refused(kitchen):
    ai = FakeAI(links=[{"links": [{"url": "https://a.com/x", "dish": "x"}]}, {"links": [{"url": "https://nowhere.com/x", "dish": "x"}]}])
    item = (await run(kitchen, ai))["items"][0]
    assert item["state"] == "failed" and "Not confirmed as a real dish" in item["message"]
    assert "Do not use these websites: a.com" in ai.prompts[1]


@pytest.mark.parametrize("wrong, asked", [
    ({"line": 2, "kind": "wrong weight", "eaten_grams": 20, "why": "A cup of rice is less."}, 1),
    ({"line": 4, "kind": "wrong weight", "eaten_grams": 1, "why": "Salt has no energy, so it can't be the reason."}, 0),
    ({"line": 9, "kind": "wrong weight", "eaten_grams": 1, "why": "There is no such line."}, 0), (None, 0)])
async def test_nutrition_is_compared_with_the_page(kitchen, wrong, asked):
    def pages(kcal):
        return lambda r: httpx.Response(200, html=html(PAGES[r.url.host]).replace('"recipeYield"', f'"nutrition": {{"calories": "{kcal} kcal", "proteinContent": "38 g"}}, "recipeYield"')) \
            if r.url.host in PAGES and r.url.path == "/recipe" else web(r)

    ai = FakeAI(wrong={"wrong": [wrong] if wrong else []})
    item = (await run(kitchen, ai, transport=pages(330)))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    found = [p["text"] for p in detail["problems"] if p["key"].startswith("nutrition")]
    assert len(found) == asked and all("1 cup rice" in text and "the page says 330 and 38 g" in text for text in found)
    assert (detail["base"]["kcal"], detail["base"]["protein"]) == (330, 38) and sum("The page says 330 kcal" in p for p in ai.prompts) == 1


async def test_close_nutrition_costs_no_ai(kitchen):
    page = lambda r: httpx.Response(200, html=html(PAGES[r.url.host]).replace('"recipeYield"', '"nutrition": {"calories": "650 kcal", "proteinContent": "38 g"}, "recipeYield"')) \
        if r.url.host in PAGES and r.url.path == "/recipe" else web(r)  # noqa: E731
    ai = FakeAI()
    assert (await run(kitchen, ai, transport=page))["items"][0]["state"] == "ready" and not any("The page says" in p for p in ai.prompts)


async def test_a_page_with_many_versions_in_one_list_is_not_the_base(kitchen):
    """Overnight oats: the oats, and then the toppings of six other versions."""
    many = [*INGREDIENTS, *(f"{n} cups chicken stock number {n}" for n in range(1, 9))]

    def versions(request):
        return httpx.Response(200, html=html(PAGES["a.com"], many)) if request.url.host == "a.com" and request.url.path == "/recipe" else web(request)
    await run(kitchen, FakeAI(), transport=versions)
    item = (await kitchen.get("/imports/review")).json()[0]
    assert (await kitchen.get(f"/imports/review/{item['id']}")).json()["base"]["site"] != "a.com"
    await kitchen.post("/recipes/delete", json={"ids": [(await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["id"]]})
    started = await kitchen.post("/imports", json={"lines": ["Chicken rice bake"], "sites": ["a.com"]})
    await work(FakeAI(), versions)
    only = (await kitchen.get(f"/imports/{started.json()['id']}")).json()["items"][0]
    assert only["state"] == "failed" and "several versions" in only["message"], "Also when it is the only page of the chosen sites"


async def test_how_long_food_keeps_is_not_a_timer(kitchen):
    keeps = f"{STEPS[2]} Store it for up to 3 days."
    given, made = facts(), cards() | {"skills": []}
    given["steps"][2] |= {"quote": keeps, "times": ["3 days"]}
    made["cards"][2]["text"] = "Add salt until you like it. It keeps for {t3}."
    item = (await run(kitchen, FakeAI(servings=given, dish=made), transport=lambda r: httpx.Response(200, html=html(PAGES[r.url.host]).replace(STEPS[2], keeps))
                      if r.url.host in PAGES and r.url.path == "/recipe" else web(r)))["items"][0]
    assert item["state"] == "ready", item["message"]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert "3 days" in detail["cards"][2]["instruction"] and detail["cards"][2]["duration_seconds"] is None
    assert detail["recipe"]["data"]["skills"], "AI named none, so code did"


def pages_with(ingredients=INGREDIENTS, last=STEPS[2], extra=""):
    def answer(request):
        page = html("Chicken rice bake", ingredients).replace(STEPS[2], last).replace("<body>", f"<body>{extra}")
        return httpx.Response(200, html=page) if request.url.host in PAGES and request.url.path == "/recipe" else web(request)
    return answer


def facts_with(quote: str, name: str, amount=None, unit=None) -> dict:
    """The salt line becomes another one."""
    changed = facts()
    changed["ingredients"][4] = {"name": name, "amount": amount, "unit": unit, "prep": None, "quote": quote}
    return changed


def estimate(grams, counted=False, line=4, **values) -> dict:
    return {"lines": {"lines": [{"line": line, "grams": grams, "counted": counted, "kcal": 155, "protein_g": 13, "carbs_g": 1, "fat_g": 11, **values}]}}


@pytest.mark.parametrize("quote, name, amount, unit, answer, line, note, question", [
    ("1 large scoop feta", "feta", "1", "large scoop", estimate(68), (70, "g"), "1 large scoop", "The page says '1 large scoop feta'. We estimated 70 g"),
    ("½ recipe homemade feta", "feta", "½", "recipe", estimate(121), (120, "g"), None, "The page says '½ recipe homemade feta'. We estimated 120 g"),
    ("12 feta", "feta", "12", None, estimate(96, True), (12, "piece"), None, "'12 feta': we estimated that one weighs 8 g"),
    ("feta", "feta", None, None, estimate(98), (100, "g"), None, "The page does not say how much feta it needs. We estimated 100 g"),
    ("avocado", "avocado", None, None, estimate(160), (1, "piece"), None, "The page does not say how much avocado it needs. We estimated 1 piece (150 g)"),
    ("note: feta is nice too", "feta", None, None, estimate(0), (None, None), "optional", "'note: feta is nice too' looks like a note. We made feta optional and count nothing for it"),
])
async def test_what_the_page_leaves_open_is_estimated(kitchen, quote, name, amount, unit, answer, line, note, question):
    await ingredient(kitchen, "feta", food_group="dairy", kcal=265, protein_g=14, grams_per_piece=None)
    await ingredient(kitchen, "avocado", food_group="fruit", kcal=160, protein_g=2, grams_per_piece=150)
    ai = FakeAI(servings=facts_with(quote, name, amount, unit), **answer)
    item = (await run(kitchen, ai, transport=pages_with([*INGREDIENTS[:4], quote])))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert [p["text"] for p in detail["problems"]] == [question] and item["state"] == "check"
    made = detail["recipe"]["data"]["ingredients"][3]
    assert (made["amount"], made["unit"], made["prep_note"]) == (*line, note)
    assert detail["recipe"]["calculated"]["kcal"], "It can be calculated right away"
    after = (await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": detail["problems"][0]["key"]})).json()
    assert all(p["solved"] for p in after["problems"]) and all(c["ok"] for c in after["recipe"]["checks"])


@pytest.mark.parametrize("kcal, amount", [(590, None), (900, 200), (None, 200)])
async def test_a_topping_that_the_page_does_not_count_is_only_served(kitchen, kcal, amount):
    await ingredient(kitchen, "feta", food_group="dairy", kcal=265, protein_g=14, grams_per_piece=None)
    given = pages_with([*INGREDIENTS[:4], "feta"])

    def page(request):
        answer = given(request)
        return httpx.Response(200, html=answer.text.replace('"recipeYield"', f'"nutrition": {{"calories": "{kcal} kcal"}}, "recipeYield"')) \
            if kcal and request.url.host in PAGES and request.url.path == "/recipe" else answer
    item = (await run(kitchen, FakeAI(servings=facts_with("feta", "feta"), **estimate(200)), transport=page))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    feta = detail["recipe"]["data"]["ingredients"][3]
    assert (feta["amount"], feta["prep_note"], len(detail["problems"])) == ((None, "to serve", 0) if amount is None else (200, None, 1)), detail["recipe"]["calculated"]


async def test_changing_an_estimate_answers_it(kitchen):
    await ingredient(kitchen, "feta", food_group="dairy", kcal=265, protein_g=14, grams_per_piece=None)
    item = (await run(kitchen, FakeAI(servings=facts_with("feta", "feta"), **estimate(98)), transport=pages_with([*INGREDIENTS[:4], "feta"])))["items"][0]
    data = (await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]
    for change, solved in (({"description": "Other words."}, False), ({"ingredients": [{**i, "amount": 60} if i["unit"] == "g" and i["amount"] == 100 else i for i in data["data"]["ingredients"]]}, True)):
        saved = await kitchen.put(f"/recipes/{data['id']}", json={**data["data"], **change})
        assert saved.status_code == 200, saved.text
        assert (await kitchen.get(f"/imports/review/{item['id']}")).json()["problems"][0]["solved"] is solved


@pytest.mark.parametrize("values, known", [({}, True), ({"kcal": 900}, False)])
async def test_unknown_food_gets_estimated_values(kitchen, values, known):
    quote = "2 tbsp grillkrydda (or all spice)"
    foods = {"foods": [{"name": "grillkrydda (or all spice)", "same_as": None, "food_entry": None, "food_group": "condiment", "contains_meat": False, "allergens": []}]}
    ai = FakeAI(servings=facts_with(quote, "grillkrydda (or all spice)", "2", "tbsp"), foods=foods, **estimate(30, **values))
    item = (await run(kitchen, ai, transport=pages_with([*INGREDIENTS[:4], quote])))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    failed = [c["problem"] for c in detail["recipe"]["checks"] if not c["ok"]]
    assert detail["problems"] == [] and detail["recipe"]["data"]["ingredients"][3]["unit"] == "tbsp", "The page says how much it is"
    if known:
        assert failed == ["Not confirmed: grillkrydda (155 kcal and 13 g protein in 100 g)"] and detail["ingredients"][3]["matched_to"] == "Estimated by AI"
    else:
        assert "grillkrydda has no nutrition values" in failed, "900 kcal do not fit 13 g protein, 1 g carbs and 11 g fat"


@pytest.mark.parametrize("answer, added, question", [
    ({"kind": "on the list", "line": 2, "grams": None}, None, None), ({"kind": "made here", "line": None, "grams": None}, None, None),
    ({"kind": "only an idea", "line": None, "grams": None}, None, None),
    ({"kind": "missing", "line": None, "grams": 95}, (95, "g"), "The steps use lettuce, but the page's list does not have it. We added 95 g"),
    ({"kind": "on the list", "line": 40, "grams": None}, None, "The steps name something that is not on the ingredient list: lettuce"),
    ({"kind": "missing", "line": None, "grams": None}, None, "The steps name something that is not on the ingredient list: lettuce")])
async def test_food_that_only_the_steps_name(kitchen, answer, added, question):
    await ingredient(kitchen, "lettuce", food_group="vegetable", kcal=15, protein_g=1, grams_per_piece=None)
    last = "Put the lettuce on top."
    given = facts()
    given["steps"][2] = {**given["steps"][2], "action": last, "quote": last}
    ai = FakeAI(servings=given, named={"named": [{"number": 1, **answer}]})
    item = (await run(kitchen, ai, transport=pages_with(last=last)))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert [p["text"] for p in detail["problems"]] == ([question] if question else [])
    assert [(i["amount"], i["unit"]) for i in detail["recipe"]["data"]["ingredients"][4:]] == ([added] if added else [])
    assert sum("Foods to explain:\n1. 'lettuce' in 'Put the lettuce on top.'" in p for p in ai.prompts) == 1


async def test_videos_come_from_the_pages_or_from_a_search(kitchen):
    shown = '<iframe src="https://www.youtube.com/embed/bbbbbbbbbbb"></iframe><script>{"embedUrl":"https:\\/\\/www.youtube.com\\/embed\\/aaaaaaaaaaa?x=1"}</script>'
    ai = FakeAI()
    item = (await run(kitchen, ai, transport=pages_with(extra=shown)))["items"][0]
    videos = (await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["data"]["videos"]
    assert [(v["youtube_id"], v["title"], v["channel"]) for v in videos] == [("aaaaaaaaaaa", "Chicken Rice Bake | easy", "Ann Cooks")]
    assert not any("YouTube" in p for p in ai.prompts), "A search is only needed when no page has a video"

    await kitchen.post("/recipes/delete", json={"ids": [(await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["id"]]})
    links = ["https://youtu.be/zzzzzzzzzzz", "https://www.youtube.com/watch?v=ddddddddddd", "https://vimeo.com/1", "https://www.youtube.com/watch?v=ccccccccccc"]
    ai = FakeAI(videos={"videos": [{"url": link, "title": "Chicken rice bake"} for link in links]})
    item = (await run(kitchen, ai))["items"][0]
    videos = (await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["data"]["videos"]
    assert [v["youtube_id"] for v in videos] == ["ccccccccccc"], "The others do not exist, are a collection, or are not on YouTube"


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
    assert detail["problems"] == [], "The same kind of food with the same allergens is no reason to ask"
    assert any(c["problem"].startswith("Not confirmed: poussin (") for c in detail["checks"]), "With the values, so nobody has to look them up"

    async def names() -> list[str]:
        return next(i for i in (await kitchen.get("/ingredients")).json() if i["name"] == "white rice")["aliases"]
    assert "long rice thing" not in await names()
    await kitchen.post("/ingredients/confirm", json={"ids": [i["id"] for i in detail["ingredients"]]})
    assert (await kitchen.post("/imports/review/publish", json={"ids": [item["id"]]})).status_code == 200
    assert "long rice thing" in await names(), "The next page with this name needs no AI"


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
    assert len(ai.prompts) - asked == 5, "Facts, cards, comparing, the photo and the videos. Finding pages is not done again"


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


def test_only_photos_that_we_may_certainly_use():
    photo = {"title": "Turkey chilli in a bowl", "url": "u", "page": "p", "side": 900, "kind": "image/jpeg", "license": "CC BY-SA 4.0", "origin": "Own work", "marks": []}
    assert certain(photo)
    assert not certain({**photo, "license": "CC BY-NC 2.0"}) and not certain({**photo, "license": "Fair use"})
    flickr = {**photo, "origin": "https://flickr.com/x"}
    assert not certain(flickr) and certain({**flickr, "marks": ["Flickr images reviewed by FlickreviewR 2"]})
    assert not certain({**flickr, "marks": ["Images from Unsplash", "Images from Unsplash (review needed)"]})
    assert certain({**photo, "marks": ["Files with coordinates missing SDC location of creation"]})
    assert not certain({**photo, "marks": ["Deletion requests/2026"]})

    assert shows(photo, "Turkey chili") and not shows({**photo, "title": "Turkish Bread with Chilli Sauce"}, "Turkey chilli")
    assert not shows({**photo, "side": 300}, "Turkey chilli") and not shows({**photo, "title": "Turkey chilli ingredients"}, "Turkey chilli")
    assert shows({**photo, "title": "Salmon on a plate"}, "Air fryer salmon") and not shows({**photo, "kind": "application/pdf"}, "Turkey chilli")
    assert other_spelling("Turkey chilli") == "Turkey chili" and other_spelling("Garlic Prawns") == "Garlic shrimp" and other_spelling("Greek salad") == "Greek salad"
    assert RecipeInput(title="x").image_url is None


def test_page_weights_and_unsafe_temperatures():
    """From a real recipe: 340 g chops counted as 200 g, and 59 °C stayed on the card."""
    pork = Ingredient(id=uuid4(), name="pork chop", food_group="meat", grams_per_piece=200, protein_g=21)
    salmon = Ingredient(id=uuid4(), name="salmon", food_group="fish", grams_per_piece=170)
    fact = {"amount": 2, "unit": "piece", "prep": "dried"}
    weighed = Pipeline._weighed
    assert weighed({**fact, "quote": "2 bone-in pork chops (12 ounces each)"}, pork) == (510, "g", "dried, 2 pieces (680 g with bones)")
    assert weighed({**fact, "quote": "4 salmon fillets (6 oz)"}, salmon) == (4, "piece", "dried")
    assert weighed({**fact, "quote": "2 salmon fillets (350 g)"}, salmon) == (2, "piece", "dried")

    beans = Ingredient(id=uuid4(), name="kidney beans", food_group="pulse", matched_to="Beans, kidney, canned, drained solids", protein_g=8)
    can = {"amount": 430, "unit": "g", "prep": None}
    assert weighed({**can, "quote": "15 oz kidney beans (drained and rinsed)"}, beans) == (260, "g", "drained (430 g with liquid)")
    assert weighed({**can, "quote": "15 oz can kidney beans"}, beans) == (260, "g", "drained (430 g with liquid)")
    assert weighed({**can, "amount": 240, "quote": "240 g kidney beans, drained weight"}, beans) == (240, "g", None)

    # Nobody eats the bones. The note says what to buy.
    wing, bread = Ingredient(id=uuid4(), name="chicken wing", food_group="poultry"), Ingredient(id=uuid4(), name="sourdough bread", food_group="grain", grams_per_piece=50)
    kilo = {"amount": 1000, "unit": "g", "prep": None}
    assert weighed({**kilo, "quote": "1 kg chicken wings"}, wing) == (550, "g", "(1000 g with bones)")
    assert weighed({**kilo, "quote": "1 kg bone-in pork chops"}, pork) == (750, "g", "(1000 g with bones)")
    assert weighed({**kilo, "quote": "1 kg boneless short ribs"}, pork) == weighed({**kilo, "quote": "1 kg ribeye"}, pork) == (1000, "g", None)
    one = {"amount": 1, "unit": "piece", "prep": None}
    assert weighed({**one, "quote": "1 French baguette, cut into slices"}, bread) == (250, "g", None)
    assert weighed({**one, "quote": "1 slice baguette"}, bread) == (1, "piece", None)

    def line(ingredient, quote):
        return Pipeline._line(ingredient, 430, "g", None, quote, [1])

    def card(text, done, seconds=None):
        return {"instruction": text, "done_when": done, "done_from": "page" if done else None, "duration_seconds": seconds, "ingredients": []}
    made = [card("Sear the chops.", "Golden brown.", 120), card("Cook the chops for 6 minutes.", "The middle reaches 59 °C.", 360),
            card("Heat the butter. Chop the garlic and add it.", "It is bubbly.", 60)]
    made[1]["instruction"] += " Take them out at 59 °C."
    Pipeline._add_safety(made, [line(pork, "2 pork chops")], {str(pork.id): pork})
    assert made[1]["done_when"].startswith("Check the pork chop: 63 °C in the thickest part") and made[1]["done_from"] == "safety table"
    assert made[1]["instruction"].endswith("Take them out at 63 °C.") and made[2]["done_when"] == "It is bubbly."

    # The page says itself when the turkey is done, so the temperature belongs there and not to the onions.
    turkey = Ingredient(id=uuid4(), name="turkey mince", food_group="poultry")
    made = [card("Fry the turkey.", "The turkey is cooked through.", 300), card("Add the onion to the turkey and fry it.", "The onion is soft.", 300)]
    Pipeline._add_safety(made, [line(turkey, "1 lb turkey")], {str(turkey.id): turkey})
    assert made[0]["done_when"] == "The turkey is cooked through. Check the turkey mince: 74 °C inside, with no pink left." and made[1]["done_when"] == "The onion is soft."


async def test_cooked_rice_is_not_raw_rice(api):
    """750 g of cooked rice was counted as raw rice, which is almost three times the energy."""
    from sqlalchemy import select

    from infrastructure.database.connection import AsyncSessionLocal
    raw = dict(food_group="grain", matched_to="Rice, white, raw", grams_per_ml=0.8)
    await ingredient(api, "white rice", aliases=["rice"], **raw)
    await ingredient(api, "cooked white rice", food_group="grain", aliases=["cooked rice"], matched_to="Rice, white, cooked")
    await ingredient(api, "brown rice", **raw)

    class AI:
        async def __call__(self, form, *_, **__):
            ours = {i.name: n for n, i in enumerate(every, 1)}
            return forms.SuggestedFoods(foods=[forms.SuggestedFood(name="cooked brown rice", same_as=ours["brown rice"], food_entry=1, food_group="grain", contains_meat=False, allergens=[])])

    pipeline = Pipeline.__new__(Pipeline)
    pipeline._ask = AI()
    lines = ["4 cups cooked rice", "4 cups leftover rice", "200 g rice, cooked", "2 cups cooked brown rice"]
    async with AsyncSessionLocal() as db:
        every = (await db.execute(select(Ingredient).order_by(Ingredient.name))).scalars().all()
        found, problems, _ = await pipeline._ingredients(db, {"ingredients": [{"name": "brown rice" if "brown" in q else "rice", "quote": q} for q in lines]})
        assert [i.name for i in found] == ["cooked white rice", "cooked white rice", "white rice", "cooked brown rice"] and not problems


async def test_ai_corrects_the_cards_before_a_person_sees_them(kitchen):
    wrong = {"differences": [{"card": 2, "kind": "action is missing", "page_sentence": STEPS[1], "problem": "Say that the rice goes in first."},
                             # Without a sentence that is really on the page, it is a false alarm.
                             {"card": 3, "kind": "action is missing", "page_sentence": "The steps never mention salt.", "problem": "Salt is new."}]}
    better = cards()
    better["cards"][1]["title"] = "Bake it with the rice"
    ai = FakeAI(dish=[cards(), better], differences=[wrong, {"differences": []}])
    item = (await run(kitchen, ai))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert item["state"] == "ready" and detail["cards"][1]["title"] == "Bake it with the rice"
    asked = next(p for p in ai.prompts if "A careful reader" in p)
    assert "Say that the rice goes in first." in asked and "Salt is new" not in asked and "Brown the chicken: " in asked


async def test_what_ai_cannot_correct_can_be_tried_again_with_one_click(kitchen):
    wrong = {"differences": [{"card": 2, "kind": "wrong moment", "page_sentence": STEPS[1], "problem": "The rice comes too late."}]}
    item = (await run(kitchen, FakeAI(differences=wrong)))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert item["state"] == "check" and [(p["text"], p["fixable"]) for p in detail["problems"]] == [("Card 2: The rice comes too late.", True)]
    assert (await kitchen.post(f"/imports/review/{item['id']}/fix")).status_code == 204
    better = cards()
    better["cards"][1]["title"] = "Rice first"
    ai = FakeAI(dish=better)
    await work(ai)
    assert any("The rice comes too late." in p for p in ai.prompts)
    assert [i["state"] for i in (await kitchen.get("/imports/review")).json()] == ["ready"]
    assert (await kitchen.post(f"/imports/review/{item['id']}/fix")).status_code == 422


async def test_optional_things_are_marked_and_never_a_problem(kitchen):
    await ingredient(kitchen, "feta", food_group="dairy", allergens=["milk"])
    await ingredient(kitchen, "quinoa", food_group="grain")
    await ingredient(kitchen, "lemon", food_group="fruit")
    steps = [STEPS[0], STEPS[1], STEPS[2] + " Serve with lemon wedges, quinoa or bread. A sprinkle of feta on top is also nice!"]
    given = facts()
    given["steps"][2]["quote"] = steps[2]
    given["ingredients"].append({"name": "lemon", "amount": None, "unit": None, "prep": None, "quote": "Lemon wedges"})
    page = html("Chicken rice bake", [*INGREDIENTS, "Lemon wedges"]).replace(json.dumps(STEPS[2]), json.dumps(steps[2]))
    made = cards()
    made["cards"][2] |= {"text": "Add salt until you like it. Put lemon on the plate, and feta on top if you like.", "ingredients": [5, 6]}

    def pages(request):
        return httpx.Response(200, html=page) if request.url.host in PAGES and request.url.path != "/robots.txt" else web(request)
    ai = FakeAI(servings=given, dish=made)
    item = (await run(kitchen, ai, transport=pages))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert item["state"] == "ready", (detail["problems"], [c for c in detail["checks"] if not c["ok"]])
    notes = {i["prep_note"] for i in detail["recipe"]["data"]["ingredients"]}
    assert {"optional", "to serve"} <= notes and "Optional extras without a number: feta" in "".join(ai.prompts)
    assert "quinoa" not in [i["name"] for i in detail["ingredients"]]


async def test_a_busy_photo_service_is_asked_again(kitchen):
    def busy(request):
        return httpx.Response(503) if request.url.host == "commons.wikimedia.org" else web(request)
    item = (await run(kitchen, FakeAI(), transport=busy))["items"][0]
    assert (await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["data"]["image_url"] is None

    async def text_ai(key=None):
        return TextAI(FakeAI(), AsyncAdminSessionLocal)
    await Worker(PageReader(), PhotoFinder(httpx.MockTransport(web)), text_ai).missing_thumbnails()
    assert (await kitchen.get(f"/imports/review/{item['id']}")).json()["recipe"]["data"]["image_url"].startswith("/media/")


def test_numbers_in_cards_read_well():
    slots = {"n1": {"label": "0.75 teaspoon"}, "n2": {"label": "2–2.5 cm cubes"}, "n3": {"label": "0.25-cupfuls"}, "n4": {"label": "1.5 tablespoons"}}
    assert checks.fill_in("Sprinkle {n1} on.", slots) == "Sprinkle ¾ teaspoon on."
    assert checks.fill_in("Cut it into cubes of {n2}.", slots) == "Cut it into cubes of 2–2.5 cm."
    assert checks.fill_in("Blend some of the beans with some of the broth.", slots) == "Blend some of the beans with some of the broth."
    assert checks.fill_in("Drop it in {n3}, with {n4}.", slots) == "Drop it in ¼-cupfuls, with 1½ tablespoons."


def test_the_safety_check_is_on_the_card_that_cooks_the_meat_and_not_where_it_is_warmed_up():
    chicken = Ingredient(id=uuid4(), name="chicken breast", food_group="poultry")
    text = [("Cook the chicken in hot oil for 5 minutes.", None), ("Put the chicken back and cook for 2 minutes.", "The chicken is heated all the way through.")]
    made = [{"instruction": i, "done_when": d, "done_from": "page" if d else None, "duration_seconds": 120, "ingredients": [str(chicken.id)]} for i, d in text]
    Pipeline._add_safety(made, [{"ingredient_id": str(chicken.id), "quotes": ["1 lb chicken breast, diced"]}], {str(chicken.id): chicken})
    assert made[0]["done_when"] == "Check the chicken breast: 74 °C in the largest piece, with no pink left." and "74" not in made[1]["done_when"]


def test_headings_and_quotes_of_pages():
    assert checks.is_heading("Cooking") and not checks.is_heading("Serve.") and not checks.is_heading("Bake for 20 minutes")
    assert checks.sentences("Cook it, which can lead to burning.Some like it. Done!") == ["Cook it, which can lead to burning.", "Some like it.", "Done!"]
    assert checks.SERVING.search("Fresh fruit, jams and nuts are a few of our favorites.")
    assert checks.SERVING.search("Serve warm with rice, quinoa or noodles.") and not checks.SERVING.search("Add the oil.")
