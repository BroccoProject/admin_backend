"""Looks for photos that may be used for free, also in an app that earns money.

All of them come from Wikimedia Commons. Other services only repeat what somebody typed in, and nobody checks it.
"""
import asyncio
import html
import io
import re

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from domain.exceptions import InvalidInputError
from domain.recipes.matching import SPELLINGS, dish_words, tokens
from infrastructure.ai.base import AIBadAnswer, AIUnavailable
from infrastructure.storage import MAX_BYTES, save_photo
from services.pipeline import forms
from services.pipeline.pages import PageError, refuse_private

HEADERS = {"User-Agent": "recipe-photo-finder/1.0"}
MIN_SIDE = 700
AT_MOST = 8

FREE = ("cc0", "cc by", "public domain", "pdm")
REVIEWED = re.compile(r"\breviewed by\b|\blicense reviewed\b|\bflickr upload bot\b", re.I)
DOUBTED = re.compile(r"\breview needed\b|\bdeletion\b|\bunfree\b|\bdisputed\b|\bbad licen[sc]e\b|\b(?:no|missing|unclear) (?:source|permission|licen[sc]e|author)\b", re.I)

# How something is cooked is rarely in the name of a photo.
HOW = {"air", "fryer", "seared", "slow", "cooker", "instant", "oven", "skillet", "stovetop"}
NOT_A_MEAL = {"ingredient", "raw", "market", "supermarket", "menu", "package", "packaging", "packet", "dough", "sign", "logo", "drawing", "leftover"}


class Busy(Exception):
    """The service did not answer. Trying again later helps."""


def _text(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value or ""))).strip()[:120]


def certain(photo: dict) -> bool:
    """Free to use and change, and either the uploader's own photo or one whose licence was checked on Wikimedia."""
    licence = photo["license"].lower()
    free = licence.startswith(FREE) and not {"nc", "nd"} & set(re.split(r"[\s-]+", licence))
    marks = " | ".join(photo["marks"])
    return bool(free and not DOUBTED.search(marks) and (REVIEWED.search(marks) or photo["origin"].lower().startswith("own work")))


def name_words(dish: str) -> set[str]:
    words = dish_words(re.split(r"\s+with\s+", dish, flags=re.I)[0])
    return words - HOW or words


def shows(photo: dict, dish: str) -> bool:
    """Large enough, and named after the dish."""
    title = dish_words(photo["title"])
    return bool(photo["kind"] in ("image/jpeg", "image/png", "image/webp") and photo["url"] and photo["page"] and photo["side"] >= MIN_SIDE and name_words(dish) <= title and not NOT_A_MEAL & set(tokens(photo["title"])))


def other_spelling(search: str) -> str:
    """"Turkey chili" for "Turkey chilli". Wikimedia only finds what is written the same way."""
    other = {**{ours: theirs for theirs, ours in reversed(SPELLINGS.items())}, **SPELLINGS}
    return " ".join(other.get(w.lower()) or other.get(w.lower().removesuffix("s")) or w for w in search.split())


