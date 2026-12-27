"""What must not get lost after the first draft: open questions, edits by hand, raw meat, and dishes while something is away."""
import asyncio
import re

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import worker as worker_module
from domain.recipes.safety import hides_raw
from helpers import ingredient
from infrastructure.ai import claude_code
from infrastructure.ai.base import AIBadAnswer, AIUnavailable, Question
from infrastructure.ai.local_models import messages
from infrastructure.ai.service import TextAI
from infrastructure.database.connection import AsyncSessionLocal
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import DishPreview, ImportItem, Site, SitePage
from services.pipeline.catalogue import CatalogueReader, dish_of
from services.pipeline.pages import NoInternet, PageReader
from services.pipeline.photos import PhotoFinder
from services.pipeline.pipeline import named_cards
from services.recipes.videos import VideoFinder
from test_pipeline import INGREDIENTS, PAGES, STEPS, FakeAI, cards, facts, html, kitchen, run, web, work  # noqa: F401
from worker import Worker

WRONG = {"differences": [{"card": 2, "kind": "wrong moment", "page_sentence": STEPS[1], "problem": "The rice comes too late."}]}


def site(title: str, line: int, text: str):
    lines = [text if n == line else old for n, old in enumerate(INGREDIENTS)]

    def pages(request):
        if request.url.host in PAGES and request.url.path != "/robots.txt":
            return httpx.Response(200, html=html(title, lines))
        return web(request)
    return pages


async def matched(api, name: str, line: int, quote: str, ours: str, group: str, meat: bool = False) -> FakeAI:
    """An AI that says that the name on the page is one of our ingredients."""
    names = sorted(i["name"] for i in (await api.get("/ingredients")).json())
    copied = facts()
    copied["ingredients"][line].update(name=name, quote=quote)
    return FakeAI(servings=copied, foods={"foods": [{"name": name, "same_as": names.index(ours) + 1, "food_entry": None, "food_group": group,
                                                     "contains_meat": meat, "allergens": []}]})


async def review(api, item: dict) -> dict:
    return (await api.get(f"/imports/review/{item['id']}")).json()


async def aliases(api, name: str) -> list[str]:
    return next(i for i in (await api.get("/ingredients")).json() if i["name"] == name)["aliases"]


async def test_chicken_never_becomes_a_name_of_cooked_chicken(kitchen):  # noqa: F811
    assert hides_raw("chicken", "cooked chicken", "poultry") and hides_raw("salmon", "smoked salmon", "fish")
    assert not hides_raw("cooked chicken pieces", "cooked chicken", "poultry") and not hides_raw("chicken", "chicken breast", "poultry")
    await ingredient(kitchen, "cooked chicken", food_group="poultry", contains_meat=True, protein_g=29, kcal=165)

    async def make(quote: str) -> dict:
        ai = await matched(kitchen, "chicken", 0, quote, "cooked chicken", "poultry", meat=True)
        return (await run(kitchen, ai, transport=site("Chicken Rice Bake", 0, quote)))["items"][0]

    item = await make("300 g chicken, shredded")
    question = next(p for p in (await review(kitchen, item))["problems"] if p["check"] == "match")
    assert "Check that it is not raw" in question["text"]
    await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": question["key"]})
    assert (await kitchen.post("/imports/review/publish", json={"ids": [item["id"]]})).status_code == 200
    assert await aliases(kitchen, "cooked chicken") == []
    await kitchen.post(f"/recipes/{item['recipe_id']}/unpublish")
    await kitchen.delete(f"/recipes/{item['recipe_id']}")

    item = await make("300 g cooked chicken")
    assert not [p for p in (await review(kitchen, item))["problems"] if p["check"] == "match"], "The page itself says that it is cooked"


async def test_a_wrong_match_is_not_learned(kitchen):  # noqa: F811
    ai = await matched(kitchen, "basmati pearls", 1, "1 cup basmati pearls", "salt", "grain")
    item = (await run(kitchen, ai, transport=site("Chicken Rice Bake", 1, "1 cup basmati pearls")))["items"][0]
    detail = await review(kitchen, item)
    question = next(p for p in detail["problems"] if p["check"] == "match")
    ids, data = {i["name"]: i["id"] for i in (await kitchen.get("/ingredients")).json()}, detail["recipe"]["data"]
    for lines in (data["ingredients"], *(s["ingredients"] for s in data["steps"])):
        for line in lines:
            if line["ingredient_id"] == ids["salt"]:
                line.update(ingredient_id=ids["white rice"], amount=None, unit=None)
    assert (await kitchen.put(f"/recipes/{item['recipe_id']}", json=data)).status_code == 200
    assert next(p for p in (await review(kitchen, item))["problems"] if p["key"] == question["key"])["solved"]
    await kitchen.post(f"/imports/review/{item['id']}/solve", json={"key": question["key"]})
    assert await aliases(kitchen, "salt") == []


