"""What we ask AI. Raise VERSION when a text here changes, then old answers are not used for new questions."""
from typing import Literal

from pydantic import BaseModel, Field

from domain.taxonomy import MEAL_TYPES, METHODS, OCCASIONS, SKILLS

VERSION = "2"


class FoundPage(BaseModel):
    url: str
    dish: str


class FoundPages(BaseModel):
    links: list[FoundPage]


FIND = """You find recipe pages. Search the web once or twice. Return only links that appeared in the search results.
Each link leads to one single recipe with an ingredient list and steps, never to a list of recipes, a video, a forum or a shop."""


class Quoted(BaseModel):
    value: float | None
    quote: str | None


class IngredientFact(BaseModel):
    name: str
    amount: str | None
    unit: str | None
    prep: str | None
    quote: str


class StepFact(BaseModel):
    action: str
    times: list[str]
    temperatures: list[str]
    other_numbers: list[str]
    done_when: str | None
    quote: str


class Facts(BaseModel):
    servings: Quoted
    total_minutes: Quoted
    ingredients: list[IngredientFact]
    steps: list[StepFact]


COPY = """You copy facts out of a recipe. You never add, guess, convert or correct anything. If the source does not say something, use null or an empty list.
Every quote must be copied character for character from the source.

Ingredients: one entry for each food, in the order of the source. "salt and pepper" are two entries with the same quote. The name is only the food,
without amount and preparation: "2 large carrots, diced" has the name "carrots", the amount "2" and the prep "diced". The quote is the whole line.
Leave out water that is only used for boiling, and equipment.

Steps: one entry for each step of the source, in order. Leave nothing out. The quote is the whole step.
times: every cooking or waiting time, for example "5 to 7 minutes". temperatures: every temperature, for example "400°F".
other_numbers: other numbers that matter, with their word, for example "1-inch cubes" or "12 balls". Do not repeat amounts from the ingredient list.
done_when: only what the source says about how to see, hear or feel that the step is finished, for example "until golden brown". Never a time."""


class SuggestedFood(BaseModel):
    name: str
    same_as: int | None
    food_entry: int | None
    food_group: Literal["meat", "poultry", "fish", "seafood", "egg", "dairy", "grain", "pulse", "vegetable", "fruit", "nut_seed", "fat", "spice",
                        "condiment", "sweet", "liquid", "other"]
    contains_meat: bool
    allergens: list[Literal["gluten", "milk", "eggs", "fish", "shellfish", "molluscs", "soy", "nuts", "peanuts", "sesame", "mustard", "celery",
                            "sulphites", "lupin"]]


class SuggestedFoods(BaseModel):
    foods: list[SuggestedFood]


MATCH = """You match ingredient names to lists. A person checks every answer.
same_as: the number of an ingredient on our list, only if it is the same food under another name, such as "scallions" and "spring onion". Otherwise null.
food_entry: the number of the entry with the same nutrition, raw and plain unless the name says otherwise. If no entry fits well, null.
Never choose something only because the words look alike: "chicken broth" is not chicken."""


class WrongLine(BaseModel):
    line: int
    kind: Literal["another food", "wrong weight", "not all of it is eaten"]
    eaten_grams: float
    why: str


class WrongLines(BaseModel):
    wrong: list[WrongLine]


COMPARE_NUTRITION = """We calculated the nutrition of a recipe from its ingredient list, and the recipe page gives other numbers. Find out if one of our lines is wrong.
Every line has the words of the page, the food we used, the weight we counted for the whole recipe, and what that adds to one portion.
Report a line only if you are sure: we used another food than the page means, the weight cannot be right for the words of the page,
or most of it is not eaten, such as oil for deep frying.
Often our lines are right and the page is off, because it counts other portions, leaves something out or guesses. Then return an empty list.
Do not report small differences between brands or cuts.
eaten_grams: how many grams of it people eat in the whole recipe, your best estimate.
why: one short sentence in simple English that says what is wrong, for example "One whole baguette weighs about five times as much"."""


class CardDraft(BaseModel):
    title: str
    text: str
    done_when: str | None
    from_steps: list[int]
    ingredients: list[int]


class CardsDraft(BaseModel):
    dish: str
    description: str
    meal_type: Literal[tuple(MEAL_TYPES)]
    skills: list[Literal[tuple(SKILLS)]] = Field(max_length=4)
    methods: list[Literal[tuple(METHODS)]]
    occasions: list[Literal[tuple(OCCASIONS)]]
    cards: list[CardDraft] = Field(min_length=2, max_length=10)


WRITE = """You write step cards for a cooking app for beginners, in simple English and in your own words. Use only the facts you are given.

Rules for every card:
- One thing to do per card, 4 to 8 cards in total. The title is a short instruction such as "Brown the beef". The text has 1 to 3 short sentences.
- Never write a number, time, temperature or amount yourself, not even as a word. Where one is needed, use its placeholder exactly as written, such as {t1}.
  Every {t} and {c} placeholder must be used once. The {n} placeholders are only used where they help.
- Do not write how much of an ingredient to use. The app shows the amounts next to the card.
- done_when: how to see, hear or feel that it is finished, only if a step you used has a fact for it. Otherwise null. Do not repeat it in the text.
- from_steps: the numbers of the steps the card is made of. ingredients: the numbers of the ingredients it uses. Every ingredient must be on at least one card.
- Optional things stay optional: say "if you like" where the card uses them. Name every optional extra once, on the card where the source has it.
- Nobody may misunderstand a word. "Hot sauce" is a bottle of chilli sauce, so write "a little sauce from the pan".
- Do not copy sentences. Say it in your own words.

For the recipe:
- dish: the plain name of the dish, without words like "best" or "easy".
- description: one sentence about what it tastes like or when to make it. No health claims, no numbers.
- skills: what a beginner practises, the most important first.
- methods: "one_pan" only if everything is cooked in a single pan, pot or tray. "air_fryer" only if the source uses one. "no_cook" only if nothing is heated.
- occasions: only the ones that clearly fit, often none."""


class Difference(BaseModel):
    card: int
    kind: Literal["action is missing", "wrong moment", "wrong time or temperature", "wrong sign that it is done", "easy to misunderstand"]
    page_sentence: str
    problem: str


class Differences(BaseModel):
    differences: list[Difference]


COMPARE = """You compare our recipe cards with the source recipe. Report only mistakes that would change the dish or confuse the cook:
an ingredient used at the wrong moment, a missing action, a time or temperature for the wrong action, or a sign that the food is done which the source does not say.
Never report these, they are right: everything on the ingredient list may be used and served, even if the steps do not mention it. Optional things and
ideas for serving may be there or be missing. Amounts are missing on purpose, the app shows them next to the card. Different words, a different order of
small preparations and merged steps are fine.
page_sentence: the one sentence or ingredient line of the source that the card gets wrong, copied character for character.
Each problem is one short sentence in simple English that says what to change. If there is no real mistake, return an empty list."""


class GoodPhotos(BaseModel):
    good: list[int]


LOOK = """You choose the photo for a recipe. The picture shows photos in a grid, each with its number in the corner.
good: the numbers of the photos that clearly show this dish, cooked and ready to eat, as the main thing in the photo. The best one first.
A good photo has the main ingredients of the recipe, looks tasty and has no writing on it. Leave out other dishes, raw food, packages and menus,
and plates where something else takes up most of the space. If you are not sure about a photo, leave it out. An empty list is fine."""


class DishNames(BaseModel):
    names: list[str]


SUGGEST = """You suggest names of real, well-known dishes that people cook at home and that many recipe websites have. Never invent a dish.
Use the usual English name, without words like "easy" or "best"."""
