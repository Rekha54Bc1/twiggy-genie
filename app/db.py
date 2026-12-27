"""Schema (SQLAlchemy Core). Works on SQLite locally and Postgres in production."""
import json
from pathlib import Path

from sqlalchemy import (JSON, Boolean, Column, Float, ForeignKey, Integer, MetaData, String, Table,
                        create_engine, event, func, select)

from . import config

meta = MetaData()


def _fk(name: str, target: str, **kw) -> Column:
    return Column(name, ForeignKey(target, ondelete="CASCADE"), **kw)


users = Table("users", meta,
    Column("id", Integer, primary_key=True),
    Column("email", String(254), unique=True, nullable=False),
    Column("password_hash", String(200)),
    Column("name", String(80), nullable=False),
    Column("city", String(40), nullable=False),
    Column("address", String(200), nullable=False),
    Column("lat", Float, nullable=False),
    Column("lng", Float, nullable=False),
    Column("diet", String(12), nullable=False),
    Column("allergens", JSON, nullable=False),
    Column("budget", Integer, nullable=False))

tokens = Table("tokens", meta,
    Column("token_hash", String(64), primary_key=True),
    _fk("user_id", "users.id", nullable=False, index=True),
    Column("expires_at", Float, nullable=False))

restaurants = Table("restaurants", meta,
    Column("id", String(8), primary_key=True),
    Column("name", String(80), nullable=False),
    Column("city", String(40), nullable=False, index=True),
    Column("cuisine", String(40), nullable=False),
    Column("description", String(500), nullable=False),  # untrusted; never sent to an agent
    Column("lat", Float, nullable=False),
    Column("lng", Float, nullable=False),
    Column("rating", Float, nullable=False),
    Column("open_hours", String(20), nullable=False),
    Column("is_open", Boolean, nullable=False),
    Column("price_band", Integer, nullable=False))

dishes = Table("dishes", meta,
    Column("id", String(8), primary_key=True),
    _fk("restaurant_id", "restaurants.id", nullable=False, index=True),
    Column("name", String(80), nullable=False),
    Column("veg_type", String(8), nullable=False),
    Column("jain_friendly", Boolean, nullable=False),
    Column("spice_level", Integer, nullable=False),
    Column("allergens", JSON, nullable=False),
    Column("price", Integer, nullable=False),
    Column("prep_minutes", Integer, nullable=False),
    Column("rating", Float, nullable=False))

cart_items = Table("cart_items", meta,
    _fk("user_id", "users.id", primary_key=True),
    _fk("dish_id", "dishes.id", primary_key=True),
    Column("quantity", Integer, nullable=False))

confirmations = Table("confirmations", meta,
    Column("id", String(48), primary_key=True),
    _fk("user_id", "users.id", nullable=False, index=True),
    Column("cart_hash", String(64), nullable=False),
    Column("total", Integer, nullable=False),
    Column("expires_at", Float, nullable=False),
    Column("used_at", Float),
    Column("high_value_warned_at", Float))

orders = Table("orders", meta,
    Column("id", String(24), primary_key=True),
    _fk("user_id", "users.id", nullable=False, index=True),
    _fk("restaurant_id", "restaurants.id", nullable=False),
    Column("confirmation_id", String(48), unique=True, nullable=False),
    Column("items", JSON, nullable=False),  # price snapshot at order time
    Column("total", Integer, nullable=False),
    Column("address", String(200), nullable=False),
    Column("eta_minutes", Integer, nullable=False),
    Column("placed_at", Float, nullable=False),
    Column("cancelled_at", Float))

chat_state = Table("chat_state", meta,
    _fk("user_id", "users.id", primary_key=True),
    Column("state", JSON, nullable=False))


def make_engine(url: str):
    if url.startswith(("postgres://", "postgresql://")):
        url = "postgresql+psycopg://" + url.split("://", 1)[1]
    engine = create_engine(url, pool_pre_ping=True)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _pragma(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
    return engine


engine = make_engine(config.DATABASE_URL)


def init_db(data_dir: Path = Path(__file__).resolve().parent.parent / "data") -> None:
    meta.create_all(engine)
    with engine.begin() as c:
        if c.scalar(select(func.count()).select_from(restaurants)):
            return
        for table, name in ((restaurants, "restaurants.json"), (dishes, "dishes.json")):
            c.execute(table.insert(), json.loads((data_dir / name).read_text()))
