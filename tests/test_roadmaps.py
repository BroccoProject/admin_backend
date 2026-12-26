"""Roadmaps: the rules, saving without losing anything, and AI that cannot break a rule."""
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from domain.roadmaps.rules import Dish, RoadmapInput, checks, shares_too_much
from helpers import changed, recipe
from infrastructure.ai.service import TextAI
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from infrastructure.database.models import Profile, RoadmapNode, UserCompletedNode
from services.settings.settings_service import SettingsService


async def published(api, *titles: str) -> list[str]:
    ids = [(await recipe(api, title))["id"] for title in titles]
    for i in ids:
        assert (await api.post(f"/recipes/{i}/publish")).status_code == 200
    return ids


def plan(*stages: list, title="Quick chicken", missing=()):
    return {"title": title, "goal": "Cook chicken in 25 minutes.", "missing": list(missing),
            "stages": [{"name": f"Part {i}", "dishes": list(dishes)} for i, dishes in enumerate(stages, 1)]}


@pytest.fixture
def ai(monkeypatch):
    """Answers with the plans in this list, one after the other."""
    class FakeAI:
        key, model, plans, prompts = "fake", "fake-1", [], []

        async def answer(self, question, timeout):
            self.prompts.append(question.prompt)
            return self.plans.pop(0)

    fake = FakeAI()
    fake.plans, fake.prompts = [], []

    async def text_ai(self, key=None):
        return TextAI(fake, AsyncAdminSessionLocal)
    monkeypatch.setattr(SettingsService, "text_ai", text_ai)
    return fake


def numbers(prompt: str) -> dict[str, int]:
    """Dish name to its number in the prompt."""
    lines = [line.split(" | ")[0].split(". ", 1) for line in prompt.split("Dishes:\n")[1].splitlines() if ". " in line]
    return {name: int(number) for number, name in lines if number.isdigit()}


def test_two_roadmaps_share_at_most_a_quarter():
    a = [uuid4() for _ in range(12)]
    assert not shares_too_much(set(a[:3]), set(a[2:5]))  # One dish is always fine.
    assert shares_too_much(set(a[:4]), set(a[2:6]))
    assert not shares_too_much(set(a[:8]), {*a[6:8], *(uuid4() for _ in range(6))})  # 2 of 8


def test_every_rule_names_its_problem():
    a, b, c = uuid4(), uuid4(), uuid4()
    dishes = {a: Dish("A", "Master Chef", "beef"), b: Dish("B", "Beginner", "beef"), c: Dish("C", "Beginner", "beef", published=False)}
    data = RoadmapInput(title="Beef", stages=[{"name": "One", "dishes": [a]}, {"name": "", "dishes": [b, c]}, {"name": "Three", "dishes": []}])
    found = {c["key"]: c["problem"] for c in checks(data, dishes, [("Other", {a, b})])}
    assert found == {
        "details": "Missing: goal, name of stage 2", "stages": "No dish yet in 'Three'", "published": "Still a draft: C",
        "shared": "Shares 2 dishes with 'Other'. At most a quarter should be the same", "harder": "Stage 2 is easier than the stage before",
        "choice": "Stage 2 only has beef",
    }


async def test_a_dish_that_stays_keeps_its_node_and_its_finished_mark(api, db):
    first, second, third = [(await recipe(api, title))["id"] for title in ("One", "Two", "Three")]
    created = (await api.post("/roadmaps", json={"title": "Basics", "stages": [{"name": "Start", "dishes": [first]}, {"name": "Next", "dishes": [second]}]})).json()

    async def nodes():
        return {str(n.recipe_id): n for n in (await db.execute(select(RoadmapNode).execution_options(populate_existing=True))).scalars()}
    before = {recipe_id: node.id for recipe_id, node in (await nodes()).items()}
    user = uuid4()
    db.add(Profile(id=user))
    await db.flush()
    db.add(UserCompletedNode(user_id=user, node_id=before[first]))
    await db.commit()

    data = {"title": "Basics", "goal": "", "stages": [{"name": "Start", "dishes": [third]}, {"name": "Next", "dishes": []}, {"name": "Last", "dishes": [first]}]}
    saved = (await api.put(f"/roadmaps/{created['id']}", json=data)).json()
    assert saved["data"] == data
    after = await nodes()
    assert set(after) == {first, third} and after[first].id == before[first]
    assert after[first].prerequisite_ids == [after[third].id] and after[first].map_column == 2
    assert (await db.execute(select(UserCompletedNode))).scalars().one().node_id == before[first]

    # The published app shows the name that is stored on the roadmap.
    detail = (await api.get(f"/recipes/{first}")).json()
    await api.put(f"/recipes/{first}", json=changed(detail, title="New name"))
    assert (await nodes())[first].title == "New name"


