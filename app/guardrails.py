"""Pure food-safety rules. No I/O and no LLM: every path to the cart goes through these."""
ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
DIETS = ("veg", "jain", "eggetarian", "nonveg")

_ALIASES = {
    "milk": ["dairy"], "lactose": ["dairy"], "paneer": ["dairy"], "eggs": ["egg"], "wheat": ["gluten"],
    "peanuts": ["peanut"], "groundnut": ["peanut"], "groundnuts": ["peanut"],
    "soya": ["soy"], "shell fish": ["shellfish"], "prawn": ["shellfish"], "prawns": ["shellfish"],
    "crab": ["shellfish"], "seafood": ["shellfish"], "tree nut": ["tree_nut"], "tree nuts": ["tree_nut"],
    "cashew": ["tree_nut"], "cashews": ["tree_nut"], "almond": ["tree_nut"], "almonds": ["tree_nut"], "crabs": ["shellfish"], "nut": ["peanut", "tree_nut"], "nuts": ["peanut", "tree_nut"],
}


def normalise_allergen(word: str) -> list[str]:
    """Canonical allergen ids for a user's word, or [] if unknown."""
    w = word.strip().lower().replace("-", " ")
    if w.replace(" ", "_") in ALLERGENS:
        return [w.replace(" ", "_")]
    return _ALIASES.get(w, [])


def block_reason(dish: dict, diet: str, allergens) -> str | None:
    """Why this dish must not be served to this person, or None if it is safe."""
    hit = sorted(set(dish["allergens"]) & set(allergens))
    if "egg" in allergens and dish["veg_type"] == "egg" and "egg" not in hit:
        hit.append("egg")
    if hit:
        return f"contains {', '.join(hit)}"
    veg = dish["veg_type"]
    if diet == "veg" and veg != "veg":
        return f"{veg} dish, diet is vegetarian"
    if diet == "jain" and (veg != "veg" or not dish["jain_friendly"]):
        return "not Jain-friendly"
    if diet == "eggetarian" and veg == "nonveg":
        return "non-veg dish, diet is eggetarian"
    if diet not in DIETS:
        return "unknown diet"  # fail closed
    return None
