"""Temperatures at which food is safe, from the official US table at foodsafety.gov. Code adds them, never AI."""
from domain.recipes.amounts import read_temperature

RULES = (
    # food group, words in the name, degrees, sentence
    ("poultry", (), 74, "The thickest part has reached 74 °C and no pink is left."),
    ("meat", ("mince", "sausage", "burger", "meatball"), 71, "It has reached 71 °C inside and no pink is left."),
    ("meat", (), 63, "The thickest part has reached 63 °C. Let it rest for 3 minutes."),
    ("fish", (), 63, "It is no longer see-through and comes apart easily with a fork."),
    ("seafood", (), 63, "It is firm and no longer see-through."),
)
READY_TO_EAT = ("smoked", "canned", "ham", "chorizo", "anchov", "tuna can", "stock")


def rule_for(name: str, group: str | None) -> tuple[int, str] | None:
    """What makes this ingredient safe, or None when it does not have to be cooked."""
    name = name.lower()
    if any(word in name for word in READY_TO_EAT):
        return None
    for rule_group, words, degrees, sentence in RULES:
        if group == rule_group and (not words or any(word in name for word in words)):
            return degrees, sentence
    return None


def add_cue(done_when: str | None, degrees: int, sentence: str) -> str:
    """Keep the page's own cue, and add the safe temperature if it does not name one that is high enough."""
    known = read_temperature(done_when or "")
    if known and known[0] >= degrees:
        return done_when
    return f"{done_when.rstrip('. ')}. {sentence}" if done_when else sentence
