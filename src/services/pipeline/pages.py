"""Reads recipe pages and the page lists of sites. A site that does not allow it is left alone."""
import asyncio
import html as html_text
import ipaddress
import re
import socket
import zlib
from collections import Counter, defaultdict
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from recipe_scrapers import scrape_html

from domain.recipes.amounts import plain
from domain.recipes.models import MOST_MINUTES, MOST_PORTIONS

AGENT = "recipe-page-reader"
HEADERS = {"User-Agent": f"{AGENT}/1.0", "Accept": "text/html", "Accept-Language": "en"}
MAX_BYTES = 5_000_000
MAX_LIST_BYTES = 30_000_000
MAX_LISTS = 40
SECONDS_BETWEEN_REQUESTS = 2
LONGEST_PAUSE = 10
# A site that names one of these in its robots.txt does not want Claude to use its pages, so Claude does not get them from us either.
CLAUDE = ("ClaudeBot", "Claude-User", "Claude-SearchBot", "Claude-Web", "anthropic-ai")
NO_RECIPES = re.compile(r"image|video|categor|tag|author|product|stor(?:y|ies)|news|event|local", re.I)
RECIPES = re.compile(r"post|recipe|article", re.I)
YOUTUBE = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed/|watch\?v=|shorts/)|youtu\.be/|(?:img\.youtube|i\.ytimg)\.com/vi(?:_webp)?/)([\w-]{11})(?![\w-])")


class PageError(Exception):
    """The message says why a page cannot be used."""


class Unreachable(PageError):
    """No answer at all. The site is away, or this computer is offline."""


class NoInternet(Exception):
    """This computer is offline, so nothing can be said about any page."""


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
        raise Unreachable("The site does not exist") from None
    if not all(ipaddress.ip_address(entry[4][0]).is_global for entry in found):
        raise PageError("This address is not on the public internet")


class PageReader:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.client = httpx.AsyncClient(timeout=15, headers=HEADERS, transport=transport)
        self.check_address = transport is None
        self._robots: dict[str, tuple[RobotFileParser, PageError | None]] = {}
        self._one_per_site: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def _online(self) -> bool:
        for url in ("https://commons.wikimedia.org/", "https://www.youtube.com/"):
            try:
                await self.client.head(url, timeout=5)
                return True
            except httpx.HTTPError:
                continue
        return False

    async def _get(self, url: str, most: int = MAX_BYTES) -> tuple[str, str]:
        try:
            return await self._load(url, most)
        except Unreachable:
            if not await self._online():
                raise NoInternet("There is no internet.") from None
            raise

    async def _load(self, url: str, most: int) -> tuple[str, str]:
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
                    content = bytearray()
                    async for part in response.aiter_bytes():
                        content += part
                        if len(content) > most:
                            raise PageError("The page is too large")
                    if content.startswith(b"\x1f\x8b"):  # A packed page list.
                        content = zlib.decompressobj(31).decompress(content, most)
                    return url, content.decode(response.charset_encoding or "utf-8", "replace")
            except httpx.HTTPError:
                raise Unreachable("The site does not answer") from None
            except zlib.error:
                raise PageError("The site does not answer") from None
        raise PageError("The page sends us in circles")

    async def _rules(self, url: str) -> tuple[RobotFileParser, PageError | None]:
        """The robots.txt of a site, and why it could not be read."""
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self._robots:
            rules, problem = RobotFileParser(), None
            try:
                rules.parse((await self._get(f"{root}/robots.txt"))[1].splitlines())
            except PageError as error:
                # No such file means that everything is allowed. A refusal means the opposite.
                rules.parse(["User-agent: *", "Disallow: /"] if "refused" in str(error) else [])
                problem = error
            self._robots[root] = rules, problem
        return self._robots[root]

    async def _check(self, url: str) -> RobotFileParser:
        rules, _ = await self._rules(url)
        if not rules.can_fetch(AGENT, url):
            raise PageError("The site does not allow automated reading")
        if not all(rules.can_fetch(name, url) for name in CLAUDE):
            raise PageError("The site does not allow Claude")
        return rules

    async def _pause(self, rules: RobotFileParser) -> None:
        wished = min(float(rules.crawl_delay(AGENT) or 0), LONGEST_PAUSE)
        await asyncio.sleep(max(SECONDS_BETWEEN_REQUESTS, wished) if self.check_address else 0)

    async def read(self, url: str) -> dict:
        """The recipe on a page, as the page itself describes it for search engines."""
        async with self._one_per_site[site_of(url)]:
            rules = await self._check(url)
            final, html = await self._get(url)
            await self._pause(rules)
        return await asyncio.to_thread(extract, html, final)

    async def page_list(self, site: str) -> list[str]:
        """The addresses of all pages that a site lists for search engines. No recipe is opened."""
        root = f"https://{site}"
        async with self._one_per_site[site]:
            self._robots.pop(root, None)  # The user may read a site again because its rules changed.
            rules, problem = await self._rules(root)
            if problem and "refused" not in str(problem) and "does not work" not in str(problem):
                raise problem
            await self._check(f"{root}/a-recipe/")
            waiting = list(rules.site_maps() or [f"{root}/sitemap_index.xml", f"{root}/sitemap.xml"])
            seen, pages = set(), []
            while waiting and len(seen) < MAX_LISTS:
                url = waiting.pop(0)
                if url in seen or site_of(url) != site:
                    continue
                seen.add(url)
                await self._pause(rules)
                try:
                    _, text = await self._get(url, MAX_LIST_BYTES)
                except PageError:
                    continue
                entries = [html_text.unescape(e) for e in re.findall(r"<loc>\s*(?:<!\[CDATA\[)?\s*([^<\]\s]+)", text)]
                if "<sitemapindex" in text[:2000]:
                    useful = [e for e in entries if not NO_RECIPES.search(urlsplit(e).path)]
                    waiting = ([e for e in useful if RECIPES.search(urlsplit(e).path)] or useful) + waiting
                else:
                    pages += [e for e in entries if site_of(e) == site]
        if not pages:
            raise PageError("The site has no page list that we can read")
        return list(dict.fromkeys(pages))


