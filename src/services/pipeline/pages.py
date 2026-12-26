"""Reads recipe pages. A site that does not allow it is left alone."""
import asyncio
import ipaddress
import re
import socket
from collections import defaultdict
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from recipe_scrapers import scrape_html

AGENT = "recipe-page-reader"
HEADERS = {"User-Agent": f"{AGENT}/1.0", "Accept": "text/html", "Accept-Language": "en"}
MAX_BYTES = 5_000_000
SECONDS_BETWEEN_REQUESTS = 2


class PageError(Exception):
    """The message says why a page cannot be used."""


def site_of(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


async def refuse_private(url: str) -> None:
    """Links come from search results and pasted text, so they must not reach this computer or the home network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PageError("This is not a web address")
    try:
        found = await asyncio.get_running_loop().getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        raise PageError("The site does not exist") from None
    if not all(ipaddress.ip_address(entry[4][0]).is_global for entry in found):
        raise PageError("This address is not on the public internet")


class PageReader:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.client = httpx.AsyncClient(timeout=15, headers=HEADERS, transport=transport)
        self.check_address = transport is None
        self._robots: dict[str, RobotFileParser] = {}
        self._one_per_site: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def _get(self, url: str) -> tuple[str, str]:
        for _ in range(6):
            if self.check_address:
                await refuse_private(url)
            try:
                async with self.client.stream("GET", url) as response:
                    if response.has_redirect_location:
                        url = urljoin(url, response.headers["location"])
                        continue
                    if response.is_error:
                        raise PageError(f"The site refused ({response.status_code})" if response.status_code in (401, 402, 403, 429, 451)
                                        else f"The page does not work ({response.status_code})")
                    content = b""
                    async for part in response.aiter_bytes():
                        content += part
                        if len(content) > MAX_BYTES:
                            raise PageError("The page is too large")
                    return url, content.decode(response.charset_encoding or "utf-8", "replace")
            except httpx.HTTPError:
                raise PageError("The site does not answer") from None
        raise PageError("The page sends us in circles")

    async def _allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            rules = RobotFileParser()
            try:
                rules.parse((await self._get(f"{root}/robots.txt"))[1].splitlines())
            except PageError as error:
                # No such file means that everything is allowed. A refusal means the opposite.
                rules.parse(["User-agent: *", "Disallow: /"] if "refused" in str(error) else [])
            self._robots[root] = rules
        return self._robots[root].can_fetch(AGENT, url)

    async def read(self, url: str) -> dict:
        """The recipe on a page, as the page itself describes it for search engines."""
        async with self._one_per_site[site_of(url)]:
            if not await self._allowed(url):
                raise PageError("The site does not allow automated reading")
            final, html = await self._get(url)
            await asyncio.sleep(SECONDS_BETWEEN_REQUESTS if self.check_address else 0)
        return await asyncio.to_thread(extract, html, final)


def extract(html: str, url: str) -> dict:
    try:
        page = scrape_html(html, org_url=url, supported_only=False)
    except Exception as error:  # The reader raises many kinds of errors for pages without a recipe.
        raise PageError("There is no recipe on this page") from error

    def get(name: str):
        try:
            return getattr(page, name)()
        except Exception:
            return None

    tidy = [re.sub(r"\s+", " ", line).strip() for line in get("ingredients") or []]
    steps = [re.sub(r"\s+", " ", line).strip() for line in get("instructions_list") or []]
    if len(steps) == 1:  # Everything in one paragraph.
        steps = [s for s in re.split(r"(?<=[.!])\s+(?=[A-Z])", steps[0]) if s]
    servings = re.search(r"\d+", str(get("yields") or ""))
    minutes = get("total_time")
    official = get("canonical_url") or ""  # Without additions such as ?load_all_comments=1.
    url = official if official.startswith("http") and site_of(official) == site_of(url) else url
    result = {
        "url": url, "site": site_of(url), "title": re.sub(r"\s+", " ", get("title") or "").strip(),
        "ingredients": [line for line in dict.fromkeys(tidy) if line], "steps": [s for s in steps if s],
        "servings": int(servings[0]) if servings else None, "minutes": int(minutes) if minutes else None,
        "ratings": int(get("ratings_count") or 0),
    }
    if len(result["ingredients"]) < 2 or len(result["steps"]) < 2:
        raise PageError("The recipe on this page is not complete")
    return result


def page_text(page: dict) -> str:
    """What AI gets to see, and what its quotes are checked against."""
    if page.get("text"):
        return page["text"]
    return "\n".join([
        page["title"], f"Portions: {page['servings'] or 'not given'}", f"Total time: {page['minutes'] or 'not given'} minutes" if page["minutes"] else "",
        "", "Ingredients", *(f"- {line}" for line in page["ingredients"]),
        "", "Steps", *(f"{i}. {line}" for i, line in enumerate(page["steps"], 1)),
    ])
