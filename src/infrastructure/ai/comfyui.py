"""Makes pictures with ComfyUI on a PC with a graphics card.

The workflow comes from ComfyUI itself (menu File, "Export Workflow (API)"), so it fits any model and any card. The words {prompt} in it
are replaced by the description, and every seed by a new number.
"""
import asyncio
import json
import time

import httpx

from infrastructure.ai.base import AIBadAnswer, AIUnavailable

PLACEHOLDER = "{prompt}"
LONGEST = 900  # seconds. The first picture also loads the model.


def read_workflow(text: str) -> dict:
    """Raises ValueError with a message that says what to do."""
    try:
        nodes = json.loads(text)
    except ValueError:
        raise ValueError("The workflow is not complete. Copy the whole file.") from None
    if not isinstance(nodes, dict) or not nodes or not all(isinstance(n, dict) and "class_type" in n and isinstance(n.get("inputs"), dict) for n in nodes.values()):
        raise ValueError("This is not the API format. In ComfyUI choose File, then 'Export Workflow (API)'.")
    if not any(PLACEHOLDER in value for node in nodes.values() for value in node["inputs"].values() if isinstance(value, str)):
        raise ValueError("Write {prompt} into the prompt field in ComfyUI and export the workflow again.")
    return nodes


def fill_in(nodes: dict, description: str, seed: int) -> dict:
    def value(name, old):
        if isinstance(old, str):
            return old.replace(PLACEHOLDER, description)
        # A seed that comes from another node is a list and stays.
        return seed if name in ("seed", "noise_seed") and isinstance(old, int) else old

    return {key: {**node, "inputs": {name: value(name, old) for name, old in node["inputs"].items()}} for key, node in nodes.items()}


class ComfyUI:
    def __init__(self, base_url: str, workflow: str, transport: httpx.AsyncBaseTransport | None = None, pause: float = 1):
        self.base_url, self.nodes, self.transport, self.pause = base_url.rstrip("/"), read_workflow(workflow), transport, pause

    async def make(self, description: str, seed: int) -> bytes:
        async with httpx.AsyncClient(base_url=self.base_url, timeout=30, transport=self.transport) as client:
            try:
                started = await client.post("/prompt", json={"prompt": fill_in(self.nodes, description, seed)})
                if started.is_error:
                    raise AIBadAnswer(f"ComfyUI does not accept the workflow: {self._reason(started)}")
                picture = await self._wait(client, started.json()["prompt_id"])
                response = await client.get("/view", params={key: picture.get(key, "") for key in ("filename", "subfolder", "type")}, timeout=60)
                response.raise_for_status()
                return response.content
            except (httpx.TransportError, httpx.HTTPStatusError):
                raise AIUnavailable("ComfyUI cannot be reached. Is the PC with the graphics card on?") from None
            except (KeyError, ValueError):
                raise AIBadAnswer("ComfyUI gave an answer that the panel does not understand.") from None

    async def _wait(self, client: httpx.AsyncClient, prompt_id: str) -> dict:
        end = time.monotonic() + LONGEST
        while time.monotonic() < end:
            response = await client.get(f"/history/{prompt_id}")
            response.raise_for_status()
            if job := response.json().get(prompt_id):
                status = job.get("status") or {}
                if status.get("status_str") == "error":
                    details = next((data for name, data in status.get("messages", []) if name == "execution_error"), {})
                    raise AIBadAnswer(f"ComfyUI stopped: {str(details.get('exception_message') or 'no reason given').strip()[:300]}")
                pictures = [p for output in job.get("outputs", {}).values() for p in output.get("images", [])]
                if pictures:
                    return next((p for p in pictures if p.get("type") == "output"), pictures[0])
                raise AIBadAnswer("The workflow made no picture. It needs a 'Save Image' node.")
            await asyncio.sleep(self.pause)
        raise AIBadAnswer("ComfyUI needed more than 15 minutes for one picture.")

    @staticmethod
    def _reason(response: httpx.Response) -> str:
        try:
            answer = response.json()
            errors = [e.get("details") or e.get("message") for node in (answer.get("node_errors") or {}).values() for e in node.get("errors", [])]
            return "; ".join(filter(None, errors))[:300] or answer["error"]["message"]
        except (ValueError, KeyError, TypeError, AttributeError):
            return f"error {response.status_code}"