def first_number(text: object) -> float | None:
    found = re.search(r"\d+(?:\.\d+)?", plain(str(text or "")))  # Also "1,204 kcal".
    return float(found[0]) if found else None


# "750 grams" and "1 loaf" do not say how many people it feeds.
NO_PORTIONS = re.compile(r"(?:kilo)?grams?|k?g|m?l|(?:milli)?lit(?:er|re)s?|ounces?|oz|pounds?|lbs?|cups?|pints?|quarts?|gallons?|tablespoons?|tbsp|inch(?:es)?|cm"
                         r"|batch(?:es)?|loaf|loaves|cakes?|pies?|jars?|layers?|pans?|trays?|recipes?")


def portions(text: object) -> int | None:
    found = re.search(r"(\d+)\s*-?\s*([a-z]*)", plain(str(text or "")))
    if not found or NO_PORTIONS.fullmatch(found[2]):
        return None
    count = int(found[1]) * (12 if found[2] == "dozen" else 1)
    return count if 1 <= count <= MOST_PORTIONS else None


def tidy_line(line: str) -> str:
    """Some sites put the box that readers can tick into the text: "▢ 1 teaspoon salt"."""
    return re.sub(r"^[^\w(¼-¾⅐-⅞]+", "", re.sub(r"\s+", " ", line)).strip()


def without_copy(lines: list) -> list:
    """Some pages have their whole list twice. A single line that is there twice is two amounts, such as oil for the pan and for the sauce."""
    counts = Counter(lines)
    return list(counts) if sum(n > 1 for n in counts.values()) >= 0.8 * len(counts) else lines


def grouped(page, lines: list[str]) -> list[tuple[str, str]]:
    """Every line with the heading above it, such as "For the sauce"."""
    try:
        found = [(re.sub(r"\s+", " ", group.purpose or "").strip(" :"), tidy_line(line)) for group in page.ingredient_groups() for line in group.ingredients]
    except Exception:  # The headings do not fit the list, so the page has a form that the reader does not know.
        found = []
    return found if Counter(line for _, line in found if line) == Counter(lines) else [("", line) for line in lines]


