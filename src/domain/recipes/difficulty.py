"""How hard a dish is. Only code, so every import is measured in the same way. People can change it in the editor."""
from domain.taxonomy import DIFFICULTIES

EASY, MEDIUM, HARD = DIFFICULTIES


def difficulty(ingredients: int, steps: int, hands_on: float, techniques: dict[str, str]) -> str:
    """Counts what makes work, and how hard the techniques are. The techniques are names with their own difficulty."""
    size = (ingredients > 12) + (steps > 7) + (hands_on > 45) + (hands_on > 90)
    levels = list(techniques.values())
    skill = 2 if HARD in levels else 1 if levels.count(MEDIUM) > 1 else 0
    return (EASY, EASY, MEDIUM, HARD)[min(size + skill, 3)]
