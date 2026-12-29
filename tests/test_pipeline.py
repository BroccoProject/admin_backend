"""A whole run with a stand-in AI and stand-in websites: from a dish name to a published recipe."""
import io
import json
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from domain.recipes.matching import Names
from domain.recipes.models import RecipeInput
from helpers import ingredient, save
from infrastructure.ai.base import AIBadAnswer, AILimitReached
from infrastructure.ai.service import TextAI
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import ImportItem, Ingredient, Technique
from services.pipeline import checks, forms
from services.pipeline.pages import PageError, PageReader, extract, groups_in_text, one_way, page_text, portions
from services.pipeline.photos import PhotoFinder, certain, other_spelling, shows
from services.pipeline.pipeline import OTHER_RECIPE, Pipeline, in_this_line, right_values, size, technique_for
from services.pipeline.translate import is_english, mistake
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
    return {"dish": "Chicken rice bake", "description": "A warm dinner from the oven.", "meal_type": "main", "cuisine": "no_cuisine", "dish_type": "bake", "skills": ["seasoning", "roasting"], "methods": ["one_pan", "no_cook"],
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
                        "named": {"named": []}, "lines": {"lines": []}, "videos": {"videos": []}, "portions": {"portions": 4, "minutes": 50}} | answers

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


POLISH = ["Składniki:", "300 g piersi z kurczaka", "Ryż - 1 szklanka", "3 łyżki oliwy", "Sól", "", "Przygotowanie:",
          "Na oliwie smażyć kurczaka przez 5-7 minut na złoty kolor.", "Dodać ryż i piec 20 minut w 200 stopniach.", "Doprawić solą i podawać."]
IN_ENGLISH = ["Chicken rice bake", "Ingredients:", "300 g chicken breast", "1 metric cup rice", "3 tablespoons olive oil", "Salt", "Method:",
              "Fry the chicken in the olive oil for 5-7 minutes until golden.", "Add the rice and bake for 20 minutes at 200 °C.", "Season with salt and serve."]


def translation(*lines) -> dict:
    return {"translated": [{"number": n, "text": text} for n, text in enumerate(lines, 1)]}


def polish_facts() -> dict:
    """What AI copies from the English text."""
    found = facts() | {"servings": {"value": None, "quote": None}, "total_minutes": {"value": None, "quote": None}}
    foods = [("chicken breast", "300", "g"), ("rice", "1", "metric cup"), ("olive oil", "3", "tablespoons"), ("salt", None, None)]
    found["ingredients"] = [{"name": n, "amount": a, "unit": u, "prep": None, "quote": q} for (n, a, u), q in zip(foods, IN_ENGLISH[2:6])]
    times = [(["5-7 minutes"], [], "until golden"), (["20 minutes"], ["200 °C"], None), ([], [], None)]
    found["steps"] = [{"action": "x", "times": t, "temperatures": c, "other_numbers": [], "done_when": d, "quote": q} for (t, c, d), q in zip(times, IN_ENGLISH[7:])]
    return found


async def test_a_polish_recipe_is_translated_and_every_line_is_checked(kitchen):
    wrong = [line.replace("3 tablespoons", "3 teaspoons").replace("300 g", "330 g") for line in IN_ENGLISH]
    made = cards()
    for card in made["cards"]:
        card["ingredients"] = [n for n in card["ingredients"] if n <= 4]
    made["cards"][-1]["ingredients"] = [4]
    ai = FakeAI(translated=[translation(*wrong), translation(*IN_ENGLISH)], servings=polish_facts(), dish=made)
    started = await kitchen.post("/imports/paste", json={"name": "Zapiekanka z kurczakiem i ryżem", "text": "\n".join(POLISH)})
    await work(ai)
    item = (await kitchen.get(f"/imports/{started.json()['id']}")).json()["items"][0]
    assert item["state"] in ("ready", "check"), item["message"]
    assert item["name"] == "Chicken rice bake" and item["log"][0]["text"].startswith("Translated into English.")
    assert "[4] the number 300 is missing" not in ai.prompts[1] and "[3] the number 300 is missing" in ai.prompts[1] and "[5] it has to say tablespoon" in ai.prompts[1]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert [(i["amount"], i["unit"], i["original"]) for i in detail["ingredients"]] == [
        (300, "g", [POLISH[1]]), (200, "g", [POLISH[2]]), (3, "tbsp", [POLISH[3]]), (None, None, [POLISH[4]])]
    assert detail["cards"][0]["original"] == [POLISH[7]] and detail["recipe"]["data"]["title"] == "Chicken rice bake"
    assert next(c for c in detail["checks"] if c["text"].startswith("The translation"))["ok"]


