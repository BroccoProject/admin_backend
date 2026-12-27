"""Works through the dishes of all runs, a few at a time, and makes step photos. Started by scripts/dev.py, next to the server.

Every step saves its result, so after a crash or a closed laptop it goes on where it stopped.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import selectinload

from infrastructure.ai.base import AIBadAnswer, AICannot, AILimitReached, AIUnavailable
from infrastructure.database.connection import AsyncSessionLocal
from infrastructure.database.connection_admin import AsyncAdminSessionLocal, engine_admin
from infrastructure.database.models import AppSetting, ImportBatch, ImportItem
from services.pipeline.catalogue import CatalogueReader
from services.pipeline.checks import problem
from services.pipeline.import_service import started_today
from services.pipeline.pages import NoInternet, PageReader
from services.pipeline.photos import PhotoFinder
from services.pipeline.pipeline import STEPS, Pipeline, Stop
from services.recipes.recipe_service import RecipeService, as_input
from services.recipes.videos import VideoFinder
from services.settings.settings_service import SettingsService
from services.step_photos.step_photo_service import StepPhotoQueue

AT_ONCE = 3
ATTEMPTS = 3
PHOTO_WAIT = 60  # seconds
RESTART_WAIT = 10  # seconds
LOCK = 720_177
log = logging.getLogger("worker")


def now() -> datetime:
    return datetime.now(timezone.utc)


class Worker:
    def __init__(self, pages: PageReader | None = None, photos: PhotoFinder | None = None, text_ai=None, videos: VideoFinder | None = None):
        self.settings = SettingsService(AsyncAdminSessionLocal)
        self.pages, self.photos = pages or PageReader(), photos or PhotoFinder()
        self.videos = videos or VideoFinder()
        self.text_ai = text_ai or self.settings.text_ai
        self.wait_until: datetime | None = None
        self.note: str | None = None

    async def keep_running(self) -> None:
        """An error here is mostly the database that was away for a moment. Everything starts again then, because the lock is gone too."""
        started = False
        while True:
            try:
                if not await self.run() and not started:
                    return  # Another worker does the work.
            except Exception:
                log.exception("The worker starts again in %s seconds", RESTART_WAIT)
            started = True
            await asyncio.sleep(RESTART_WAIT)

    async def run(self) -> bool:
        """Works until something breaks. False when another worker is already running."""
        async with engine_admin.connect() as connection:
            connection = await connection.execution_options(isolation_level="AUTOCOMMIT")
            if not await connection.scalar(text(f"SELECT pg_try_advisory_lock({LOCK})")):
                log.warning("Another worker is already running.")
                return False
            async with AsyncAdminSessionLocal() as db:  # Left over from a crash.
                await db.execute(update(ImportItem).where(ImportItem.status == "running").values(status="waiting"))
                await db.commit()
            log.info("Waiting for recipes.")
            others = [asyncio.create_task(t) for t in (self.make_photos(), self.find_thumbnails(), self.read_sites())]  # Kept, otherwise Python may throw them away.
            tasks: set[asyncio.Task] = set()
            seen = None
            try:
                while True:
                    for other in others:
                        if other.done():
                            other.result()  # Never happens, but if it does, it must not stay silent.
                    if seen is None or now() - seen > timedelta(seconds=10):
                        seen = now()
                        await self.show_life()
                    while len(tasks) < AT_ONCE and (item_id := await self.take()):
                        tasks.add(asyncio.create_task(self.work(item_id)))
                    if tasks:
                        done, tasks = await asyncio.wait(tasks, timeout=2, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()  # Its result could not be saved, so the dish still says "running". A new start repairs that.
                    else:
                        await asyncio.sleep(2)
            finally:
                for task in (*others, *tasks):
                    task.cancel()
                await asyncio.gather(*others, *tasks, return_exceptions=True)
                await connection.invalidate()  # Closes it for real. In the pool it would keep the lock, and the next start would wait for itself.

    async def make_photos(self) -> None:
        queue = StepPhotoQueue(AsyncAdminSessionLocal, self.settings)
        await queue.start()
        while True:
            try:
                wait = await queue.next()
            except Exception:  # For example the database is away for a moment.
                log.exception("Step photos")
                wait = 10
            await asyncio.sleep(wait)

    async def find_thumbnails(self) -> None:
        while True:
            try:
                await self.missing_thumbnails()
            except Exception:  # For example the database is away for a moment.
                log.exception("Thumbnails")
            await asyncio.sleep(PHOTO_WAIT)

    async def read_sites(self) -> None:
        """Keeps the list of dishes of the saved sites ready. It needs no AI, so it does not wait for the Claude limit."""
        catalogue = CatalogueReader(AsyncSessionLocal, AsyncAdminSessionLocal, self.pages)
        while True:
            try:
                wait = 0 if await catalogue.next() else 5
            except NoInternet:
                wait = 30
            except Exception:  # For example the database is away for a moment.
                log.exception("Recipe sites")
                wait = 30
            await asyncio.sleep(wait)

    async def missing_thumbnails(self) -> None:
        """Searches again for drafts that got no photo because the photo service was busy."""
        async with AsyncAdminSessionLocal() as db:
            busy = ImportItem.results["photos"]["busy"].as_boolean()
            items = (await db.execute(select(ImportItem).where(ImportItem.status == "review", busy)
                                      .options(selectinload(ImportItem.batch)))).scalars().all()
            for item in items:
                try:
                    found = await (await self._pipeline()).photos(item)
                except (AILimitReached, AIUnavailable):
                    return
                if found["busy"]:
                    continue  # The next round is in a minute.
                await db.refresh(item)
                if item.status != "review":
                    continue
                item.results = {**item.results, "photos": found}
                await db.commit()
                if found["chosen"]:
                    async with AsyncSessionLocal() as recipes, AsyncAdminSessionLocal() as versions:
                        service = RecipeService(recipes, versions)
                        data = as_input(await service.repository.get(item.recipe_id))
                        if not data.image_url:
                            await service.save(item.recipe_id, data.model_copy(update=found["chosen"]), by=item.batch.created_by, why="Thumbnail found")

    async def show_life(self) -> None:
        value = {"seen": now().isoformat(), "note": self.note if self.wait_until and self.wait_until > now() else None}
        async with AsyncAdminSessionLocal() as db:
            await db.execute(insert(AppSetting).values(key="worker", value=value).on_conflict_do_update(index_elements=["key"], set_={"value": value}))
            await db.commit()

    async def take(self) -> UUID | None:
        """The next dish that may start now."""
        if self.wait_until and self.wait_until > now():
            return None
        async with AsyncAdminSessionLocal() as db:
            query = (select(ImportItem).join(ImportBatch).where(
                ImportItem.status == "waiting", ~ImportBatch.paused, or_(ImportItem.not_before.is_(None), ImportItem.not_before <= now()))
                .order_by(ImportBatch.created_at, ImportItem.position).limit(1).with_for_update(skip_locked=True, of=ImportItem))
            if await started_today(db) >= (await self.settings.settings()).recipes_per_day:
                query = query.where(ImportItem.started_at.is_not(None))  # Those that already began may finish.
            item = (await db.execute(query)).scalar_one_or_none()
            if item is None:
                return None
            item.status, item.started_at, item.message = "running", item.started_at or now(), None
            await db.commit()
            return item.id

    async def _pipeline(self) -> Pipeline:
        settings = await self.settings.settings()
        local = await self.text_ai("ollama") if settings.at_limit == "local" and settings.text_service != "ollama" else None
        return Pipeline(AsyncSessionLocal, AsyncAdminSessionLocal, settings, await self.text_ai(), local, self.pages, self.photos,
                        self.videos, (await self.settings.connection("youtube")).secret)

    @staticmethod
    def _give_up(item: ImportItem, status: str, message: str) -> None:
        """A dish that was already in Review goes back there with its old cards. Otherwise its open problems would be forgotten."""
        item.finished_at, item.message = now(), message
        if item.recipe_id and "before" in item.results:
            item.results = {**{k: v for k, v in item.results.items() if k not in ("before", "last_draft")}, **item.results["before"]}
            item.problems = [*(p for p in item.problems if p["check"] != "change"), problem("change", f"AI could not make the change, so the cards are as before. {message}")]
            item.status, item.wish = "review", None
        else:
            item.status = status

    async def work(self, item_id: UUID) -> None:
        async with AsyncAdminSessionLocal() as db:
            item = await db.get(ImportItem, item_id, options=[selectinload(ImportItem.batch)])
            try:
                pipeline = await self._pipeline()
                for step in STEPS:
                    if step in item.results:
                        continue
                    await db.refresh(item.batch, ["paused"])
                    if item.batch.paused:
                        item.status = "waiting"
                        break
                    item.results = {**item.results, step: await getattr(pipeline, step)(item)}
                    await db.commit()
                else:
                    await pipeline.save_recipe(item, item.batch.created_by)
                    solved = {p["key"] for p in item.problems if p["solved"]}
                    found = {p["key"]: p for step in STEPS for p in item.results[step].get("problems", [])}
                    item.problems = [{**p, "solved": key in solved} for key, p in found.items()]
                    item.results = {k: v for k, v in item.results.items() if k != "before"}
                    item.status, item.finished_at, item.wish = "review", now(), None
            except Stop as stop:
                self._give_up(item, stop.status, str(stop))
            except AICannot as error:
                self._give_up(item, "failed", str(error))
            except (AILimitReached, AIUnavailable, NoInternet) as error:
                # Not the fault of this dish, so everything waits and tries again later.
                self.wait_until = now() + timedelta(minutes=15 if isinstance(error, AILimitReached) else 2)
                self.note = f"{error} Trying again at {self.wait_until.astimezone():%H:%M}."
                item.status, item.message = "waiting", self.note
                log.warning(self.note)
            except AIBadAnswer as error:
                self._give_up(item, "failed", str(error))
            except Exception as error:
                log.exception("Dish %s", item_id)
                await db.rollback()
                item = await db.get(ImportItem, item_id, populate_existing=True)
                item.attempts += 1
                message = f"Something went wrong in the panel: {type(error).__name__}: {error}"[:300]
                if item.attempts < ATTEMPTS:
                    item.status, item.message, item.not_before = "waiting", message, now() + timedelta(seconds=20 * item.attempts)
                else:
                    self._give_up(item, "failed", message)
            await db.commit()
            Pipeline.bases.pop(item_id, None)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="worker: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        asyncio.run(Worker().keep_running())
    except KeyboardInterrupt:
        pass