async def test_a_failed_change_goes_back_to_review(kitchen):  # noqa: F811
    item = (await run(kitchen, FakeAI(differences=WRONG)))["items"][0]
    before = await review(kitchen, item)
    for _ in range(2):
        await kitchen.post(f"/imports/review/{item['id']}/change", json={"wish": "Rice first"})
        await work(FakeAI(dish=[AIBadAnswer("no")] * 3))
        after = await review(kitchen, item)
        assert after["cards"] == before["cards"] and len(after["problems"]) == len(before["problems"]) + 1
    assert "could not make the change" in after["problems"][-1]["text"]
    refused = await kitchen.post(f"/recipes/{item['recipe_id']}/publish")
    assert refused.status_code == 422 and "still has open problems" in refused.json()["detail"]
    await kitchen.post(f"/imports/review/{item['id']}/change", json={"wish": "Rice first"})
    await work(FakeAI())
    assert not [p for p in (await review(kitchen, item))["problems"] if p["check"] == "change"]


def answer_with_marks(*marked: int) -> dict:
    answer = cards()
    for number in marked:
        answer["cards"][number - 1] = {"title": f"KEEP {number}", "text": "", "done_when": None, "from_steps": [], "ingredients": []}
    return answer


async def test_ai_keeps_the_cards_that_a_person_edited(kitchen):  # noqa: F811
    item = (await run(kitchen, FakeAI()))["items"][0]
    data = (await review(kitchen, item))["recipe"]["data"]
    data["steps"][0].update(instruction="Fry the chicken for 9 minutes, my way.", duration_seconds=540, image_url="/media/mine.webp")
    data = (await kitchen.put(f"/recipes/{item['recipe_id']}", json=data)).json()["data"]

    change = f"/imports/review/{item['id']}/change"
    for wish in ("Make card 3 shorter", "Make card 3 even shorter"):  # The second time the card still belongs to the person.
        await kitchen.post(change, json={"wish": wish})
        refused = await kitchen.put(f"/recipes/{item['recipe_id']}", json={**data, "description": "Edited meanwhile."})
        assert refused.status_code == 422 and "AI is writing" in refused.json()["detail"]
        answer = answer_with_marks(1)
        answer["cards"][2]["text"] = "Add salt." if "even" in wish else "Add salt to taste."
        ai = FakeAI(dish=answer)
        await work(ai)
        assert "- KEEP 1: " in next(p for p in ai.prompts if wish in p) and "my way" in next(p for p in ai.prompts if wish in p)
        steps = (await kitchen.get(f"/recipes/{item['recipe_id']}")).json()["data"]["steps"]
        assert steps[0] == data["steps"][0], "Words, timer, photo and id"
        assert steps[1]["id"] == data["steps"][1]["id"], "A card that stays the same keeps its photo and translation"
        assert steps[2]["instruction"] == answer["cards"][2]["text"]
        assert not [p for p in (await review(kitchen, item))["problems"] if p.get("card") == 1]

    await kitchen.post(change, json={"wish": "Make it nicer"})
    await work(FakeAI())  # AI leaves out the mark, also when it is asked again.
    detail = await review(kitchen, item)
    assert detail["recipe"]["data"]["steps"] == steps and "left out a card that you wrote" in detail["problems"][-1]["text"]

    await kitchen.post(change, json={"wish": "Make card 1 simpler"})
    await work(FakeAI())
    assert (await review(kitchen, item))["recipe"]["data"]["steps"][0]["instruction"] == "Warm the oil. Brown the chicken for 5–7 minutes."


async def test_ai_keeps_added_and_deleted_cards(kitchen):  # noqa: F811
    item = (await run(kitchen, FakeAI()))["items"][0]
    data = (await review(kitchen, item))["recipe"]["data"]
    mine = {"title": "Set the table", "instruction": "Put 2 plates on the table.", "ingredients": []}
    data["steps"] = [data["steps"][0], mine, data["steps"][1]]
    await kitchen.put(f"/recipes/{item['recipe_id']}", json=data)
    await kitchen.post(f"/imports/review/{item['id']}/change", json={"wish": "Simpler words"})
    answer = answer_with_marks(2)
    answer["cards"] = [answer["cards"][0], answer["cards"][1], cards()["cards"][1]]
    ai = FakeAI(dish=answer)
    await work(ai)
    prompt = next(p for p in ai.prompts if "Simpler words" in p)
    assert "- KEEP 2: Set the table" in prompt and "- Season:" not in prompt
    steps = (await review(kitchen, item))["recipe"]["data"]["steps"]
    assert [s["title"] for s in steps] == ["Brown the chicken", "Set the table", "Bake it"] and steps[1]["instruction"] == mine["instruction"]


