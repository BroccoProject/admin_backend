"""The saved recipe sites: reads their page lists, groups the same dishes and looks at one page of each. No AI."""
import asyncio
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import delete, distinct, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from domain.exceptions import InvalidInputError
from domain.recipes.catalogue import COUNTABLE, Dish, choose, dish_of, is_candidate, new_dishes, preview
from domain.recipes.matching import Names
from infrastructure.database.models import DishPreview, ImportItem, Ingredient, Recipe, Site, SitePage
from services.pipeline.pages import PageError, PageReader, site_of
from services.settings.settings_service import SettingsService

SITES_NEEDED = 3
LOOK_AT = 5000  # The most common dishes. 16 sites share about 1,200, so this only stops a list that got out of hand.
AT_ONCE = 64
TRIES = 2
SHOWN = 200
ROWS = 5000  # The database takes at most 32,767 values at once.


def site_name(text: str) -> str:
    """ "Pinch of Yum", "pinchofyum.com" and a link to one of its recipes are the same site."""
    text = text.strip().lower()
    if "." in text or "/" in text:
        return (urlsplit(text if "://" in text else f"https://{text}").hostname or "").removeprefix("www.")
    plain = unicodedata.normalize("NFKD", text.replace("&", " and ")).encode("ascii", "ignore").decode()
    letters = re.sub(r"[^a-z0-9]", "", plain)
    return f"{letters}.com" if letters else ""


def common_dishes(keys: list[str] | None = None):
    """Dishes that enough sites have, with the number of sites."""
    sites = func.count(distinct(SitePage.site))
    query = select(SitePage.dish, sites).join(Site, Site.name == SitePage.site).where(Site.status == "ready")
    if keys is not None:
        query = query.where(SitePage.dish.in_(keys))
    return query.group_by(SitePage.dish).having(sites >= SITES_NEEDED)


async def listed_pages(db: AsyncSession, name: str, first: list[str]) -> list[str]:
    """One page of every saved site that has this dish. Chosen sites come first."""
    if not (dish := dish_of(name)):
        return []
    rows = (await db.execute(select(SitePage.site, SitePage.url).join(Site, Site.name == SitePage.site).where(
        SitePage.dish == dish[0], Site.status == "ready").order_by(func.length(SitePage.url).desc()))).all()
    return [url for _, url in sorted(dict(tuple(r) for r in rows).items(), key=lambda entry: (entry[0] not in first, entry[0]))]


