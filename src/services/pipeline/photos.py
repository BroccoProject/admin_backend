"""Looks for photos that may be used for free, also in an app that earns money."""
import asyncio
import html
import re

import httpx

from domain.exceptions import InvalidInputError
from domain.recipes.matching import dish_words, tokens
from infrastructure.storage import MAX_BYTES, save_photo
from services.pipeline.pages import PageError, refuse_private

HEADERS = {"User-Agent": "recipe-photo-finder/1.0"}
MIN_SIDE = 700


def _text(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()[:120]


async def _commons(client: httpx.AsyncClient, dish: str) -> list[dict]:
    params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6, "gsrlimit": 12, "gsrsearch": f"filetype:bitmap {dish}",
              "prop": "imageinfo", "iiprop": "url|extmetadata|size", "iiurlwidth": 960, "iiextmetadatafilter": "LicenseShortName|Artist"}
    for wait in (2, 5, 10, 0):
        data = (await client.get("https://commons.wikimedia.org/w/api.php", params=params)).json()
        if "error" not in data:
            break
        await asyncio.sleep(wait)  # "Search is currently too busy" happens often and passes quickly.
    else:
        raise httpx.HTTPError("too busy")
    pages = sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    found = []
    for page in pages:
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        found.append({"title": page["title"].removeprefix("File:").rsplit(".", 1)[0], "url": info.get("thumburl"), "page": info.get("descriptionurl"),
                      "credit": _text(meta.get("Artist", {}).get("value", "")) or "Wikimedia Commons",
                      "license": _text(meta.get("LicenseShortName", {}).get("value", "")), "side": min(info.get("width", 0), info.get("height", 0)),
                      "words": page["title"]})
    return found


async def _openverse(client: httpx.AsyncClient, dish: str) -> list[dict]:
    response = await client.get("https://api.openverse.org/v1/images/", params={
        "q": dish, "license_type": "commercial,modification", "page_size": 15, "mature": "false"})
    response.raise_for_status()
    names = {"cc0": "CC0", "pdm": "Public domain"}
    return [{"title": photo["title"] or "", "url": photo["url"], "page": photo["foreign_landing_url"], "credit": _text(photo.get("creator")) or photo["source"],
             "license": names.get(photo["license"]) or f"CC {photo['license'].upper()} {photo['license_version'] or ''}".strip(),
             "side": min(photo.get("width") or 0, photo.get("height") or 0),
             "words": f"{photo['title']} {' '.join(t['name'] for t in photo.get('tags') or [] if t.get('accuracy') is None)}"}
            for photo in response.json()["results"]]


def usable(photo: dict, dish: str) -> bool:
    """Free to use and change, large enough, and named after the dish."""
    licence = photo["license"].lower()
    free = licence.startswith(("cc0", "cc by", "public domain", "pdm")) and not {"nc", "nd"} & set(re.split(r"[\s-]+", licence))
    wanted = dish_words(dish)
    named = len(wanted & set(tokens(photo["words"])))
    return bool(free and photo["url"] and photo["page"] and photo["side"] >= MIN_SIDE and named >= max(1, round(len(wanted) * 0.6)))


class PhotoFinder:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def find(self, dish: str, limit: int = 8) -> tuple[list[dict], bool]:
        """Photos, and whether all services answered."""
        async with httpx.AsyncClient(timeout=15, headers=HEADERS, transport=self.transport) as client:
            found, all_answered = {}, True
            short = re.split(r"\s+(?:with|and)\s+", dish)[0]
            # Openverse only allows 10 searches a day, so it is asked last.
            for service, words in dict.fromkeys(((_commons, dish), (_commons, short), (_openverse, dish))):
                if len(found) >= 3:
                    break
                try:
                    found |= {p["url"]: p for p in await service(client, words) if usable(p, words)}
                except (httpx.HTTPError, ValueError, KeyError):
                    all_answered = all_answered and service is _openverse
        return [{k: p[k] for k in ("title", "url", "page", "credit", "license")} for p in found.values()][:limit], all_answered

    async def save(self, photo: dict) -> dict:
        """Copies the photo, because linking to other servers is slow and can stop working."""
        url = photo["url"]
        try:
            async with httpx.AsyncClient(timeout=30, headers=HEADERS, transport=self.transport) as client:
                for _ in range(4):
                    if self.transport is None:
                        await refuse_private(url)
                    response = await client.get(url)
                    if not response.has_redirect_location:
                        break
                    url = str(response.next_request.url)
            response.raise_for_status()
        except (httpx.HTTPError, PageError):
            raise InvalidInputError("This photo cannot be loaded any more. Choose another one.") from None
        stored = await asyncio.to_thread(save_photo, response.content[:MAX_BYTES + 1])
        return {"image_url": stored, "image_source_url": photo["page"], "image_credit": photo["credit"], "image_license": photo["license"]}
