"""Runs the Claude Code program that is installed and signed in on this computer, so it uses the normal plan."""
import asyncio
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

from infrastructure.ai.base import AIBadAnswer, AILimitReached, AIUnavailable, Question

LIMIT = re.compile(r"\b(usage|session|weekly|rate|hour|opus|sonnet)[ -]limit|limit (reached|will reset)|hit your limit|429", re.I)
SIGNED_OUT = re.compile(r"log ?in|logged out|authenticat|oauth|invalid api key|401", re.I)
# The fault of the connection or of the service, and not of the question.
OUTAGE = re.compile(r"connection (?:error|refused|reset|closed)|(?:unable|failed|could not) to connect|fetch failed|\b(?:ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN)\b"
                    r"|overloaded|api error:? \(?5\d\d|internal server error|service unavailable", re.I)
KEEP = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GIT_BASH_PATH"}


def clean_environment() -> dict[str, str]:
    """Without API keys or other providers, so a call can never end up on a bill."""
    return {k: v for k, v in os.environ.items() if k in KEEP or not k.startswith(("ANTHROPIC_", "CLAUDE"))}


def reachable() -> bool:
    if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"):
        return True  # Only the proxy knows.
    try:
        socket.create_connection(("api.anthropic.com", 443), timeout=5).close()
        return True
    except OSError:
        return False


def find_program() -> str:
    """The real program. On Windows, npm puts a batch file in front of it. That cuts everything off at the first line break,
    also the options that take away Claude's tools."""
    found = shutil.which("claude")
    if not found:
        raise AIUnavailable("Claude Code is not installed on this computer.")
    if Path(found).suffix.lower() in (".cmd", ".bat"):
        program = Path(found).parent / "node_modules/@anthropic-ai/claude-code/bin/claude.exe"
        if not program.exists():
            raise AIUnavailable("This installation of Claude Code cannot be used. Install it from claude.com/claude-code.")
        return str(program)
    return found


def read_output(stdout: str, stderr: str) -> dict:
    try:
        # With a picture there is one line for every event, and the last one is the answer.
        data = json.loads(stdout.strip().splitlines()[-1] if stdout.startswith('{"type":"system"') else stdout)
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    answer = data.get("structured_output")
    # "subtype" can say "success" for a failed call, so only is_error and the answer itself count.
    if isinstance(answer, dict) and not data.get("is_error"):
        return answer
    message = str(data.get("result") or stderr or stdout or "no output").strip()[:300]
    if data.get("is_error") or not data:
        if LIMIT.search(message):
            raise AILimitReached(f"The Claude limit is reached: {message}")
        if SIGNED_OUT.search(message):
            raise AIUnavailable(f"Claude Code is not signed in. Run 'claude' in a terminal once. ({message})")
        if OUTAGE.search(message):
            raise AIUnavailable(f"Claude cannot be reached: {message}")
    raise AIBadAnswer(f"Claude gave no usable answer: {message}")


class ClaudeCode:
    key = "claude_code"

    def __init__(self, model: str):
        self.model = model

    def command(self, question: Question) -> list[str]:
        tools = "WebSearch" if question.web_search else ""
        return [
            find_program(), "-p",
            # Web pages are part of the prompt. Without tools they cannot make Claude do anything here.
            "--tools", tools, *(["--allowedTools", tools] if tools else []),
            "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
            "--model", self.model, *(["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"] if question.picture else ["--output-format", "json"]),
            "--json-schema", json.dumps(question.schema), "--system-prompt", question.system,
        ]

    async def answer(self, question: Question, timeout: float) -> dict:
        command = self.command(question)
        folder = Path(tempfile.gettempdir()) / "brocco-claude"
        folder.mkdir(exist_ok=True)
        text = question.prompt
        if question.picture:
            source = {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(question.picture).decode()}
            content = [{"type": "image", "source": source}, {"type": "text", "text": text}]
            text = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"

        # A thread, because the event loop that uvicorn uses on Windows cannot start programs.
        def run() -> subprocess.CompletedProcess:
            return subprocess.run(command, input=text, capture_output=True, text=True, encoding="utf-8",
                                  env=clean_environment(), cwd=folder, timeout=timeout)

        try:
            done = await asyncio.to_thread(run)
        except subprocess.TimeoutExpired:
            if not await asyncio.to_thread(reachable):  # Without internet the program only waits.
                raise AIUnavailable("Claude cannot be reached. Is there internet?") from None
            raise AIBadAnswer(f"Claude did not answer within {timeout:.0f} seconds.") from None
        except OSError as error:
            raise AIUnavailable(f"Claude Code could not be started: {error}") from None
        return read_output(done.stdout, done.stderr)
