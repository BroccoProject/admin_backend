"""What a good roadmap looks like. The editor shows these checks, and AI drafts have to pass them too."""
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from domain.taxonomy import DIFFICULTIES, MAIN_PROTEINS

MIN_STAGES, MAX_STAGES, MAX_DISHES = 3, 5, 3
SHARED = 0.25  # of the smaller roadmap


class Stage(BaseModel):
    name: str = Field("", max_length=40)
    dishes: list[UUID] = Field([], max_length=MAX_DISHES)


class RoadmapInput(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    goal: str = Field("", max_length=160)
    stages: list[Stage] = Field([], max_length=MAX_STAGES)

    @field_validator("title", "goal", mode="before")
    @classmethod
    def tidy(cls, value):
        return value.strip() if isinstance(value, str) else value

    @property
    def dishes(self) -> list[UUID]:
        return [dish for stage in self.stages for dish in stage.dishes]


@dataclass(frozen=True)
class Dish:
    """What the rules need to know about a recipe."""
    title: str
    difficulty: str | None = None
    protein: str | None = None
    published: bool = True


def shares_too_much(a: set[UUID], b: set[UUID]) -> bool:
    """One shared dish is always fine."""
    return len(a & b) > max(1, SHARED * min(len(a), len(b)))


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}{'es' if word.endswith('sh') else 's'}"


def checks(roadmap: RoadmapInput, dishes: dict[UUID, Dish], others: list[tuple[str, set[UUID]]]) -> list[dict]:
    """The first three have to pass before people see the roadmap. The rest is advice."""
    def name(index: int) -> str:
        return f"'{roadmap.stages[index].name}'" if roadmap.stages[index].name.strip() else f"Stage {index + 1}"

    stages = [[dishes[d] for d in stage.dishes if d in dishes] for stage in roadmap.stages]
    missing = [what for what, value in (("goal", roadmap.goal), *((f"name of stage {i}", s.name.strip()) for i, s in enumerate(roadmap.stages, 1))) if not value]
    empty = [name(i) for i, stage in enumerate(stages) if not stage]
    drafts = [d.title for stage in stages for d in stage if not d.published]

    mine = set(roadmap.dishes)
    shared = [(title, len(mine & theirs), shares_too_much(mine, theirs)) for title, theirs in others if mine & theirs]
    too_much = next(((title, count) for title, count, bad in shared if bad), None)

    levels = list(DIFFICULTIES)
    hard = [(i, sum(known) / len(known)) for i, stage in enumerate(stages)
            if (known := [levels.index(d.difficulty) for d in stage if d.difficulty in levels])]
    easier = next((name(i) for (_, before), (i, level) in zip(hard, hard[1:]) if level < before), None)
    same = next(((name(i), stage[0].protein) for i, stage in enumerate(stages) if len(stage) > 1 and len({d.protein for d in stage}) == 1), None)

    found = [
        ("details", True, "It has a goal, and every stage has a name", f"Missing: {', '.join(missing)}" if missing else ""),
        ("stages", True, f"{MIN_STAGES} to {MAX_STAGES} stages with 1 to {MAX_DISHES} dishes each",
         f"Only {plural(len(stages), 'stage')}" if len(stages) < MIN_STAGES else f"No dish yet in {', '.join(empty)}" if empty else ""),
        ("published", True, "Every dish is published", f"Still a draft: {', '.join(drafts)}" if drafts else ""),
        ("shared", False, f"Shares {', '.join(f'{plural(count, "dish")} with {title!r}' for title, count, _ in shared)}. That is fine" if shared else
         "Shares no dish with another roadmap",
         f"Shares {plural(too_much[1], 'dish')} with '{too_much[0]}'. At most a quarter should be the same" if too_much else ""),
        ("harder", False, "It gets harder step by step", f"{easier} is easier than the stage before" if easier else ""),
        ("choice", False, "Every stage leaves a choice", f"{same[0]} only has {MAIN_PROTEINS.get(same[1] or '', 'the same kind of dish').lower()}" if same else ""),
    ]
    return [{"key": key, "text": text, "ok": not problem, "problem": problem, "needed": needed} for key, needed, text, problem in found]
