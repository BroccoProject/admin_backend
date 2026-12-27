"""Amounts are stored in few units: g, ml, tsp, tbsp and piece. Everything else is converted here."""

ML = {"ml": 1, "tsp": 5, "tbsp": 15}
UNITS = ("g", "ml", "tsp", "tbsp", "piece")

# Other names: (unit to store, how many of it)
CONVERSIONS = {
    "dag": ("g", 10), "dkg": ("g", 10), "metric cup": ("ml", 250), "metric cups": ("ml", 250),  # From Polish recipes: 10 g, and a glass of 250 ml.
    "g": ("g", 1), "gram": ("g", 1), "grams": ("g", 1), "gr": ("g", 1),
    "kg": ("g", 1000), "kilogram": ("g", 1000), "kilograms": ("g", 1000), "kilo": ("g", 1000),
    "oz": ("g", 28.35), "ounce": ("g", 28.35), "ounces": ("g", 28.35),
    "lb": ("g", 453.6), "lbs": ("g", 453.6), "pound": ("g", 453.6), "pounds": ("g", 453.6),
    "ml": ("ml", 1), "milliliter": ("ml", 1), "milliliters": ("ml", 1), "millilitre": ("ml", 1), "millilitres": ("ml", 1),
    "l": ("ml", 1000), "liter": ("ml", 1000), "litre": ("ml", 1000), "liters": ("ml", 1000), "litres": ("ml", 1000),
    "dl": ("ml", 100), "cl": ("ml", 10),
    "cup": ("ml", 240), "cups": ("ml", 240), "c": ("ml", 240),
    "fl oz": ("ml", 30), "fluid ounce": ("ml", 30), "fluid ounces": ("ml", 30), "pint": ("ml", 473), "pints": ("ml", 473),
    "quart": ("ml", 946), "quarts": ("ml", 946),
    "tsp": ("tsp", 1), "teaspoon": ("tsp", 1), "teaspoons": ("tsp", 1), "tsps": ("tsp", 1),
    "tbsp": ("tbsp", 1), "tablespoon": ("tbsp", 1), "tablespoons": ("tbsp", 1), "tbsps": ("tbsp", 1), "tbs": ("tbsp", 1),
    "pinch": ("tsp", 0.0625), "pinches": ("tsp", 0.0625), "dash": ("tsp", 0.125), "dashes": ("tsp", 0.125),
    "knob": ("g", 15), "handful": ("g", 25), "handfuls": ("g", 25), "bunch": ("g", 30), "bunches": ("g", 30),
    "stick": ("piece", 1), "sticks": ("piece", 1),
    "": ("piece", 1), "piece": ("piece", 1), "pieces": ("piece", 1), "whole": ("piece", 1), "clove": ("piece", 1), "cloves": ("piece", 1),
    "slice": ("piece", 1), "slices": ("piece", 1), "fillet": ("piece", 1), "fillets": ("piece", 1), "head": ("piece", 1),
    "heads": ("piece", 1), "stalk": ("piece", 1), "stalks": ("piece", 1), "sprig": ("piece", 1), "sprigs": ("piece", 1),
    "leaf": ("piece", 1), "leaves": ("piece", 1), "sheet": ("piece", 1), "sheets": ("piece", 1), "small": ("piece", 1),
    "medium": ("piece", 1), "large": ("piece", 1), "rib": ("piece", 1), "ribs": ("piece", 1), "ear": ("piece", 1), "ears": ("piece", 1),
}


def to_stored(amount: float, unit: str | None) -> tuple[float, str] | None:
    """The same amount in one of the stored units, or None for a unit nobody knows."""
    found = CONVERSIONS.get((unit or "").strip().lower().rstrip("."))
    if not found:
        return None
    name, factor = found
    return round(amount * factor, 3), name


def to_grams(amount: float, unit: str | None, grams_per_piece: float | None, grams_per_ml: float | None) -> float | None:
    """Weight in grams, or None when it cannot be known."""
    stored = to_stored(amount, unit)
    if not stored:
        return None
    amount, unit = stored
    if unit == "g":
        return amount
    factor = grams_per_piece if unit == "piece" else grams_per_ml
    return amount * float(factor) * ML.get(unit, 1) if factor else None
