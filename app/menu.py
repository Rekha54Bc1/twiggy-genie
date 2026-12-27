"""Dish categories, derived from dish names because the dataset has no category field."""
import re

DESSERTS = {"gulab jamun", "rasmalai", "chocolate brownie", "fruit custard", "peanut chikki"}
SNACKS = {"bhel puri", "pani puri", "vada pav", "dabeli", "medu vada", "sprouts chaat"}
LIGHT = {"idli sambar", "millet khichdi", "sprouts chaat", "quinoa salad", "grilled chicken bowl",
         "paneer tikka salad", "masala dosa"}
_SIZE = re.compile(r" \((combo|large|regular|special)\)$", re.I)


def base_name(name: str) -> str:
    return _SIZE.sub("", name).lower()


def in_category(name: str, category: str) -> bool:
    b = base_name(name)
    if category == "dessert":
        return b in DESSERTS
    if category == "snack":
        return b in SNACKS
    if category == "light":
        return b in LIGHT
    if category == "main":  # a meal: not a sweet, snack or bare side
        return b not in DESSERTS | SNACKS | {"jeera rice"}
    return True