async def test_what_ai_translates_wrong_twice_is_a_question(kitchen):
    wrong = [line.replace("20 minutes", "25 minutes") for line in IN_ENGLISH]
    started = await kitchen.post("/imports/paste", json={"name": "Zapiekanka", "text": "\n".join(POLISH)})
    given = polish_facts()
    given["steps"][1] |= {"times": ["25 minutes"], "quote": wrong[8]}
    await work(FakeAI(translated=translation(*wrong), servings=given))
    item = (await kitchen.get(f"/imports/{started.json()['id']}")).json()["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert [p["text"] for p in detail["problems"] if p["check"] == "translation"] == [f"'{POLISH[8]}' became '{wrong[8]}', but the number 20 is missing"]

    # AI gave the Polish lines back.
    started = await kitchen.post("/imports/paste", json={"name": "Bigos", "text": "\n".join(POLISH)})
    await work(FakeAI(translated=translation("Bigos", *filter(None, POLISH))))
    item = (await kitchen.get(f"/imports/{started.json()['id']}")).json()["items"][0]
    assert item["state"] == "failed" and item["message"] == "The recipe could not be translated. Paste it in English."


async def test_a_link_to_a_polish_page_is_translated_too(kitchen):
    def page(request):
        if request.url.host != "babcia.pl" or request.url.path == "/robots.txt":
            return web(request)
        text = html("Zapiekanka z ryżem", POLISH[1:5])
        for ours, theirs in zip(STEPS, POLISH[7:]):
            text = text.replace(json.dumps(ours), json.dumps(theirs))
        return httpx.Response(200, html=text.replace("2 servings", "1 blacha"))
    made = translation(IN_ENGLISH[0], *IN_ENGLISH[2:6], *IN_ENGLISH[7:])
    given = polish_facts()
    item = (await run(kitchen, FakeAI(translated=made, servings=given), "https://babcia.pl/zapiekanka", transport=page))["items"][0]
    assert item["state"] in ("ready", "check"), item["message"]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert detail["recipe"]["data"]["title"] == "Chicken rice bake" and detail["base"]["url"] == "https://babcia.pl/zapiekanka"
    assert detail["ingredients"][2]["original"] == [POLISH[3]] and "We estimated 4" in " ".join(p["text"] for p in detail["problems"]), "One tray is not one portion"


@pytest.mark.parametrize("theirs, ours, why", [
    ("1,5 szklanki mleka", "1.5 metric cups milk", None), ("20 dag mąki", "20 dag plain flour", None), ("Łyżka oliwy", "1 tablespoon olive oil", None),
    ("dwa jajka", "2 eggs", None), ("Wymieszać łyżką.", "Stir with a spoon.", None), ("Mąka - 2 szklanki", "2 metric cups plain flour", None),
    ("piec pół godziny", "bake for 30 minutes", None), ("2 łyżeczki cukru", "2 tablespoons sugar", "it has to say teaspoon"), ("2 szklanki mąki", "2 cups plain flour", "it has to say metric cup"),
    ("sól", "2 teaspoons salt", "the number 2 is not in the original"), ("20 dag sera", "200 g cheese", "the number 20 is missing"), ("Pieprz", "", "it is missing")])
def test_what_code_sees_in_a_translation(theirs, ours, why):
    assert mistake(theirs, ours) == why


def test_which_text_is_english():
    assert is_english("\n".join([*INGREDIENTS, *STEPS])) and is_english("\n".join(IN_ENGLISH)) and not is_english("\n".join(POLISH))
    assert not is_english("500 g Mehl, 2 Eier. Das Mehl in eine Schüssel geben, die Eier dazu geben und in der Pfanne mit Öl braten.")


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
    assert len(found) == asked and all("1 cup rice" in text and "the page says 330 kcal and 38 g" in text for text in found)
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
    ("12 feta", "feta", "12", None, estimate(96, True), (95, "g"), "12 pieces", "'12 feta': we estimated that one weighs 8 g"),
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
        saved = await save(kitchen, data['id'], {**data["data"], **change})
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
        assert failed == ["Not confirmed: grillkrydda (155 kcal and 13 g protein in 100 g, no allergens)"] and detail["ingredients"][3]["matched_to"] == "Estimated by AI"
    else:
        assert "grillkrydda has no nutrition values" in failed, "900 kcal do not fit 13 g protein, 1 g carbs and 11 g fat"


@pytest.mark.parametrize("answer, added, question", [
    ({"kind": "on the list", "line": 2, "grams": None}, None, None), ({"kind": "made here", "line": None, "grams": None}, None, None),
    ({"kind": "only an idea", "line": None, "grams": None}, None, None),
    ({"kind": "missing", "line": None, "grams": 2}, (2, "g"), None),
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
    assert item["state"] == "check" and "Bake until done" in texts and "500" not in texts, "Code reads the amount itself, so a wrong one from AI does not matter"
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
    assert not [p for p in detail["problems"] if p["check"] == "match"], "The same kind of food with the same allergens is no reason to ask"
    assert any(c["problem"].startswith("Not confirmed: poussin (") for c in detail["checks"]), "With the values, so nobody has to look them up"

    async def names() -> list[str]:
        return next(i for i in (await kitchen.get("/ingredients")).json() if i["name"] == "white rice")["aliases"]
    assert "long rice thing" not in await names()
    await kitchen.post("/ingredients/confirm", json={"ids": [i["id"] for i in detail["ingredients"]]})
    for p in detail["problems"]:  # The first food entry has a lot of energy.
        await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": p["key"]})
    assert (await kitchen.post("/imports/review/publish", json={"ids": [item["id"]]})).status_code == 200
    assert "long rice thing" in await names(), "The next page with this name needs no AI"


async def test_a_change_by_ai_gets_the_facts_and_keeps_other_edits(kitchen):
    item = (await run(kitchen, FakeAI()))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    edited = {**detail["recipe"]["data"], "description": "My own words."}
    await save(kitchen, detail['recipe']['id'], edited)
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
    many = await kitchen.post("/imports", json={"lines": [f"Dish number {n}" for n in range(150)]})
    assert len((await kitchen.get(f"/imports/{many.json()['id']}")).json()["items"]) == 150, "Only the day has a limit, a run has none"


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
    assert weighed({**kilo, "quote": "1 kg bone-in chicken wings, see notes to use boneless"}, wing)[0] == 550
    one_of = {"amount": 1, "unit": "piece", "prep": None}
    breast = Ingredient(id=uuid4(), name="chicken breast", food_group="poultry")
    whole_turkey, ham = Ingredient(id=uuid4(), name="whole turkey", food_group="poultry"), Ingredient(id=uuid4(), name="ham", food_group="meat", grams_per_piece=28)
    assert weighed({**kilo, "quote": "2 pound turkey"}, whole_turkey)[0] == 680 and weighed({**kilo, "quote": "1 kg whole chicken breasts"}, breast)[0] == 1000
    assert weighed({**kilo, "name": "ham bone", "amount": 1, "unit": "piece", "quote": "1 meaty ham bone"}, ham) == (None, None, "1 piece for the taste")
    carcass = Ingredient(id=uuid4(), name="turkey carcass", food_group="poultry")
    assert weighed({**one_of, "name": "turkey carcass", "quote": "1 turkey carcass (from a 12- to 14-pound turkey)"}, carcass)[:2] == (None, None)
    assert Pipeline._food({"amount": None, "unit": None, "prep_note": "1 piece for the taste"}, ham).grams == 0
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
    assert checks.fill_in("Shape it into a loaf about 23 x 13 cm loaf.", slots) == "Shape it into a loaf about 23 x 13 cm."
    assert checks.fill_in("Use a dish, about 23 x 33 cm dish, or a 30 cm (30-cm) pan.", slots) == "Use a dish, about 23 x 33 cm, or a 30 cm pan."
    assert checks.fill_in("Blend some of the beans with some of the water.", slots) == "Blend some of the beans with some of the water."
    assert checks.fill_in("Drop it in {n3}, with {n4}.", slots) == "Drop it in ¼-cupfuls, with 1½ tablespoons."
    slots = {"n1": {"label": "2.5 cm (2.5-cm)"}, "n2": {"label": "1 cm thick"}, "n3": {"label": "23 x 33 cm/23 x 33-cm pan"}, "t1": {"label": "12–16 minutes"}}
    assert checks.fill_in("Pour in {n1} of water.", slots) == "Pour in 2.5 cm of water." and checks.fill_in("Roll it {n2} thick.", slots) == "Roll it 1 cm thick."
    assert checks.fill_in("Use a {n3}.", slots) == "Use a 23 x 33 cm pan." and checks.fill_in("Bake it {t1} per pound.", slots) == "Bake it 12–16 minutes per 450 g."


def test_the_safety_check_is_on_the_card_that_cooks_the_meat_and_not_where_it_is_warmed_up():
    chicken = Ingredient(id=uuid4(), name="chicken breast", food_group="poultry")
    text = [("Cook the chicken in hot oil for 5 minutes.", None), ("Put the chicken back and cook for 2 minutes.", "The chicken is heated all the way through.")]
    made = [{"instruction": i, "done_when": d, "done_from": "page" if d else None, "duration_seconds": 120, "ingredients": [str(chicken.id)]} for i, d in text]
    Pipeline._add_safety(made, [{"ingredient_id": str(chicken.id), "quotes": ["1 lb chicken breast, diced"]}], {str(chicken.id): chicken})
    assert made[0]["done_when"] == "Check the chicken breast: 74 °C in the largest piece, with no pink left." and "74" not in made[1]["done_when"]


def test_headings_and_quotes_of_pages():
    assert checks.is_heading("How to make the prime rib:") and not checks.is_heading("Bake it for 20 minutes:")
    assert checks.is_heading("Cooking") and not checks.is_heading("Serve.") and not checks.is_heading("Bake for 20 minutes")
    assert checks.sentences("Cook it, which can lead to burning.Some like it. Done!") == ["Cook it, which can lead to burning.", "Some like it.", "Done!"]
    listed = {"ingredients": [{"name": n} for n in ("beef", "black beans", "tomatoes", "avocado", "red onion", "cheese")], "steps": []}
    row = "browned beef, black beans, tomatoes, avocado, red onion and cheese"
    for text, copied in ((f"Add {row}.", 0), ("Stir it slowly with a big wooden spoon until everything is hot.", 1)):
        draft = forms.CardsDraft.model_validate(cards() | {"cards": [{"title": "x", "text": text, "done_when": None, "from_steps": [1], "ingredients": []}] * 2})
        found = checks.card_problems(draft, {**listed, "steps": [{"quote": f"{text} Then serve.", "times": [], "temperatures": [], "others": []}]})
        assert sum(p["check"] == "copy" for p in found) == 2 * copied, "Nobody can say a list of foods in other words"
    assert checks.SERVING.search("Fresh fruit, jams and nuts are a few of our favorites.")
    assert checks.SERVING.search("Serve warm with rice, quinoa or noodles.") and not checks.SERVING.search("Add the oil.")


def a_page(ingredients, steps=STEPS, body="", **more) -> dict:
    recipe = {"@context": "https://schema.org", "@type": "Recipe", "name": "A dish", "recipeYield": "2 servings", "totalTime": "PT30M", "recipeIngredient": ingredients,
              "recipeInstructions": [{"@type": "HowToStep", "text": s} for s in steps], **more}
    return extract(f'<html><head><script type="application/ld+json">{json.dumps(recipe)}</script></head><body>{body}</body></html>', "https://a.com/x")


def test_double_lines_and_headings_of_a_page():
    """Turkey meatloaf lost a spoon of Worcestershire sauce, because the page has it for the meat and for the glaze."""
    lines = ["1 lb turkey", "1 tbsp Worcestershire sauce", "½ cup ketchup", "1 tbsp Worcestershire sauce"]
    group = '<div class="wprm-recipe-ingredient-group"><h4 class="wprm-recipe-group-name">{}</h4><ul>{}</ul></div>'
    body = "".join(group.format(name, "".join(f'<li class="wprm-recipe-ingredient">{line}</li>' for line in part)) for name, part in (("Meatloaf:", lines[:2]), ("For the glaze", lines[2:])))
    page = a_page(lines, body=body)
    assert page["ingredients"] == lines and page["groups"] == ["Meatloaf", "Meatloaf", "For the glaze", "For the glaze"]
    assert "Meatloaf:\n- 1 lb turkey" in page_text(page) and "For the glaze:\n- ½ cup ketchup" in page_text(page)
    assert a_page(lines[:3] * 2)["ingredients"] == lines[:3], "The whole list twice is one list"
    assert a_page(lines)["groups"] == [""] * 4 and "Other ingredients" not in page_text(a_page(lines))
    assert groups_in_text("Ingredients:\n1 lb beef\nFor the sauce:\n2 tbsp soy sauce\nMethod:\nFry it.") == {"2 tbsp soy sauce": "For the sauce"}


def test_headings_that_a_page_writes_into_its_list():
    page = a_page(["For the cake:", "2 eggs", "1 cup sugar", "For the ganache:", "1 cup cream"])
    assert page["ingredients"] == ["2 eggs", "1 cup sugar", "1 cup cream"] and page["groups"] == ["For the cake", "For the cake", "For the ganache"]


def test_a_page_with_two_ways_to_cook_the_dish():
    """Pesto chicken had cards for the grill and then for the oven, and took both times together."""
    start, grill, oven, rest = "Coat the chicken.", "Cook it for 6 minutes per side.", "Bake it for 50 minutes.", "Let it rest."
    assert one_way([start, "Grill:", grill, "Oven Baked:", oven]) == [start, "Grill:", grill]
    assert one_way([start, "Grill:", grill, "Oven Baked:", oven, "To serve:", rest]) == [start, "Grill:", grill, "To serve:", rest]
    assert one_way([start, f"TO GRILL: {grill}", "Bake", f"TO BAKE: {oven}", rest]) == [start, f"TO GRILL: {grill}", rest]
    for steps in (["Bake", oven, "Bake", rest], ["Grill the lemons: Heat a pan.", "Grill the chicken: Now cook it."], ["Fry: Brown it.", "Bake: Finish it."]):
        assert one_way(steps) == steps


def test_a_recipe_that_needs_another_recipe():
    assert all(map(OTHER_RECIPE.search, ["1 recipe turkey brine", "½ recipe homemade caesar dressing", "¼ cup masala paste (recipe follows)", "1 batch flank steak marinade"]))
    assert not any(map(OTHER_RECIPE.search, ["1 cup carrots (see recipe notes to pickle them)", "2 cups marinara sauce (homemade or jarred)"]))


@pytest.mark.parametrize("text, expected", [("4 servings", 4), ("750 grams", None), ("1 loaf", None), ("2 dozen cookies", 24), ("60 cookies", 60), ("6-8 people", 6), ("0", None), (None, None)])
def test_portions_of_a_page(text, expected):
    assert portions(text) == expected


def test_numbers_of_a_page():
    page = a_page(INGREDIENTS, nutrition={"calories": "1,204 kcal", "proteinContent": "12.5 g"}, recipeYield="750 grams")
    assert (page["kcal"], page["protein"], page["servings"]) == (1204, 12.5, None)


def clean(foods=(), steps=(), **page) -> tuple[dict, list[str]]:
    """What code makes of the facts, and what it finds wrong with them."""
    found = facts() | {"ingredients": [{"name": n, "amount": a, "unit": u, "prep": None, "quote": q} for n, a, u, q in foods],
                       "steps": [{"action": "", "times": [], "temperatures": [], "other_numbers": [], "done_when": None, **s} for s in steps]}
    page = {"title": "x", "servings": 2, "minutes": 30, "ingredients": [], "steps": [s["quote"] for s in steps], **page}
    form = forms.Facts.model_validate(found)
    return checks.clean_facts(form, page), [p["text"] for p in checks.fact_problems(form, page_text(page), page)]


def test_two_foods_in_one_line_and_one_line_twice():
    both, oil = "1 onion and 2 carrots", "1 tbsp oil"
    made, wrong = clean([("onion", "1", None, both), ("carrots", "2", None, both), ("leek", "2", "cups", "2 cups leek and peas"), ("peas", "2", "cups", "2 cups leek and peas"), ("oil", "1", "tbsp", oil)],
                        ingredients=[oil, both, "2 cups leek and peas", oil], groups=["Meat", "", "", "Sauce"])
    assert [(i["amount"], i["unit"]) for i in made["ingredients"]] == [(1, "piece"), (2, "piece"), (240, "ml"), (240, "ml"), (1, "tbsp")]
    assert wrong == ["This ingredient was left out: '1 tbsp oil'. The page has this line 2 times"]
    made, wrong = clean([("oil", "1", "tbsp", oil)] * 2, ingredients=[oil, oil], groups=["Meat", "Sauce"])
    assert wrong == [] and [(i["amount"], i["group"]) for i in made["ingredients"]] == [(1, "Meat"), (1, "Sauce")]


def test_times_and_temperatures_of_a_step():
    chill, bake = "Marinate for at least 1 hour, or up to 8 hours.", "Bake at 350°F (175°C) for 20 minutes. Turn the pan 180 degrees."
    made, wrong = clean(steps=[{"quote": chill, "times": ["at least 1 hour", "up to 8 hours"]}, {"quote": bake, "times": ["20 minutes"], "temperatures": ["350°F", "175°C"]},
                               {"quote": "Bake at 400 degrees with 1 cup milk. Freeze it for 3 months, or store for 3 days.", "times": ["3 days"], "temperatures": ["400 degrees"]}])
    assert [t["label"] for s in made["steps"] for t in s["temperatures"]] == ["175 °C", "200 °C"], "One temperature in two scales is one, and 400 without a scale is Fahrenheit"
    assert [(t["label"], t["longest"], t["needed"]) for t in made["steps"][0]["times"]] == [("1 hour", False, True), ("8 hours", True, False)]
    assert (made["minutes"], made["page_minutes"]) == (90, 30), "The page forgot the hour of waiting. Storing is no part of cooking"
    assert not any("180" in text for text in wrong), "Turning the pan is no temperature"
    made, wrong = clean(steps=[
        {"quote": "Roast for 12 to 16 minutes per pound.", "times": ["12 to 16 minutes"]}, {"quote": "Top with cheese (if using) and bake for 10 minutes.", "times": ["10 minutes"]},
        {"quote": "Serve right away or chill it for 1 hour.", "times": ["1 hour"]}, {"quote": "Freeze the steak for 30 minutes, so it is easier to cut.", "times": ["30 minutes"]},
        {"quote": "Marinate for 20 minutes (at room temperature or refrigerated).", "times": ["20 minutes"]}, {"quote": "Add garlic and cook 1 more minute."}])
    assert [(t["needed"], t["per_weight"]) for s in made["steps"] for t in s["times"]] == [(False, True), (True, False), (False, False), (True, False), (True, False)]
    assert wrong == ["Step 6: a time or temperature with 1 was left out"]
    made, _ = clean(steps=[{"quote": "Marinate for at least 6 hours and preferably overnight.", "times": ["at least 6 hours", "overnight"]},
                           {"quote": "Simmer for 3-4 hours. This can also be cooked in a slow cooker for 10-12 hours.", "times": ["3-4 hours", "10-12 hours"]}])
    assert [t["needed"] for s in made["steps"] for t in s["times"]] == [True, False, True, False]
    _, wrong = clean(steps=[{"quote": "Bake at 400 degrees."}])
    assert "Step 1: a time or temperature with 400 was left out" in wrong


def test_lines_without_a_food_and_notes():
    assert clean([("mix-ins of choice", "1.5", "cups", "1 1/2 cups mix-ins of choice"), ("egg", "2", None, "2 eggs")])[0]["ingredients"][0]["amount"] == 360
    made, _ = clean([("toppings", None, None, "Toppings as desired"), ("parsley", "small", "handful", "small handful parsley and basil"), ("basil", "small", "handful", "small handful parsley and basil")])
    assert [(i["name"], i["amount"]) for i in made["ingredients"]] == [("parsley", 12.5), ("basil", 12.5)]


def food(name: str, group: str, **more) -> Ingredient:
    return Ingredient(id=uuid4(), name=name, food_group=group, aliases=[], **more)


def test_how_lean_the_mince_is():
    lean, usual = food("lean beef mince", "meat"), food("beef mince", "meat")
    names = Names.build((i, i.name, i.aliases) for i in (lean, usual))
    found = {quote: in_this_line(names, "x", start, {"quote": quote, "unit": "g", "amount": 1})[1].name for quote, start in (
        ("1 lb 85% lean ground beef", lean), ("1 lb lean ground beef (80/20)", lean), ("1 lb ground beef (93% lean)", usual), ("1 lb lean ground beef", lean))}
    assert list(found.values()) == ["beef mince", "beef mince", "lean beef mince", "lean beef mince"]


def test_amounts_that_only_the_steps_name():
    """The list said "vegetable oil", and the steps used 2 teaspoons and 3 tablespoons."""
    oil, sesame = food("vegetable oil", "fat", grams_per_ml=0.92), food("sesame oil", "fat", grams_per_ml=0.92)
    steps = [{"quote": "Heat 2 teaspoons of vegetable oil."}, {"quote": "Add 3 tablespoons of vegetable oil and 1 tablespoon sesame oil."}]
    listed = [{"name": i.name, "quote": i.name, "amount": None, "unit": None, "prep": None} for i in (oil, sesame)]
    lines = Pipeline.__new__(Pipeline)._lines({"ingredients": listed, "steps": steps}, [oil, sesame])
    assert [(line["amount"], line["unit"], len(line["parts"])) for line in lines] == [(55, "ml", 1), (1, "tbsp", 1)]
    listed[0]["quote"] = "vegetable oil, for greasing"
    assert Pipeline.__new__(Pipeline)._lines({"ingredients": listed, "steps": steps}, [oil, sesame])[0]["amount"] is None


def test_a_technique_belongs_to_the_card_that_names_it():
    rest, sear, pasta = (Technique(name=n, words=w) for n, w in (("Rest meat", ["rest"]), ("Sear", ["sear", "brown the beef"]), ("Cook pasta", ["cook the pasta"])))
    every = [rest, sear, pasta]
    assert technique_for(every, "Brown the beef", "Let it rest later.", True) == (sear, True)
    assert technique_for(every, "Finish it", "Add the rest of the sauce, then cook the pasta.", True) == (pasta, False)
    assert technique_for(every, "Rest the dough", "Leave it for an hour.", False) == (None, False)


async def test_every_card_gets_its_own_amount(kitchen):
    """The meat needs 2 spoons and the sauce 1, but both cards would show 3."""
    item = (await run(kitchen, FakeAI()))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert [[(i["name"], i["amount"], i["unit"]) for i in c["ingredients"]] for c in detail["cards"]] == [
        [("chicken breast", 300, "g"), ("olive oil", 2, "tbsp")], [("white rice", 190, "g"), ("olive oil", 1, "tbsp")], [("salt", None, None)]]

    data = detail["recipe"]["data"]
    oil = next(i for i in data["ingredients"] if i["unit"] == "tbsp")

    async def edited(change) -> tuple[list, dict]:
        change(data)
        saved = (await save(kitchen, detail["recipe"]["id"], data)).json()
        data.update(saved["data"])
        return [i["amount"] for s in data["steps"] for i in s["ingredients"] if i["ingredient_id"] == oil["ingredient_id"]], {c["key"]: c for c in saved["checks"]}["amounts"]

    def oil_on_list(value):
        return lambda d: next(i for i in d["ingredients"] if i["ingredient_id"] == oil["ingredient_id"]).update(amount=value)

    def oil_on_card(d):
        next(i for i in d["steps"][0]["ingredients"] if i["ingredient_id"] == oil["ingredient_id"]).update(amount=6)
    amounts, check = await edited(oil_on_list(6))
    assert amounts == [4, 2] and check["ok"], "The cards follow the list"
    amounts, check = await edited(oil_on_card)
    assert amounts == [6, 2] and check["problem"] == "The steps use 8 tbsp olive oil, but the list has 6 tbsp"


async def test_the_question_about_a_card_goes_away_when_a_person_edits_it(kitchen):
    wrong = {"differences": [{"card": n, "kind": "wrong moment", "page_sentence": STEPS[1], "problem": "The rice comes too late."} for n in (1, 2)]}
    item = (await run(kitchen, FakeAI(differences=wrong)))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    data = detail["recipe"]["data"]
    data["steps"][1]["instruction"] = "Rice first."
    await save(kitchen, detail['recipe']['id'], data)
    assert [p["solved"] for p in (await kitchen.get(f"/imports/review/{item['id']}")).json()["problems"]] == [False, True]


async def test_an_unused_ingredient_is_one_alert_that_ai_can_fix(kitchen):
    forgets = cards()
    forgets["cards"][2]["ingredients"] = []
    item = (await run(kitchen, FakeAI(dish=forgets)))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert detail["problems"] == [] and [c["problem"] for c in detail["recipe"]["checks"] if not c["ok"]] == ["Not used: salt"]
    assert (await kitchen.post(f"/imports/review/{item['id']}/fix")).status_code == 204
    ai = FakeAI()
    await work(ai)
    assert any("Not used: salt" in p for p in ai.prompts) and (await kitchen.get("/imports/review")).json()[0]["state"] == "ready"


async def test_missing_portions_and_time_are_estimated(kitchen):
    def page(request):
        text = html(PAGES.get(request.url.host, "")).replace("2 servings", "750 grams").replace('"totalTime": "PT35M", ', "" if request.url.host == "a.com" else '"totalTime": "PT40M", ')
        return httpx.Response(200, html=text) if request.url.host in PAGES and request.url.path == "/recipe" else web(request)
    given = facts() | {"servings": {"value": None, "quote": None}, "total_minutes": {"value": None, "quote": None}}
    item = (await run(kitchen, FakeAI(servings=given), transport=lambda r: page(r)))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    data = detail["recipe"]["data"]
    assert [p["text"] for p in detail["problems"]] == ["The page does not say how many portions it makes. We estimated 4"] and data["servings"] == 4
    await save(kitchen, detail['recipe']['id'], {**data, "servings": 3})
    assert (await kitchen.get("/imports/review")).json()[0]["state"] == "ready", "Changing the number answers the question"


@pytest.mark.parametrize("page, others, asked, problem", [
    (330, 650, 0, None),  # The page is off, the other sites agree with us.
    (330, 340, 1, None),  # Far from both. AI looks, but finds no reason.
    (200, 210, 1, "We get 689 kcal and 41 g protein, the page says 200 kcal and 38 g and other sites say 210 kcal and 38 g. Check the amounts and the 2 portions")])
async def test_other_sites_are_a_second_opinion_on_nutrition(kitchen, page, others, asked, problem):
    def pages(request):
        kcal = page if request.url.host == "a.com" else others
        text = html(PAGES.get(request.url.host, "")).replace('"recipeYield"', f'"nutrition": {{"calories": "{kcal} kcal", "proteinContent": "38 g"}}, "recipeYield"')
        return httpx.Response(200, html=text) if request.url.host in PAGES and request.url.path == "/recipe" else web(request)
    ai = FakeAI(wrong={"wrong": []})
    item = (await run(kitchen, ai, "https://a.com/recipe", transport=pages))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    assert sum("The page says" in p for p in ai.prompts) == asked and [p["text"] for p in detail["problems"]] == ([problem] if problem else [])


async def test_two_names_for_one_dish_in_the_same_run(kitchen):
    result = await run(kitchen, FakeAI(servings=[facts()] * 4), "Chicken rice bake", "Chicken bake with rice")
    first, second = result["items"]
    assert first["state"] == "ready" and second["state"] == "skipped", second["message"]
    started = await kitchen.post("/imports", json={"lines": ["Garlic prawns", "Garlic shrimp"]})
    async def text_ai(key=None):
        return TextAI(FakeAI(), AsyncAdminSessionLocal)
    transport = httpx.MockTransport(web)
    worker = Worker(PageReader(transport), PhotoFinder(transport), text_ai, VideoFinder(transport))
    one, two = await worker.take(), await worker.take()  # Both are being worked on at the same time.
    await worker.work(two)
    await worker.work(one)
    items = (await kitchen.get(f"/imports/{started.json()['id']}")).json()["items"]
    assert items[1]["message"] == "Already in the queue: Garlic prawns" and items[0]["state"] != "skipped"


async def test_an_estimated_piece_counts_for_others_only_after_a_yes(kitchen):
    await ingredient(kitchen, "feta", food_group="dairy", kcal=265, protein_g=14, grams_per_piece=None)
    item = (await run(kitchen, FakeAI(servings=facts_with("12 feta", "feta", "12"), **estimate(96, True)), transport=pages_with([*INGREDIENTS[:4], "12 feta"])))["items"][0]

    async def weight():
        return next(i for i in (await kitchen.get("/ingredients")).json() if i["name"] == "feta")["grams_per_piece"]
    assert await weight() is None
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": detail["problems"][0]["key"]})
    assert await weight() == 8


def test_an_optional_line_does_not_make_the_needed_one_optional():
    cheese, pipeline = Ingredient(id=uuid4(), name="feta", food_group="dairy", grams_per_ml=0.6), Pipeline.__new__(Pipeline)

    def lines(*rows):
        return pipeline._lines({"ingredients": [{"name": "feta", "amount": a, "unit": "ml", "prep": None, "quote": q, "group": g} for a, q, g in rows]}, [cheese] * len(rows))[0]
    both = lines((120, "½ cup feta, optional", ""), (480, "2 cups feta", ""))
    assert (both["amount"], both["unit"], both["prep_note"]) == (360, "g", None) and [p["amount"] for p in both["parts"]] == [70, 290]
    assert lines((120, "½ cup feta", "Sauce (OPTIONAL)"))["prep_note"] == "optional"


def test_wine_has_energy_that_is_not_in_its_parts():
    wine = forms.Estimate(line=1, grams=100, counted=False, kcal=83, protein_g=0.1, carbs_g=2.6, fat_g=0)
    assert right_values(wine, "dry white wine") and not right_values(wine, "grape juice")


async def test_ideas_for_serving_stay_ideas_when_they_are_optional(kitchen):
    for name in ("quinoa", "parsley"):
        await ingredient(kitchen, name, food_group="vegetable")
    last = STEPS[2] + " Garnish with parsley if desired and serve over quinoa."
    given = facts()
    given["steps"][2]["quote"] = last
    item = (await run(kitchen, FakeAI(servings=given, dish=cards() | {"cards": [*cards()["cards"][:2], {**cards()["cards"][2], "text": "Add salt. Add parsley if you like."}]}),
                      transport=pages_with(last=last)))["items"][0]
    names = [i["name"] for i in (await kitchen.get(f"/imports/review/{item['id']}")).json()["ingredients"]]
    assert "parsley" in names and "quinoa" not in names


async def test_a_new_ingredient_gets_the_allergens_that_its_name_says(kitchen):
    foods = {"foods": [{"name": "smoked goat cheese", "same_as": None, "food_entry": 1, "food_group": "dairy", "contains_meat": False, "allergens": []}]}
    quote = "100 g smoked goat cheese"
    item = (await run(kitchen, FakeAI(servings=facts_with(quote, "smoked goat cheese", "100", "g"), foods=foods), transport=pages_with([*INGREDIENTS[:4], quote])))["items"][0]
    checked = (await kitchen.get(f"/imports/review/{item['id']}")).json()["checks"]
    assert any(c["problem"].startswith("Not confirmed: smoked goat cheese (") and c["problem"].endswith("contains milk)") for c in checked)


def test_a_time_on_the_card_of_another_step():
    made, _ = clean(steps=[{"quote": STEPS[0], "times": ["5 to 7 minutes"]}, {"quote": STEPS[1], "times": ["20 minutes"], "temperatures": ["400°F"]}])
    draft = cards()
    draft["cards"] = [{**draft["cards"][0], "text": "Bake for {t2}.", "ingredients": []}, {**draft["cards"][1], "text": "Fry for {t1} at {c1}.", "ingredients": []}]
    texts = [p["text"] for p in checks.card_problems(forms.CardsDraft.model_validate(draft), made)]
    assert texts == ["Card 1 has a time that belongs to step 2 of the page: 20 minutes", "Card 2 has a time that belongs to step 1 of the page: 5–7 minutes"]


async def test_several_foods_in_one_line_stay_different_foods(kitchen):
    quote = "olive oil, salt and halloumi (for garnishing)"
    changed = facts_with(quote, "halloumi")
    foods = {"foods": [{"name": "halloumi", "same_as": None, "food_entry": 1, "food_group": "dairy", "contains_meat": False, "allergens": []}]}
    changed["ingredients"].append({**changed["ingredients"][4], "name": "salt"})
    dish = cards()
    dish["cards"][2]["ingredients"] = [5, 6]
    item = (await run(kitchen, FakeAI(servings=changed, foods=foods, dish=dish), transport=pages_with([*INGREDIENTS[:4], quote])))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    halloumi = next(i for i in detail["ingredients"] if i["name"] == "halloumi")
    assert halloumi["allergens"] == ["milk"], "It was olive oil before, because the line starts with it"


def test_the_weight_without_bones_is_not_shown_on_a_card():
    wings = {"ingredient_id": "w", "amount": 250.0, "unit": "g", "quotes": ["1 pound chicken wings"], "facts": [1], "parts": [{"fact": 1, "amount": 250.0, "unit": "g"}]}
    draft = forms.CardsDraft.model_validate(cards() | {"cards": [{"title": "Fry", "text": "Fry the wings.", "done_when": None, "from_steps": [1], "ingredients": [1]}] * 2})
    made, _ = clean([("chicken wings", "1", "pound", "1 pound chicken wings")])
    food = {"w": Ingredient(name="chicken wing", aliases=[], food_group="poultry")}
    assert Pipeline._card_amounts(draft, made, [{**wings, "prep_note": "(450 g with bones)"}], food) == [{}, {}]
    assert Pipeline._card_amounts(draft, made, [{**wings, "prep_note": None}], food) == [{"w": [250.0, "g"]}, {}]


def test_a_long_list_for_serving_is_not_another_version():
    burgers = {"ingredients": ["1 lb turkey", "1 egg", "2 cups cabbage", "1 lime", "4 buns"], "groups": ["For the burgers", "For the burgers", "For the slaw", "For the slaw", "For serving"]}
    assert size(burgers) == 2 and size({**burgers, "groups": []}) == 5 and size({**burgers, "groups": ["Sauce"] * 5}) == 5


def test_a_wait_that_only_the_ingredient_line_names():
    noodles, tofu = "4 oz dry rice noodles, soak in water for 1 hour", "300 g firm tofu (or use soft tofu and press it for 30 minutes first)"
    made, _ = clean([("rice noodles", "4", "oz", noodles), ("tofu", "300", "g", tofu)], steps=[{"quote": "Fry the noodles for 5 minutes.", "times": ["5 minutes"]}])
    assert [t["label"] for t in checks.slots_of(made).values()] == ["5 minutes", "1 hour"] and made["minutes"] == 90


async def test_the_editor_is_no_way_around_review(kitchen):
    wrong = {"differences": [{"card": 2, "kind": "wrong moment", "page_sentence": STEPS[1], "problem": "The rice comes too late."}]}
    item = (await run(kitchen, FakeAI(differences=wrong)))["items"][0]
    review, publish = f"/imports/review/{item['id']}", f"/recipes/{item['recipe_id']}/publish"
    refused = await kitchen.post(publish)
    assert refused.status_code == 422 and "still has open problems in Review" in refused.json()["detail"]
    await kitchen.post(f"{review}/change", json={"wish": "Rice first"})
    assert "AI is writing" in (await kitchen.post(publish)).json()["detail"], "Otherwise AI would change a published recipe"
    better = cards()
    better["cards"][1]["title"] = "Rice first"
    await work(FakeAI(dish=better))
    assert (await kitchen.post(publish)).json()["status"] == "published"
    assert (await kitchen.get(review)).status_code == 422 and (await kitchen.get("/imports/trust")).json() == {"published": 1, "changed": 1}, "Review is finished too"


async def test_try_again_after_the_recipe_could_not_be_saved(kitchen):
    """An old result with a timer of three days failed again and again, because every step was already done."""
    item_id = (await run(kitchen, FakeAI()))["items"][0]["id"]
    await kitchen.delete(f"/recipes/{item_id}")
    async with AsyncAdminSessionLocal() as db:
        item = await db.get(ImportItem, item_id)
        made = item.results["cards"]
        item.results = {**item.results, "cards": {**made, "cards": [{**made["cards"][0], "duration_seconds": 259_200}, *made["cards"][1:]]}}
        item.status, item.recipe_id = "failed", None
        await db.commit()
    assert (await kitchen.post(f"/imports/items/{item_id}/again")).status_code == 204
    await work(FakeAI())
    assert (await kitchen.get(f"/imports/review/{item_id}")).json()["cards"][0]["duration_seconds"] == 300


async def test_one_name_for_two_foods(kitchen):
    """The vegetable was lost, because "pepper" was only looked up once."""
    await ingredient(kitchen, "black pepper", food_group="spice", is_pantry=True, aliases=["pepper"])
    await ingredient(kitchen, "red pepper", food_group="vegetable", grams_per_piece=120)
    given, lines = facts(), ["1 pepper, sliced", "Salt and pepper"]
    given["ingredients"] = [{"name": n, "amount": a, "unit": None, "prep": None, "quote": q} for n, a, q in
                            (("pepper", "1", lines[0]), ("salt", None, lines[1]), ("pepper", None, lines[1]))]
    made = cards()
    for card, uses in zip(made["cards"], ([1], [2], [3])):
        card["ingredients"] = uses
    item = (await run(kitchen, FakeAI(servings=given, dish=made), transport=pages_with(lines)))["items"][0]
    found = (await kitchen.get(f"/imports/review/{item['id']}")).json()["ingredients"]
    assert [(i["name"], i["amount"], i["unit"]) for i in found[:3]] == [("red pepper", 1, "piece"), ("salt", None, None), ("black pepper", None, None)]


def test_a_short_line_does_not_hide_a_line_that_was_left_out():
    lines, given = ["Salt", "100 g unsalted butter", "200 g flour"], facts()
    given["ingredients"] = [{"name": n, "amount": None, "unit": None, "prep": None, "quote": q} for n, q in (("salt", lines[0]), ("flour", lines[2]))]
    page = {"ingredients": lines, "groups": ["", "For the dough", "For the dough"], "steps": STEPS}
    found = [p["text"] for p in checks.fact_problems(forms.Facts.model_validate(given), "\n".join(lines + STEPS), page)]
    assert found == ["This ingredient was left out: '100 g unsalted butter'"]
    assert checks._groups(forms.Facts.model_validate(given), page) == ["", "For the dough"], "Salt is not in the dough only because butter is unsalted"


def test_eggs_stay_raw_when_only_something_else_is_heated():
    egg = Ingredient(id=uuid4(), name="egg", food_group="egg")

    def asked(*texts: str) -> list[str]:
        made = [{"title": "", "instruction": text, "done_when": None, "done_from": None, "duration_seconds": None, "ingredients": [str(egg.id)] if "egg" in text else []} for text in texts]
        return [p["text"] for p in Pipeline._add_safety(made, [{"ingredient_id": str(egg.id), "quotes": ["4 eggs"]}], {str(egg.id): egg})]
    assert asked("Melt the chocolate.", "Whisk the eggs and fold in the chocolate.", "Chill it for 4 hours.") == ["No card cooks the egg. Check that it is safe to eat like this"]
    assert not asked("Whisk the eggs into the flour.", "Bake it for 50 minutes.") and not asked("Boil the pasta.", "Fry the eggs.")


PASTED_LIST = [*INGREDIENTS[:3], "½ cup stock", INGREDIENTS[4]]
PASTED = f"""Chicken rice bake
4.8 stars from 212 reviews
Prep time: 10 minutes

Ingredients
1x 2x 3x
{chr(10).join("▢ " + line for line in PASTED_LIST)}

Cook Mode Prevent your screen from going dark
Instructions
Cooking
1. {STEPS[0]}
2. {STEPS[1]}

3. {STEPS[2]}

Notes
You can keep it in the fridge for up to three days.
2 cups of cooked rice work too"""


def test_a_line_of_pasted_text_that_was_left_out():
    def missing(foods=(), steps=()) -> list[str]:
        given = facts()
        given["ingredients"][3] |= {"name": "stock", "amount": "½", "unit": "cup", "quote": PASTED_LIST[3]}
        given["ingredients"] = [f for n, f in enumerate(given["ingredients"]) if n not in foods]
        given["steps"] = [s for n, s in enumerate(given["steps"]) if n not in steps]
        found = checks.fact_problems(forms.Facts.model_validate(given), PASTED, {"text": PASTED, "ingredients": [], "steps": []})
        return [p["text"].removeprefix("This line of your text was left out: ") for p in found]
    assert missing() == [], "What the site wrote around the recipe is no part of it"
    assert missing(foods=[3]) == ["'½ cup stock'"], "Short, but no heading"
    assert missing(foods=[0]) == ["'300 g chicken breast, diced'"] and missing(foods=[1, 2]) == ["'1 cup rice'", "'2 tbsp olive oil'"]
    for number, step in enumerate(STEPS):
        assert missing(steps=[number]) == [f"'{step}'"], number


def test_waiting_times_that_add_up():
    def total(minutes, *cards):
        return checks.with_timers(minutes, [{"instruction": text, "duration_seconds": wait and wait * 60} for text, wait in cards])
    assert total(20, ("Leave the salmon out for 15 minutes.", 15), ("Bake it for 12 minutes.", 12)) == 27
    assert total(20, ("Bake the wings.", 15), ("While the wings cook, simmer the sauce.", 10)) == 20 and total(35, ("Bake it.", 20), ("Serve it.", None)) == 35
    assert total(None, ("Bake it.", 20)) is None, "Nobody knows the time, so a person is asked"
    assert checks.with_timers(30, [{"instruction": "Eat it now, or chill it.", "duration_seconds": 3600, "extra_time": True}]) == 30


@pytest.mark.parametrize("sites, kcal, problem, skipped", [
    (["a.com"], 60, "We get 689 kcal and 41 g protein, the page says 60 kcal and 38 g. Check the amounts and the 2 portions", None),
    (["a.com"], 330, None, None), ([], 0, None, "No page with this dish gives its nutrition")])
async def test_nutrition_without_other_sites(kitchen, sites, kcal, problem, skipped):
    def pages(request):
        given = f'"nutrition": {{"calories": "{kcal} kcal", "proteinContent": "38 g"}}, ' if request.url.host in sites else ""
        return httpx.Response(200, html=html(PAGES[request.url.host]).replace('"recipeYield"', f'{given}"recipeYield"')) \
            if request.url.host in PAGES and request.url.path == "/recipe" else web(request)
    item = (await run(kitchen, FakeAI(wrong={"wrong": []}), "https://a.com/recipe", transport=pages))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    check = next(c for c in detail["checks"] if c["text"].startswith("Nutrition fits"))
    assert [p["text"] for p in detail["problems"]] == ([problem] if problem else [])
    assert (check["problem"], check["skipped"]) == (problem or "", skipped)


async def test_a_portion_that_nobody_would_eat(kitchen):
    rice = next(i for i in (await kitchen.get("/ingredients")).json() if i["name"] == "white rice")
    await kitchen.put(f"/ingredients/{rice['id']}", json={**rice, "kcal": 900})
    item = (await run(kitchen, FakeAI()))["items"][0]
    detail = (await kitchen.get(f"/imports/review/{item['id']}")).json()
    data, amounts = detail["recipe"]["data"], [i["amount"] for i in detail["recipe"]["data"]["ingredients"]]
    assert amounts[1] == 190 and [p["text"] for p in detail["problems"]] == ["A portion has 1202 kcal, which is unusual. Check the amounts and the 2 portions"]
    await save(kitchen, detail['recipe']['id'], {**data, "servings": 4})
    assert (await kitchen.get("/imports/review")).json()[0]["state"] == "ready", "With 4 portions it is a normal meal"


def season(text: str) -> dict:
    """The cards, with another text on the last one."""
    made = cards()
    return made | {"cards": [*made["cards"][:2], {**made["cards"][2], "text": text}]}


async def with_peanuts(kitchen, *dishes: dict) -> tuple[FakeAI, dict]:
    await ingredient(kitchen, "peanuts", food_group="nut_seed", allergens=["peanuts"], kcal=600, protein_g=25)
    ai = FakeAI(dish=list(dishes))
    item = (await run(kitchen, ai))["items"][0]
    return ai, (await kitchen.get(f"/imports/review/{item['id']}")).json()


async def test_an_extra_that_only_a_card_names_is_on_the_list_with_its_allergen(kitchen):
    _, detail = await with_peanuts(kitchen, season("Add salt. Top it with peanuts if you like."), season("Add salt. Serve with peanuts."))
    data, peanuts = detail["recipe"]["data"], next(i for i in detail["ingredients"] if i["name"] == "peanuts")
    line = next(line for line in data["ingredients"] if line["ingredient_id"] == peanuts["id"])
    assert (line["amount"], line["prep_note"], detail["recipe"]["calculated"]["allergens"]) == (None, "optional", ["peanuts"])
    assert [i["name"] for i in detail["cards"][2]["ingredients"]] == ["salt", "peanuts"] and all(c["ok"] for c in detail["recipe"]["checks"]), detail["recipe"]["checks"]


async def test_a_wish_can_bring_an_extra_too(kitchen):
    _, detail = await with_peanuts(kitchen, cards(), season("Add salt. Top it with peanuts if you like."))
    assert detail["recipe"]["calculated"]["allergens"] == []
    data = detail["recipe"]["data"]
    await save(kitchen, detail["recipe"]["id"], {**data, "ingredients": [*data["ingredients"][:-1], {**data["ingredients"][-1], "prep_note": "my own note"}]})
    await kitchen.post(f"/imports/review/{detail['id']}/change", json={"wish": "Add an idea for a topping."})
    await work(FakeAI(dish=season("Add salt. Top it with peanuts if you like.")))
    after = (await kitchen.get(f"/imports/review/{detail['id']}")).json()["recipe"]
    assert after["calculated"]["allergens"] == ["peanuts"]
    assert [i["prep_note"] for i in after["data"]["ingredients"]][-2:] == ["my own note", "optional"], "What a person wrote stays"


async def test_ai_takes_out_a_food_that_nobody_is_warned_about(kitchen):
    ai, detail = await with_peanuts(kitchen, season("Add salt and peanuts."), cards())
    assert "Card 3 names peanuts, which is not on the ingredient list (peanuts). Leave it out" in "".join(ai.prompts)
    assert "peanuts" not in str(detail["recipe"]["data"]) and all(c["ok"] for c in detail["recipe"]["checks"])


async def test_without_a_correction_the_dish_cannot_be_published(kitchen):
    bad = season("Add salt and peanuts.")
    _, detail = await with_peanuts(kitchen, *[bad] * 6)
    failed = [c for c in detail["recipe"]["checks"] if not c["ok"]]
    assert [c["key"] for c in failed] == ["allergens"] and detail["problems"] == [], "It is said once"
    assert "Step 3 names peanuts" in (await kitchen.post("/imports/review/publish", json={"ids": [detail["id"]]})).json()["detail"]
    await kitchen.post(f"/imports/review/{detail['id']}/fix")
    ai = FakeAI()
    await work(ai)
    assert any("Step 3 names peanuts" in p for p in ai.prompts)
    assert all(c["ok"] for c in (await kitchen.get(f"/imports/review/{detail['id']}")).json()["recipe"]["checks"])
