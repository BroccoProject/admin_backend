"""Links to YouTube videos. Only title, channel and preview picture are saved, never the video."""
import asyncio
import html
import re
from urllib.parse import parse_qs, urlparse

import httpx

from domain.exceptions import InvalidInputError
from domain.recipes.matching import same_name

MOST = 3
COLLECTION = re.compile(r"\b\d+ (?:[\w-]+ ){0,5}(?:recipes|ways|meals|ideas|dinners|lunches|breakfasts)\b|\bmeal prep\b|\bcompilation\b|\basmr\b|\bmukbang\b|\breacts?\b", re.I)


def read_link(link: str) -> tuple[str, int]:
    """The id of the video and where it should start, from any kind of YouTube link."""
    url = urlparse(link.strip() if "//" in link else f"https://{link.strip()}")
    query, host = parse_qs(url.query), (url.hostname or "").removeprefix("www.").removeprefix("m.")
    video = ""
    if host == "youtu.be":
        video = url.path.strip("/")
    elif host in ("youtube.com", "youtube-nocookie.com"):
        found = re.match(r"/(?:shorts|embed|live)/([\w-]+)", url.path)
        video = query.get("v", [""])[0] or (found[1] if found else "")
    if not re.fullmatch(r"[\w-]{11}", video):
        raise InvalidInputError("This is not a link to a YouTube video.")
    start = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", (query.get("t") or query.get("start") or ["0"])[0])
    hours, minutes, seconds = (int(part or 0) for part in start.groups()) if start else (0, 0, 0)
    return video, hours * 3600 + minutes * 60 + seconds


async def search(words: str, key: str | None, transport: httpx.AsyncBaseTransport | None = None) -> list[dict]:
    """The best matches that may be shown in other apps. Nothing of this is stored: adding a video looks it up again without a key."""
    if not key:
        raise InvalidInputError("Searching needs a free YouTube key, see Connections and limits. Pasting a link always works.")
    try:
        async with httpx.AsyncClient(timeout=10, transport=transport) as client:
            response = await client.get("https://www.googleapis.com/youtube/v3/search", params={
                "part": "snippet", "type": "video", "videoEmbeddable": "true", "relevanceLanguage": "en", "safeSearch": "strict", "maxResults": 6,
                "q": words, "key": key})
    except httpx.HTTPError:
        raise InvalidInputError("YouTube cannot be reached right now.") from None
    if response.status_code == 403:
        raise InvalidInputError("YouTube refuses the key, or the searches for today are used up. Pasting a link still works.")
    if response.is_error:
        raise InvalidInputError(f"YouTube answered with error {response.status_code}. Check the key under Connections and limits.")
    return [{"youtube_id": item["id"]["videoId"], "title": html.unescape(item["snippet"]["title"]), "channel": html.unescape(item["snippet"]["channelTitle"]),
             "thumbnail_url": item["snippet"]["thumbnails"]["default"]["url"]} for item in response.json().get("items", [])]


async def look_up(link: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """Title, channel and preview picture. YouTube gives these for free and without a key."""
    video, start = read_link(link)
    try:
        async with httpx.AsyncClient(timeout=10, transport=transport) as client:
            response = await client.get("https://www.youtube.com/oembed",
                                        params={"url": f"https://www.youtube.com/watch?v={video}", "format": "json"})
    except httpx.HTTPError:
        raise InvalidInputError("YouTube cannot be reached right now.") from None
    if response.status_code in (401, 403):
        raise InvalidInputError("The owner of this video does not allow showing it in other apps.")
    if response.is_error:
        raise InvalidInputError("This video does not exist or is private.")
    data = response.json()
    return {"youtube_id": video, "title": data["title"], "channel": data.get("author_name"),
            "thumbnail_url": data.get("thumbnail_url"), "start_seconds": start, "note": None}


class VideoFinder:
    """Chooses videos without a person. YouTube itself says if a video exists, what it is called and who made it."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def search(self, dish: str, key: str) -> list[str]:
        return [f"https://youtu.be/{video['youtube_id']}" for video in await search(f"{dish} recipe", key, self.transport)]

    async def fitting(self, dish: str, links: list[str]) -> list[dict]:
        """The videos about this dish, in the same order. Pages also show their newest video, or one about their cookbook."""
        looked_up = await asyncio.gather(*(look_up(link, self.transport) for link in links[:8]), return_exceptions=True)
        found = {}
        for video in looked_up:
            if isinstance(video, InvalidInputError):  # Gone, private, or not allowed in other apps.
                continue
            if isinstance(video, BaseException):
                raise video
            if same_name(dish, video["title"]) and not COLLECTION.search(video["title"]):
                found.setdefault(video["youtube_id"], video)
        return list(found.values())[:MOST]