def with_groups(lines: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Some pages write "For the sauce:" into the list itself."""
    result, group, own = [], None, None
    for heading, line in lines:
        if heading != group:
            group, own = heading, None
        if re.fullmatch(r"[^\d¼-¾⅐-⅞]{3,60}:", line) and len(line.split()) <= 8:
            own = line.strip(" :")
        else:
            result.append((own or heading, line))
    return result


WAYS = {"grill": r"grill\w*|barbecue", "oven": r"oven(?:[- ]baked)?|bak\w+", "stove": r"stove ?-?top|pan[- ]?fr\w+|skillet", "air fryer": r"air ?-?fr\w+",
        "slow cooker": r"slow cooker|crock ?-?pot", "pressure cooker": r"instant pot|pressure cooker", "microwave": r"microwave"}
WAY = re.compile(r"(?P<before>for the |for |to |in the |in an? |on the )?(?:" + "|".join(f"(?P<w{n}>{words})" for n, words in enumerate(WAYS.values()))
                 + r")(?P<after>(?: (?:method|instructions?|directions?|version|option|instead))*)\s*:\s*(?P<text>.*)", re.I | re.S)


def one_way(steps: list[str]) -> list[str]:
    """ "For the stove top: ... For the oven: ..." are two ways to cook one dish. The first one stays, because cards for both would cook it twice."""
    first, result, skipping = None, [], False
    for step in steps:
        found = WAY.fullmatch(step.strip())
        if found and (not found["text"] or found["before"] or found["after"]):
            kind = next(n for n in range(len(WAYS)) if found[f"w{n}"])
            first = kind if first is None else first
            skipping = kind != first
            if skipping and result and len(result[-1].split()) <= 2 and re.fullmatch(list(WAYS.values())[kind] + "|bake", result[-1].strip(" :"), re.I):
                result.pop()  # The title of this way, such as "Bake".
            if skipping and found["text"]:  # The whole way is in this one step.
                skipping = False
                continue
        elif skipping and re.fullmatch(r"[^\d.!]{3,60}:", step.strip()):
            skipping = False
        if not skipping:
            result.append(step)
    return result


def groups_in_text(text: str) -> dict[str, str]:
    """The same for pasted text. There a heading is a short line that ends with a colon."""
    heading, found = "", {}
    for line in filter(None, map(str.strip, text.splitlines())):
        if re.fullmatch(r"[^\d.]{3,50}:", line) and len(line.split()) <= 7:
            heading = "" if re.match(r"(?:the )?(?:ingredients|directions|instructions|method|steps|preparation)\b", line, re.I) else line.strip(" :")
        elif heading:
            found[tidy_line(line)] = heading
    return found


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

    lines = with_groups(without_copy(grouped(page, [line for line in map(tidy_line, get("ingredients") or []) if line])))
    steps = [re.sub(r"\s+", " ", line).strip() for line in get("instructions_list") or []]
    if len(steps) == 1:  # Everything in one paragraph.
        steps = [s for s in re.split(r"(?<=[.!])\s+(?=[A-Z])", steps[0]) if s]
    steps = one_way(steps)
    minutes = get("total_time")
    official = get("canonical_url") or ""  # Without additions such as ?load_all_comments=1.
    url = official if official.startswith("http") and site_of(official) == site_of(url) else url
    result = {
        "url": url, "site": site_of(url), "title": re.sub(r"\s+", " ", get("title") or "").strip(),
        "ingredients": [line for _, line in lines], "groups": [heading for heading, _ in lines], "steps": [s for s in steps if s],
        "servings": portions(get("yields")), "minutes": int(minutes) if minutes and 0 < minutes <= MOST_MINUTES else None,
        "ratings": int(get("ratings_count") or 0), "category": str(get("category") or ""), "cuisine": str(get("cuisine") or "")[:60],
        "protein": first_number((get("nutrients") or {}).get("proteinContent")), "kcal": first_number((get("nutrients") or {}).get("calories")),
        "videos": list(dict.fromkeys(YOUTUBE.findall(html.replace("\\/", "/"))))[:6],
    }
    if len(result["ingredients"]) < 2 or len(result["steps"]) < 2:
        raise PageError("The recipe on this page is not complete")
    return result


def with_headings(entries: list[tuple[str, str]]) -> list[str]:
    """The lines of an ingredient list, with every heading above its lines. The key is the heading of a line."""
    result, last = [], ""
    for heading, line in entries:
        if heading != last:
            result.append(f"{heading or 'Other ingredients'}:")
            last = heading
        result.append(line)
    return result


def page_text(page: dict) -> str:
    """What AI gets to see, and what its quotes are checked against."""
    if page.get("text"):
        return page["text"]
    return "\n".join([
        page["title"], f"Portions: {page['servings'] or 'not given'}", f"Total time: {page['minutes'] or 'not given'} minutes" if page["minutes"] else "",
        "", "Ingredients", *with_headings([(heading, f"- {line}") for heading, line in zip(page.get("groups") or [""] * len(page["ingredients"]), page["ingredients"])]),
        "", "Steps", *(f"{i}. {line}" for i, line in enumerate(page["steps"], 1)),
    ])
