import secrets
from typing import Literal

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from . import db, security
from .commerce import CommerceError
from .guardrails import normalise_allergen

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


class Profile(BaseModel):
    city: str = "Bengaluru"
    address: str = Field("", max_length=200)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    diet: Diet = "veg"
    allergens: list[str] = []
    budget: int = Field(500, gt=0, le=100000)

    @field_validator("allergens")
    @classmethod
    def _canonical(cls, words):
        out = set()
        for w in words:
            found = normalise_allergen(w)
            if not found:
                raise ValueError(f"unknown allergen '{w}'")
            out.update(found)
        return sorted(out)


def resolve(profile: Profile) -> dict:
    """Canonical city name, and city-centre coordinates when none were given."""
    r = db.restaurants
    q = (select(r.c.city, func.avg(r.c.lat), func.avg(r.c.lng))
         .where(func.lower(r.c.city) == profile.city.strip().lower()).group_by(r.c.city))
    with db.engine.connect() as c:
        row = c.execute(q).first()
        if not row:
            served = sorted(x for (x,) in c.execute(select(r.c.city).distinct()))
            raise CommerceError("UNSERVED_CITY", f"we serve {', '.join(served)}")
    values = profile.model_dump()
    values["city"] = row[0]
    values["address"] = values["address"] or f"City centre, {row[0]}"
    if values["lat"] is None or values["lng"] is None:
        values["lat"], values["lng"] = float(row[1]), float(row[2])
    return values


def create_user(profile: Profile, email: str | None = None, password: str | None = None, name: str = "Guest") -> int:
    values = resolve(profile)
    values.update(email=(email or f"eval-{secrets.token_hex(12)}@eval.invalid").lower(), name=name,
                  password_hash=security.hash_password(password) if password else None)
    try:
        with db.engine.begin() as c:
            return c.execute(db.users.insert().values(**values)).inserted_primary_key[0]
    except IntegrityError as e:
        raise CommerceError("EMAIL_TAKEN", "an account with this email exists") from e


def update_profile(user: dict, profile: Profile) -> None:
    with db.engine.begin() as c:
        c.execute(update(db.users).where(db.users.c.id == user["id"]).values(**resolve(profile)))


def login(email: str, password: str) -> int | None:
    with db.engine.connect() as c:
        row = c.execute(select(db.users).where(db.users.c.email == email.strip().lower())).mappings().first()
    ok = security.verify_password(password, row["password_hash"] if row else None)
    return row["id"] if ok else None
