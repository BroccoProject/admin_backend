"""Step photos, with a stand-in for ComfyUI that behaves like the real one."""
import io
import json

import httpx
import pytest
from PIL import Image

from domain.exceptions import InvalidInputError
from helpers import changed, recipe
from infrastructure import storage
from infrastructure.ai.base import AIBadAnswer, AIUnavailable
from infrastructure.ai.comfyui import ComfyUI, fill_in, read_workflow
from infrastructure.ai.service import TextAI
from infrastructure.database.connection_admin import AsyncAdminSessionLocal
from services.recipes.videos import search
from services.settings.settings_service import SettingsService
from services.step_photos.step_photo_service import StepPhotoQueue

WORKFLOW = json.dumps({
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "Photo. {prompt}", "clip": ["1", 0]}},
    "7": {"class_type": "RandomNoise", "inputs": {"noise_seed": 5}},
    "8": {"class_type": "KSampler", "inputs": {"seed": ["7", 0], "steps": 4}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": "x"}},
})


def picture(colour="red") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (800, 600), colour).save(out, "PNG")
    return out.getvalue()


class FakeComfy:
    """Answers "not ready yet" once, like the real one while it draws."""

    def __init__(self, error=None, refuse=False, off=False):
        self.error, self.refuse, self.off, self.asked, self.sent = error, refuse, off, 0, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.off:
            raise httpx.ConnectError("off")
        path = request.url.path
        if path == "/prompt":
            self.sent.append(json.loads(request.content)["prompt"])
            if self.refuse:
                return httpx.Response(400, json={"error": {"message": "invalid"}, "node_errors": {"1": {"errors": [{"details": "model.safetensors not in list"}]}}})
            return httpx.Response(200, json={"prompt_id": "p1", "number": 1})
        if path == "/history/p1":
            self.asked += 1
            if self.asked == 1:
                return httpx.Response(200, json={})
            if self.error:
                return httpx.Response(200, json={"p1": {"outputs": {}, "status": {"status_str": "error", "messages": [["execution_start", {}], ["execution_error", {"exception_message": self.error}]]}}})
            images = [{"filename": "t.png", "subfolder": "", "type": "temp"}, {"filename": "a.png", "subfolder": "s", "type": "output"}]
            return httpx.Response(200, json={"p1": {"outputs": {"9": {"images": images}}, "status": {"status_str": "success"}}})
        assert path == "/view" and dict(request.url.params) == {"filename": "a.png", "subfolder": "s", "type": "output"}
        return httpx.Response(200, content=picture())

    def queue(self) -> StepPhotoQueue:
        return StepPhotoQueue(AsyncAdminSessionLocal, SettingsService(AsyncAdminSessionLocal), lambda url, workflow: ComfyUI(url, workflow, httpx.MockTransport(self), pause=0))


@pytest.fixture
def ai(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "FOLDER", tmp_path)

    class FakeAI:
        key, model, prompts = "fake", "fake-1", []

        async def answer(self, question, timeout):
            self.prompts.append(question.prompt)
            return {"pictures": [{"step": 1, "shows": "Pasta in a tall pot."}, {"step": 2, "shows": "Brown chicken in a black pan."}]}
    fake = FakeAI()
    fake.prompts = []

    async def text_ai(self, key=None):
        return TextAI(fake, AsyncAdminSessionLocal)
    monkeypatch.setattr(SettingsService, "text_ai", text_ai)
    return fake


def test_the_workflow_must_be_usable():
    for text, message in (("{", "whole file"), ('{"nodes": [], "links": []}', "API format"), (WORKFLOW.replace("{prompt}", "a cat"), "{prompt}")):
        with pytest.raises(ValueError, match=message):
            read_workflow(text)


def test_description_and_seed_are_filled_in_and_nothing_else():
    nodes = read_workflow(WORKFLOW)
    filled = fill_in(nodes, 'A "red" pan', 99)
    assert filled["6"]["inputs"] == {"text": 'Photo. A "red" pan', "clip": ["1", 0]}
    assert filled["7"]["inputs"] == {"noise_seed": 99} and filled["8"] == nodes["8"] and filled["9"] == nodes["9"]


@pytest.mark.parametrize("comfy, error, message", [
    (FakeComfy(error="Out of memory"), AIBadAnswer, "Out of memory"), (FakeComfy(refuse=True), AIBadAnswer, "not in list"), (FakeComfy(off=True), AIUnavailable, "graphics card"),
])
async def test_problems_have_a_clear_message(comfy, error, message):
    with pytest.raises(error, match=message):
        await ComfyUI("http://pc:8188", WORKFLOW, httpx.MockTransport(comfy), pause=0).make("x", 1)


