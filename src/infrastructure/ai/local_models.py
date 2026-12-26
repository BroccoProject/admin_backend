"""Free models on your own computer: Ollama, and programs that use the OpenAI format such as LM Studio."""
import json

import httpx

from infrastructure.ai.base import AIBadAnswer, AIUnavailable, Question


async def post(url: str, body: dict, timeout: float, name: str) -> dict:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5)) as client:
            response = await client.post(url, json=body)
    except httpx.ConnectError:
        raise AIUnavailable(f"{name} is not running at {url}.") from None
    except httpx.TimeoutException:
        raise AIBadAnswer(f"{name} did not answer within {timeout:.0f} seconds.") from None
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise AIUnavailable(f"{name} cannot be reached: {error}") from None
    if response.status_code == 404:
        raise AIUnavailable(f"{name} does not have the model '{body['model']}'.")
    if response.is_error:
        raise AIBadAnswer(f"{name} answered with error {response.status_code}: {response.text[:200]}")
    try:
        return response.json()
    except json.JSONDecodeError:
        raise AIBadAnswer(f"{name} sent something that is not JSON.") from None


def parse(text: object, name: str) -> dict:
    try:
        answer = json.loads(text) if isinstance(text, str) else None
    except json.JSONDecodeError:
        answer = None
    if not isinstance(answer, dict):
        raise AIBadAnswer(f"{name} gave no usable answer.")
    return answer


def messages(question: Question, name: str) -> list[dict]:
    if question.web_search:
        raise AIUnavailable(f"{name} cannot search the web. Use Claude Code for this step, or paste a link.")
    if question.picture:  # Most small models cannot, and then they make something up.
        raise AIUnavailable(f"{name} is not used for looking at pictures.")
    return [{"role": "system", "content": question.system}, {"role": "user", "content": question.prompt}]


class Ollama:
    key = "ollama"

    def __init__(self, base_url: str, model: str):
        self.base_url, self.model = base_url.rstrip("/"), model

    async def answer(self, question: Question, timeout: float) -> dict:
        data = await post(f"{self.base_url}/api/chat", {
            "model": self.model, "messages": messages(question, "Ollama"), "format": question.schema,
            # A fixed seed and temperature 0: the same question gives the same answer.
            "stream": False, "options": {"temperature": 0, "seed": 1, "num_ctx": 16384},
        }, timeout, "Ollama")
        return parse((data.get("message") or {}).get("content"), "Ollama")


class OpenAICompatible:
    key = "openai_compatible"

    def __init__(self, base_url: str, model: str):
        self.base_url, self.model = base_url.rstrip("/"), model

    async def answer(self, question: Question, timeout: float) -> dict:
        name = "The local model"
        data = await post(f"{self.base_url}/chat/completions", {
            "model": self.model, "messages": messages(question, name), "temperature": 0, "seed": 1,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "answer", "strict": True, "schema": question.schema}},
        }, timeout, name)
        choices = data.get("choices") or [{}]
        return parse((choices[0].get("message") or {}).get("content"), name)
