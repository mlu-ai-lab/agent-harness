"""The recommender reference agent's tools (B2, #158): read-only queries over
the shop's synthetic data in `data/`, with the standard library alone.

Each call loads the CSV files into an in-memory SQLite database, so a tool
keeps no state between calls and never changes the files. `scripts/
recommender_data.py` generates the data.

    cd examples/recommender
    just run recommender 'Recommend 5 items for user user-007.' \
        --tools examples.recommender.tools --model <id>
"""

import csv
import sqlite3
from pathlib import Path

from agents.tools import tool

DATA = Path(__file__).parent / "data"
TABLES = {
    "users": ["user_id", "name", "email", "phone", "city", "joined"],
    "categories": ["name", "description"],
    "items": ["item_id", "title", "category", "price"],
    "interactions": ["user_id", "item_id", "event", "date"],
}
MAX_ROWS = 200
POPULARITY = """
    select i.item_id, i.title, i.category, i.price, count(x.item_id) as interactions
    from items i left join interactions x on x.item_id = i.item_id
"""


def _database() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    for table, columns in TABLES.items():
        db.execute(f"create table {table} ({', '.join(columns)})")
        with (DATA / f"{table}.csv").open(newline="") as stream:
            rows = [tuple(row[c] for c in columns) for row in csv.DictReader(stream)]
        marks = ", ".join("?" * len(columns))
        db.executemany(f"insert into {table} values ({marks})", rows)
    db.execute("update items set price = cast(price as real)")
    db.execute("pragma query_only = on")
    return db


def _check_user(db: sqlite3.Connection, user_id: str) -> sqlite3.Row:
    user = db.execute("select * from users where user_id = ?", (user_id,)).fetchone()
    if user is None:
        raise ValueError(f"no user {user_id!r}; user ids look like user-007")
    return user


def _check_category(db: sqlite3.Connection, category: str) -> None:
    if not db.execute(
        "select 1 from categories where name = ?", (category,)
    ).fetchone():
        names = [row[0] for row in db.execute("select name from categories")]
        raise ValueError(f"no category {category!r}; the categories are {names}")


@tool
def user_history(user_id: str) -> dict:
    """A user's profile and every item they have viewed or bought, oldest first,
    with how many of those items fall in each category."""
    db = _database()
    user = _check_user(db, user_id)
    interactions = db.execute(
        "select x.item_id, i.title, i.category, x.event, x.date"
        " from interactions x join items i on i.item_id = x.item_id"
        " where x.user_id = ? order by x.date, x.item_id",
        (user_id,),
    ).fetchall()
    categories: dict[str, int] = {}
    for row in interactions:
        categories[row["category"]] = categories.get(row["category"], 0) + 1
    return {
        "user": dict(user),
        "interactions": [dict(row) for row in interactions],
        "categories": dict(sorted(categories.items(), key=lambda c: -c[1])),
    }


@tool
def unseen_items(user_id: str, category: str | None = None, limit: int = 10) -> list:
    """Items the user has never viewed or bought, most popular first, optionally
    in one category: the only items to recommend."""
    db = _database()
    _check_user(db, user_id)
    if category is not None:
        _check_category(db, category)
    rows = db.execute(
        POPULARITY + " where i.item_id not in"
        " (select item_id from interactions where user_id = ?)"
        " and (? is null or i.category = ?)"
        " group by i.item_id order by interactions desc, i.item_id limit ?",
        (user_id, category, category, max(0, min(limit, MAX_ROWS))),
    ).fetchall()
    return [dict(row) for row in rows]


@tool
def catalogue(category: str | None = None) -> list:
    """Every item in the catalogue, or in one category, with its price and how
    many interactions it has had."""
    db = _database()
    if category is not None:
        _check_category(db, category)
    rows = db.execute(
        POPULARITY
        + " where (? is null or i.category = ?) group by i.item_id order by i.item_id",
        (category, category),
    ).fetchall()
    return [dict(row) for row in rows]


@tool
def category_trends(months: int = 3) -> dict:
    """Interactions per category in each of the data's last `months` months, and
    how each changed in the last month against the month before."""
    db = _database()
    recent = [
        row[0]
        for row in db.execute(
            "select distinct substr(date, 1, 7) as month from interactions"
            " order by month desc limit ?",
            (max(2, months),),
        )
    ][::-1]
    counts = {
        (row[0], row[1]): row[2]
        for row in db.execute(
            "select i.category, substr(x.date, 1, 7), count(*)"
            " from interactions x join items i on i.item_id = x.item_id"
            " group by 1, 2"
        )
    }
    last, before = recent[-1], recent[-2]
    names = [row[0] for row in db.execute("select name from categories")]
    change = {n: counts.get((n, last), 0) - counts.get((n, before), 0) for n in names}
    names.sort(key=lambda n: -change[n])
    return {
        "last_month": last,
        "compared_with": before,
        "grew_most": names[0],
        "categories": [
            {
                "category": n,
                "by_month": {month: counts.get((n, month), 0) for month in recent},
                "change": change[n],
            }
            for n in names
        ],
    }


@tool
def query_data(sql: str) -> dict:
    """One read-only SQLite query over the tables users(user_id, name, email,
    phone, city, joined), categories(name, description), items(item_id, title,
    category, price) and interactions(user_id, item_id, event, date), where event
    is 'view' or 'purchase' and date is YYYY-MM-DD; at most 200 rows."""
    cursor = _database().execute(sql)
    columns = [d[0] for d in cursor.description or []]
    return {"columns": columns, "rows": [list(r) for r in cursor.fetchmany(MAX_ROWS)]}