async def test_from_description_to_an_approved_photo(api, ai):
    detail = await recipe(api)
    address = f"/recipes/{detail['id']}/step-photos"
    steps = (await api.post(f"{address}/describe")).json()["steps"]
    assert [s["description"] for s in steps] == ["Pasta in a tall pot.", "Brown chicken in a black pan."]
    ids = [s["id"] for s in steps]
    refused = await api.post(f"{address}/create", json={"steps": ids})
    assert refused.status_code == 422 and "Connect ComfyUI" in refused.json()["detail"]
    assert (await api.patch("/connections/comfyui", json={"workflow": '{"nodes": []}'})).status_code == 422
    assert (await api.patch("/connections/comfyui", json={"workflow": WORKFLOW})).status_code == 200

    await api.post(f"{address}/create", json={"steps": ids[:1]})
    comfy = FakeComfy()
    assert await comfy.queue().next() == 0
    assert "Pasta in a tall pot. Realistic photo" in comfy.sent[0]["6"]["inputs"]["text"]
    step = (await api.get(address)).json()["steps"][0]
    assert step["status"] == "ready" and step["image_url"] is None  # Nobody approved it yet.

    used = (await api.post(f"{address}/{ids[0]}/use", json={"url": step["new_url"], "is_ai": True})).json()["steps"][0]
    assert (used["image_url"], used["image_is_ai"], used["new_url"], used["status"]) == (step["new_url"], True, None, "idle")
    assert (await api.get(f"/recipes/{detail['id']}")).json()["data"]["steps"][0]["image_is_ai"] is True
    assert (await api.post(f"{address}/{ids[0]}/use", json={"url": "https://evil.example/a.webp", "is_ai": False})).status_code == 422


async def test_changed_steps_get_a_new_description_and_others_keep_theirs(api, ai):
    detail = await recipe(api)
    address = f"/recipes/{detail['id']}/step-photos"
    first, second = [s["id"] for s in (await api.post(f"{address}/describe")).json()["steps"]]
    assert (await api.post(f"{address}/describe")).status_code == 422
    await api.put(f"{address}/{first}", json={"description": "My own words."})
    data = changed(detail)
    data["steps"][1]["instruction"] = "Grill the chicken."
    await api.put(f"/recipes/{detail['id']}", json=data)
    assert [s["outdated"] for s in (await api.get(address)).json()["steps"]] == [False, True]
    steps = (await api.post(f"{address}/describe")).json()["steps"]
    assert steps[0]["description"] == "My own words." and not steps[1]["outdated"] and "1. My own words." in ai.prompts[1]


async def test_queue_waits_for_the_pc_and_survives_a_crash(api, ai):
    address = f"/recipes/{(await recipe(api))['id']}/step-photos"
    steps = [s["id"] for s in (await api.post(f"{address}/describe")).json()["steps"]]
    await api.patch("/connections/comfyui", json={"workflow": WORKFLOW})
    await api.post(f"{address}/create", json={"steps": steps})

    async def states():
        return [s["status"] for s in (await api.get(address)).json()["steps"]]
    assert await FakeComfy(off=True).queue().next() == 60 and await states() == ["waiting", "waiting"]

    async def power_cut(*_):
        raise KeyboardInterrupt
    queue = FakeComfy().queue()
    queue.make = lambda *_: type("PC", (), {"make": power_cut})()
    with pytest.raises(KeyboardInterrupt):
        await queue.next()
    assert sorted(await states()) == ["running", "waiting"]
    await queue.start()
    assert await FakeComfy(error="Out of memory").queue().next() == 0 and await FakeComfy().queue().next() == 0
    assert sorted(await states()) == ["failed", "ready"]
    await api.post(f"{address}/create", json={"steps": steps})
    assert set((s["status"] for s in (await api.post(f"{address}/stop")).json()["steps"])) == {"idle"}


async def test_video_search():
    item = {"id": {"videoId": "dQw4w9WgXcQ"}, "snippet": {"title": "Mac &amp; cheese", "channelTitle": "Ann", "thumbnails": {"default": {"url": "https://i.ytimg.com/a.jpg"}}}}
    found = await search("mac and cheese", "key", httpx.MockTransport(lambda r: httpx.Response(200, json={"items": [item]})))
    assert found == [{"youtube_id": "dQw4w9WgXcQ", "title": "Mac & cheese", "channel": "Ann", "thumbnail_url": "https://i.ytimg.com/a.jpg"}]
    with pytest.raises(InvalidInputError, match="Pasting a link"):
        await search("mac and cheese", None)
    with pytest.raises(InvalidInputError, match="used up"):
        await search("mac and cheese", "key", httpx.MockTransport(lambda r: httpx.Response(403)))