def test_card_numbers_in_a_wish():
    assert named_cards("Make cards 1 and 3-5 shorter, and step 7 too. Bake 20 minutes.") == {1, 3, 4, 5, 7}
    assert named_cards("Shorter titles") == set()


def offline(request):
    raise httpx.ConnectError("no internet")


async def test_without_internet_a_dish_waits(kitchen):  # noqa: F811
    result = await run(kitchen, FakeAI(), transport=offline)
    assert result["items"][0]["state"] == "waiting" and "no internet" in result["items"][0]["message"]
    await work(FakeAI())
    assert (await kitchen.get(f"/imports/{result['id']}")).json()["items"][0]["state"] == "ready"


async def test_without_internet_no_dish_of_the_sites_is_lost(kitchen):  # noqa: F811
    async with AsyncAdminSessionLocal() as db:
        db.add_all(Site(name=s, status="ready") for s in PAGES)
        await db.flush()
        db.add_all(SitePage(url=f"https://{s}/chicken-rice-bake", site=s, dish=dish_of("Chicken rice bake")[0], name="Chicken rice bake") for s in PAGES)
        await db.commit()
    with pytest.raises(NoInternet):
        await CatalogueReader(AsyncSessionLocal, AsyncAdminSessionLocal, PageReader(httpx.MockTransport(offline))).next()
    async with AsyncAdminSessionLocal() as db:
        assert (await db.execute(select(DishPreview.dish))).all() == []


async def test_claude_that_cannot_be_reached_is_not_a_bad_answer(monkeypatch):
    for text in ("API Error: Unable to connect to API (ECONNREFUSED)", 'API Error: 529 {"type":"overloaded_error"}', "API Error: Connection error."):
        with pytest.raises(AIUnavailable, match="cannot be reached"):
            claude_code.read_output(f'{{"is_error": true, "result": "{re.sub(chr(34), "", text)}"}}', "")

    def slow(command, **more):
        raise claude_code.subprocess.TimeoutExpired(command, 1)
    monkeypatch.setattr(claude_code, "find_program", lambda: "claude")
    monkeypatch.setattr(claude_code.subprocess, "run", slow)
    for online, error in ((True, AIBadAnswer), (False, AIUnavailable)):
        monkeypatch.setattr(claude_code, "reachable", lambda online=online: online)
        with pytest.raises(error):
            await claude_code.ClaudeCode("x").answer(Question("", "", {}), 1)


async def test_a_local_model_does_not_block_the_queue(kitchen):  # noqa: F811
    class Local(FakeAI):
        async def answer(self, question, timeout):
            if question.web_search:
                messages(question, "Ollama")
            return await super().answer(question, timeout)

    async with AsyncAdminSessionLocal() as db:
        db.add_all(Site(name=s, status="ready") for s in PAGES)
        await db.flush()
        db.add_all(SitePage(url=f"https://{s}/recipe", site=s, dish=dish_of("Chicken rice bake")[0], name="Chicken rice bake") for s in PAGES)
        await db.commit()
    items = (await run(kitchen, Local(), "Tomato soup", "Chicken rice bake"))["items"]
    assert items[0]["state"] == "failed" and "cannot search the web" in items[0]["message"]
    assert items[1]["state"] == "ready", items[1]["message"]


async def test_the_worker_survives_a_database_error(kitchen, monkeypatch):  # noqa: F811
    monkeypatch.setattr(worker_module, "RESTART_WAIT", 0.1)
    transport = httpx.MockTransport(web)

    async def text_ai(key=None):
        return TextAI(FakeAI(), AsyncAdminSessionLocal)

    worker, asked = Worker(PageReader(transport), PhotoFinder(transport), text_ai, VideoFinder(transport)), 0
    take = worker.take

    async def breaks_once():
        nonlocal asked
        asked += 1
        if asked == 1:
            raise OperationalError("SELECT", {}, Exception("The database is away"))
        return await take()

    worker.take = breaks_once
    batch = (await kitchen.post("/imports", json={"lines": ["Chicken rice bake"]})).json()["id"]
    task = asyncio.create_task(worker.keep_running())
    try:
        for _ in range(100):
            await asyncio.sleep(0.1)
            async with AsyncAdminSessionLocal() as db:
                if (await db.execute(select(ImportItem.status).where(ImportItem.batch_id == batch))).scalar_one() == "review":
                    break
        else:
            pytest.fail("The dish was never made")
        assert not await Worker(PageReader(transport)).run(), "The lock is held again, so there is still only one worker"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