async def test_same_dish_twice_is_refused(api):
    dish = (await recipe(api))["id"]
    response = await api.post("/roadmaps", json={"title": "Twice", "stages": [{"dishes": [dish]}, {"dishes": [dish]}]})
    assert response.status_code == 422 and "twice" in response.json()["detail"]


async def test_only_finished_roadmaps_can_be_published(api):
    a, b, c = await published(api, "One", "Two", "Three")
    draft = (await recipe(api, "Four"))["id"]
    data = {"title": "Pasta", "goal": "Cook pasta.", "stages": [{"name": n, "dishes": [d]} for n, d in (("A", a), ("B", b), ("C", draft))]}
    address = f"/roadmaps/{(await api.post('/roadmaps', json=data)).json()['id']}"
    refused = await api.post(f"{address}/publish")
    assert refused.status_code == 422 and "Four" in refused.json()["detail"]

    data["stages"][2]["dishes"] = [c]
    await api.put(address, json=data)
    assert (await api.post(f"{address}/publish")).json()["status"] == "published"
    assert (await api.post(f"/recipes/{a}/unpublish")).status_code == 422
    data["stages"][2]["dishes"] = []
    assert (await api.put(address, json=data)).status_code == 422
    assert (await api.get(address)).json()["data"]["stages"][2]["dishes"] == [c]
    assert (await api.delete(address)).status_code == 204 and (await api.get("/roadmaps")).json() == []


async def test_ai_draft_is_checked_and_never_published(api, ai):
    ids = await published(api, "One", "Two", "Three", "Four")
    await recipe(api, "Not published")
    ai.plans = [plan([1, 99], [1, 2]), plan([1], [2], [3], missing=["Chicken pie", "Four"])]
    result = (await api.post("/roadmaps/draft", json={"wish": "chicken"})).json()
    assert "Not published" not in ai.prompts[0]
    assert "There is no dish 99" in ai.prompts[1] and "Dish 1 is locked in another stage or used twice" in ai.prompts[1]
    assert result["missing"] == ["Chicken pie"]  # "Four" exists already.
    saved = (await api.get(f"/roadmaps/{result['id']}")).json()
    assert saved["status"] == "draft" and [len(s["dishes"]) for s in saved["data"]["stages"]] == [1, 1, 1]
    assert {d for s in saved["data"]["stages"] for d in s["dishes"]} < set(ids) and all(c["ok"] for c in saved["checks"])


async def test_ai_keeps_locked_dishes_even_when_it_ignores_them(api, ai):
    ids = await published(api, "One", "Two", "Three", "Four")
    data = {"title": "Mine", "goal": "Mine.", "stages": [{"name": n, "dishes": [d]} for n, d in zip("ABC", ids)]}
    address = f"/roadmaps/{(await api.post('/roadmaps', json=data)).json()['id']}"

    async def answer(question, timeout):
        number = numbers(question.prompt)
        # Puts the locked dish into the last stage and renames everything.
        return plan([number["Four"]], [number["Two"]], [number["One"]], title="Other")
    ai.answer = answer
    result = (await api.post(f"{address}/improve", json={"data": data, "locked": [ids[0]]})).json()
    assert [s["name"] for s in result["stages"]] == ["A", "B", "C"]
    assert result["stages"][0]["dishes"] == [ids[0], ids[3]] and result["stages"][2]["dishes"] == []
    assert (await api.get(address)).json()["data"] == data  # Only a proposal.


async def test_ai_needs_published_dishes(api, ai):
    response = await api.post("/roadmaps/draft", json={"wish": "chicken"})
    assert response.status_code == 422 and "at least 3" in response.json()["detail"]


async def test_ideas_count_dishes_that_are_on_no_roadmap(api):
    ids = await published(api, *(f"Dish {i}" for i in range(7)))
    assert {"name": "One pan", "dishes": 7} in (await api.get("/roadmaps/ideas")).json()
    await api.post("/roadmaps", json={"title": "Map", "stages": [{"dishes": ids[:2]}]})
    assert (await api.get("/roadmaps/ideas")).json() == []
