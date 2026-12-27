import json

import httpx
import pytest
from pydantic import BaseModel

from infrastructure.ai import claude_code
from infrastructure.ai.base import AIBadAnswer, AILimitReached, AIUnavailable, Question
from infrastructure.ai.local_models import Ollama, OpenAICompatible
from infrastructure.ai.service import TextAI, strict_schema
from infrastructure.database.connection_admin import AsyncAdminSessionLocal


class Card(BaseModel):
    title: str
    done_when: str | None = None


class Cards(BaseModel):
    cards: list[Card]


GOOD = {"cards": [{"title": "Boil", "done_when": None}]}
QUESTION = Question("system", "prompt", strict_schema(Cards))


class FakeAI:
    key, model = "fake", "fake-1"

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0

    async def answer(self, question, timeout):
        self.asked += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


async def ask(provider, prompt="p"):
    return await TextAI(provider, AsyncAdminSessionLocal).ask(Cards, task="t", version="1", system="s", prompt=prompt)


def test_schema_is_strict_and_keeps_a_field_called_title():
    card = strict_schema(Cards)["properties"]["cards"]["items"]
    assert card["required"] == ["title", "done_when"] and card["additionalProperties"] is False
    assert card["properties"]["title"] == {"type": "string"}


async def test_same_question_is_asked_once(admin_db):
    provider = FakeAI(GOOD)
    assert await ask(provider) == await ask(provider) == Cards.model_validate(GOOD)
    assert provider.asked == 1


async def test_bad_answers_are_tried_again_and_then_reported(admin_db):
    provider = FakeAI(AIBadAnswer("empty"), {"cards": "no"}, GOOD)
    assert (await ask(provider)).cards[0].title == "Boil"
    assert provider.asked == 3
    with pytest.raises(AIBadAnswer, match="Tried 3 times"):
        await ask(FakeAI(*[{"cards": "no"}] * 3), prompt="other")


async def test_a_limit_is_not_tried_again(admin_db):
    provider = FakeAI(AILimitReached("wait"), GOOD)
    with pytest.raises(AILimitReached):
        await ask(provider)
    assert provider.asked == 1


@pytest.mark.parametrize("output, error", [
    ({"is_error": True, "subtype": "success", "result": "Claude AI usage limit reached|1790000000"}, AILimitReached),
    ({"is_error": True, "result": "Not logged in · Please run /login"}, AIUnavailable),
    ({"is_error": False, "subtype": "success", "result": "Here you go!"}, AIBadAnswer),
    ({"is_error": True, "structured_output": GOOD, "result": "Overloaded"}, AIUnavailable),
])
def test_claude_failures_are_recognised(output, error):
    with pytest.raises(error):
        claude_code.read_output(json.dumps(output), "")


def test_claude_output():
    assert claude_code.read_output(json.dumps({"is_error": False, "structured_output": GOOD}), "") == GOOD
    with pytest.raises(AIBadAnswer):
        claude_code.read_output("", "crashed")


def test_claude_never_gets_a_key_or_other_tools(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setattr(claude_code.shutil, "which", lambda _: "claude")
    environment = claude_code.clean_environment()
    assert "ANTHROPIC_API_KEY" not in environment and "CLAUDE_CODE_USE_BEDROCK" not in environment
    command = claude_code.ClaudeCode("m").command(QUESTION)
    assert command[command.index("--tools") + 1] == ""


@pytest.fixture
def server(monkeypatch):
    """Answers requests to local models without a network."""
    original = httpx.AsyncClient

    def use(handler):
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    return use


async def test_local_models(server):
    server(lambda r: httpx.Response(200, json={"message": {"content": json.dumps(GOOD)}}))
    assert await Ollama("http://x", "m").answer(QUESTION, 5) == GOOD
    server(lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]}))
    with pytest.raises(AIBadAnswer):
        await OpenAICompatible("http://x/v1", "m").answer(QUESTION, 5)
    server(lambda r: httpx.Response(404))
    with pytest.raises(AIUnavailable, match="does not have the model"):
        await Ollama("http://x", "m").answer(QUESTION, 5)
    with pytest.raises(AIUnavailable, match="cannot search the web"):
        await Ollama("http://x", "m").answer(Question("s", "p", {}, web_search=True), 5)


async def test_connections_page(api):
    saved = await api.patch("/connections/youtube", json={"secret": "abc"})
    youtube = next(c for c in saved.json() if c["key"] == "youtube")
    assert youtube["has_secret"] and "secret" not in youtube
    assert (await api.patch("/connections/ollama", json={"base_url": "ftp://x"})).status_code == 422
    assert (await api.patch("/settings", json={"text_service": "ollama"})).json()["text_service"] == "ollama"
    assert (await api.patch("/settings", json={"recipes_per_day": 0})).status_code == 422
    assert (await api.patch("/settings", json={"recipes_per_day": 2000})).json()["recipes_per_day"] == 2000
    assert len((await api.get("/taxonomy")).json()["skills"]) == 10


def test_the_batch_file_of_npm_is_never_used(monkeypatch, tmp_path):
    """cmd.exe drops everything after a line break, so Claude would keep all its tools."""
    monkeypatch.setattr(claude_code.shutil, "which", lambda _: str(tmp_path / "claude.CMD"))
    with pytest.raises(AIUnavailable):
        claude_code.find_program()
    program = tmp_path / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
    program.parent.mkdir(parents=True)
    program.touch()
    assert claude_code.ClaudeCode("m").command(QUESTION)[0] == str(program)


async def test_a_search_is_never_remembered(admin_db):
    provider = FakeAI(GOOD, GOOD)
    for _ in range(2):
        await TextAI(provider, AsyncAdminSessionLocal).ask(Cards, task="t", version="1", system="s", prompt="p", web_search=True)
    assert provider.asked == 2
