import html
import re
from urllib.parse import parse_qs, urlparse

import httpx

from domain.exceptions import InvalidInputError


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


async def look_up(link: str) -> dict:
    """Title, channel and preview picture. YouTube gives these for free and without a key."""
    video, start = read_link(link)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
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