class CatalogueReader:
    """The part that the worker does."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], admin_sessions: async_sessionmaker[AsyncSession], pages: PageReader):
        self.sessions, self.admin_sessions, self.pages = sessions, admin_sessions, pages

    async def next(self) -> bool:
        """Does one round of work. False when there is nothing to do."""
        async with self.admin_sessions() as db:
            waiting = (await db.execute(select(Site.name).where(Site.status == "waiting"))).scalars().all()
        if waiting:
            await asyncio.gather(*(self._read_site(name) for name in waiting))
            return True
        return await self._look_at_dishes()

    async def _read_site(self, name: str) -> None:
        try:
            urls, problem = await self.pages.page_list(name), None
            rows = {url: (url, name, *dish) for url in urls if is_candidate(url) and (dish := dish_of(url))}
            if not rows:
                problem = "The page list has no dishes"
        except PageError as error:
            rows, problem = {}, str(error)
        async with self.admin_sessions() as db:
            site = await db.get(Site, name, with_for_update=True)
            if site is None:  # Removed in the meantime.
                return
            await db.execute(delete(SitePage).where(SitePage.site == name))
            values = [dict(zip(("url", "site", "dish", "name"), row)) for row in rows.values()]
            for start in range(0, len(values), ROWS):
                await db.execute(insert(SitePage).values(values[start:start + ROWS]).on_conflict_do_nothing())
            site.status, site.message, site.read_at = "unusable" if problem else "ready", problem, datetime.now(timezone.utc)
            await db.commit()

    async def _look_at_dishes(self) -> bool:
        async with self.admin_sessions() as db:
            common = (await db.execute(common_dishes().order_by(
                # Few sites have many dishes for the air fryer, and it is an option of its own.
                SitePage.dish.like("%air%fryer%").desc(), func.count(distinct(SitePage.site)).desc(), SitePage.dish).limit(LOOK_AT))).all()
            seen = set((await db.execute(select(DishPreview.dish))).scalars())
            todo = [dish for dish, _ in common if dish not in seen][:AT_ONCE]
            if not todo:
                return False
            pages: dict[str, dict[str, str]] = {}
            for dish, site, url in (await db.execute(select(SitePage.dish, SitePage.site, SitePage.url).where(SitePage.dish.in_(todo)))).all():
                pages.setdefault(dish, {})[site] = url
        async with self.sessions() as db:
            known = (await db.execute(select(Ingredient))).scalars().all()
        names, busy = Names.build((i, i.name, i.aliases) for i in known), Counter()

        async def look(dish: str) -> dict:
            left, url = dict(pages[dish]), ""
            for _ in range(TRIES):
                if not left:
                    break
                site = min(left, key=lambda s: (busy[s], s))  # Spread over all sites, so nobody waits for a slow one.
                busy[site] += 1
                url = left.pop(site)
                try:
                    page = await self.pages.read(url)
                except PageError:
                    continue
                if (found := dish_of(page["title"])) and set(dish.split()) <= set(found[0].split()):
                    return {"dish": dish, "url": url, "facts": preview(page, names)}
            return {"dish": dish, "url": url, "facts": None}

        found = await asyncio.gather(*(look(dish) for dish in todo))
        async with self.admin_sessions() as db:
            await db.execute(insert(DishPreview).values(found).on_conflict_do_nothing())
            await db.commit()
        return True


class CatalogueService:
    """The part that people see."""

    def __init__(self, db: AsyncSession, admin_db: AsyncSession, settings: SettingsService):
        self.db, self.admin_db, self.settings = db, admin_db, settings

    async def overview(self) -> dict:
        sites = (await self.admin_db.execute(select(Site).order_by(Site.name))).scalars().all()
        pages = dict((await self.admin_db.execute(select(SitePage.site, func.count()).group_by(SitePage.site))).all())
        used = Counter(site_of(url) for url in (await self.db.execute(select(Recipe.source_url).where(Recipe.source_url.is_not(None)))).scalars())
        common = common_dishes().subquery()
        dishes = await self.admin_db.scalar(select(func.count()).select_from(common))
        seen = await self.admin_db.scalar(select(func.count()).select_from(common).join(DishPreview, DishPreview.dish == common.c.dish))
        return {"sites": [{"name": s.name, "status": s.status, "message": s.message, "read_at": s.read_at, "pages": pages.get(s.name, 0), "recipes": used[s.name]}
                          for s in sites],
                "per_site": (await self.settings.settings()).recipes_per_site, "dishes": dishes, "looked_at": seen, "to_look_at": min(dishes, LOOK_AT)}

    async def add(self, text: str) -> str:
        name = site_name(text)
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name):
            raise InvalidInputError("Enter the name or the link of a website, such as pinchofyum.com.")
        if await self.admin_db.get(Site, name):
            raise InvalidInputError(f"{name} is already on the list.")
        self.admin_db.add(Site(name=name))
        await self.admin_db.commit()
        return name

    async def read_again(self, name: str) -> None:
        if site := await self.admin_db.get(Site, name):
            site.status, site.message = "waiting", None
            await self.admin_db.commit()

    async def remove(self, name: str) -> None:
        await self.admin_db.execute(delete(Site).where(Site.name == name))
        await self.admin_db.commit()

    async def dishes(self, count: int, sites: list[str]) -> dict:
        """New dishes, the most common first, with a balanced mix of them already chosen."""
        rows = (await self.admin_db.execute(common_dishes().add_columns(func.array_agg(distinct(SitePage.site)), func.mode().within_group(SitePage.name))
                                            .join(DishPreview, DishPreview.dish == SitePage.dish).where(DishPreview.facts.is_not(None))
                                            .add_columns(DishPreview.facts).group_by(DishPreview.dish))).all()
        library = (await self.db.execute(select(Recipe.id, Recipe.title, Recipe.options))).all()
        ids = {recipe_id for recipe_id, _, _ in library}
        runs = (await self.admin_db.execute(select(ImportItem.name, ImportItem.recipe_id).where(ImportItem.status != "failed"))).all()
        # A dish whose recipe was deleted can be made again. Skipped and discarded ones have no recipe and stay away.
        tried = [name for name, recipe_id in runs if recipe_id is None or recipe_id in ids]
        have = Counter(option for _, _, options in library for option in options)
        found = new_dishes((Dish(dish, name, n, facts) for dish, n, on, name, facts in rows if not sites or set(sites) & set(on)),
                           [*(title for _, title, _ in library), *tried])
        target = (await self.settings.settings()).target_per_option
        chosen = choose(found, have, target, count)
        shown = [*chosen, *(d for d in found if d not in chosen)][:max(SHOWN, count)]
        return {"target": target, "options": COUNTABLE, "have": {key: have[key] for key in COUNTABLE}, "found": len(found),
                "dishes": [{"name": d.name, "sites": d.sites, "sweet": d.facts["kind"] == "sweet", "chosen": n < len(chosen),
                            **{k: d.facts[k] for k in ("minutes", "protein", "options")}} for n, d in enumerate(shown)]}