class PhotoFinder:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=20, headers=HEADERS, transport=self.transport)

    async def _search(self, client: httpx.AsyncClient, words: str) -> list[dict]:
        params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": 6, "gsrlimit": 50, "gsrsearch": words,
                  "prop": "imageinfo|categories", "cllimit": 500, "iiprop": "url|extmetadata|size|mime", "iiurlwidth": 960,
                  "iiextmetadatafilter": "LicenseShortName|Artist|Credit"}
        for wait in (2, 5, 10, 0):
            try:
                response = await client.get("https://commons.wikimedia.org/w/api.php", params=params)
                data = response.raise_for_status().json()
                if "error" not in data:
                    break
            except (httpx.HTTPError, ValueError):
                pass
            if self.transport is None:
                await asyncio.sleep(wait)  # "Search is currently too busy" happens often and passes quickly.
        else:
            raise Busy
        found = []
        for page in sorted((data.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99)):
            info = (page.get("imageinfo") or [{}])[0]
            meta = {key: _text(value.get("value", "")) for key, value in info.get("extmetadata", {}).items()}
            found.append({"title": page["title"].removeprefix("File:").rsplit(".", 1)[0], "url": info.get("thumburl"), "page": info.get("descriptionurl"),
                          "credit": meta.get("Artist") or "Wikimedia Commons", "license": meta.get("LicenseShortName", ""), "origin": meta.get("Credit", ""),
                          "kind": info.get("mime"), "side": min(info.get("width", 0), info.get("height", 0)),
                          "marks": [c["title"].removeprefix("Category:") for c in page.get("categories", [])]})
        return found

    async def find(self, dish: str) -> list[dict]:
        """Photos that are named after the dish and that we may certainly use. Raises Busy."""
        words = name_words(dish)
        search = " ".join(w for w in dish.split() if set(tokens(w)) and dish_words(w) <= words) or dish
        if len(words) == 1 and dish_words(dish) != words:  # "air fryer salmon": only "salmon" would mostly find living ones.
            search += " (dish OR plated OR cooked OR dinner OR grilled OR baked)"
        async with self._client() as client:
            for text in dict.fromkeys((search, other_spelling(search))):
                found = [p for p in await self._search(client, text) if certain(p) and shows(p, dish)]
                if found:
                    break
        return [{k: p[k] for k in ("title", "url", "page", "credit", "license")} for p in found[:AT_MOST]]

    async def load(self, photo: dict) -> bytes:
        url = photo["url"]
        try:
            async with self._client() as client:
                for _ in range(4):
                    if self.transport is None:
                        await refuse_private(url)
                    response = await client.get(url)
                    if not response.has_redirect_location:
                        break
                    url = str(response.next_request.url)
            return response.raise_for_status().content[:MAX_BYTES + 1]
        except (httpx.HTTPError, PageError):
            raise InvalidInputError("This photo cannot be loaded any more. Choose another one.") from None

    async def save(self, photo: dict, content: bytes | None = None) -> dict:
        """Copies the photo, because linking to other servers is slow and can stop working."""
        stored = await asyncio.to_thread(save_photo, content or await self.load(photo))
        return {"image_url": stored, "image_source_url": photo["page"], "image_credit": photo["credit"], "image_license": photo["license"]}

    async def thumbnail(self, dish: str, ingredients: list[str], ask) -> dict:
        """Photos for a dish, and the best one of them if AI saw that it really shows the dish."""
        result = {"text": "The photo service is busy, so the panel tries again by itself", "candidates": [], "chosen": None, "busy": True}
        try:
            found = await self.find(dish)
        except Busy:
            return result
        result |= {"busy": False, "candidates": found, "text": "No free photo found"}
        if not found:
            return result
        # One after the other, because Wikimedia refuses many downloads at once.
        photos = []
        for photo in found:
            try:
                photos.append((photo, await self.load(photo)))
            except InvalidInputError:
                continue
        picture = await asyncio.to_thread(grid, [content for _, content in photos])
        good: list[int] = []
        if picture:
            try:
                answer = await ask(forms.GoodPhotos, "photo", forms.LOOK, f"Dish: {dish}\nMain ingredients: {', '.join(ingredients)}", picture=picture)
                good = [n - 1 for n in dict.fromkeys(answer.good) if 1 <= n <= len(photos)]
            except (AIUnavailable, AIBadAnswer):
                pass  # Then a person chooses.
        result["text"] = f"{len(found)} free photo{'s' * (len(found) != 1)} found, " + (f"{len(good)} show the dish" if good else "but none clearly shows the dish")
        for number in good:
            try:
                result["chosen"] = await self.save(*photos[number])
                break
            except InvalidInputError:
                continue
        best = [photos[n][0] for n in good]
        return result | {"candidates": [*best, *(p for p in found if p not in best)]}


def grid(photos: list[bytes]) -> bytes | None:
    """All photos in one picture with numbers, so AI can compare them in one look."""
    width, height, columns = 480, 360, 4
    if not photos:
        return None
    rows = -(-len(photos) // columns)
    sheet = Image.new("RGB", (width * min(len(photos), columns), height * rows), "white")
    draw, font = ImageDraw.Draw(sheet), ImageFont.load_default(44)
    for index, content in enumerate(photos):
        x, y = index % columns * width, index // columns * height
        try:
            sheet.paste(ImageOps.contain(Image.open(io.BytesIO(content)).convert("RGB"), (width - 8, height - 8)), (x, y))
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            pass  # The place stays empty, and an empty place never shows a dish.
        draw.rectangle((x, y, x + 58, y + 54), fill="black")
        draw.text((x + 16, y), str(index + 1), fill="white", font=font)
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=80)
    return out.getvalue()
