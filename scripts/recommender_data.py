"""The recommender reference agent's synthetic data (B2, #158, ADR 0068).

    uv run python scripts/recommender_data.py [--out examples/recommender/data]

Writes users, categories, items and interactions as CSV, and `checks.json`: the
fixed user, the catalogue's item ids, that user's seen items, the item-id
pattern, and the fixed data question with its answer (ADR 0077). Seeded, so two
runs write byte-identical files, and the committed data is this script's output.

The users carry fake personal details (names, emails at example.com, phone
numbers from the 555-01xx range kept for fiction), for the guardrails block to
redact. Interactions run from June to November 2026; one category takes off in
November, so "which category grew last month?" has one clear answer.

It lives outside `examples/recommender/` because G6 keeps that folder to agent
files, @tool modules and data.
"""

import argparse
import csv
import json
import random
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

SEED = 158
OUT = Path(__file__).resolve().parents[1] / "examples" / "recommender" / "data"
FIXED_USER = "user-007"
ITEM_PATTERN = r"item-\d{3}"
GROWING = "Outdoor"  # the category that takes off in November
QUESTION = (
    "Which category grew the most last month (November 2026), by number of "
    "interactions compared with October 2026? Name the category."
)
START, END = date(2026, 6, 1), date(2026, 11, 30)
NOVEMBER = date(2026, 11, 1)

CATEGORIES = {
    "Books": (
        "Reading for every taste",
        ["Novel", "Atlas", "Cookbook", "Memoir", "Poetry", "Field Guide"],
    ),
    "Music": (
        "Instruments and records",
        ["Ukulele", "Vinyl", "Headphones", "Capo", "Speaker", "Metronome"],
    ),
    "Outdoor": (
        "Camping and hiking gear",
        ["Tent", "Backpack", "Lantern", "Stove", "Sleeping Bag", "Compass"],
    ),
    "Kitchen": (
        "Tools for cooking",
        ["Skillet", "Kettle", "Knife", "Grinder", "Wok", "Scale"],
    ),
    "Games": (
        "Board games and puzzles",
        ["Puzzle", "Chess Set", "Card Game", "Dice", "Trivia", "Strategy Game"],
    ),
    "Garden": (
        "Plants and garden tools",
        ["Trowel", "Planter", "Hose", "Seed Kit", "Pruner", "Compost Bin"],
    ),
    "Fitness": (
        "Training equipment",
        ["Yoga Mat", "Kettlebell", "Rope", "Roller", "Dumbbell", "Band"],
    ),
    "Travel": (
        "Bags and travel gear",
        ["Suitcase", "Pillow", "Adapter", "Organiser", "Daypack", "Wallet"],
    ),
}
ADJECTIVES = ["Classic", "Compact", "Deluxe", "Everyday", "Light", "Pro", "Smart"]
FIRST = ["Ava", "Ben", "Chloe", "Dev", "Ella", "Finn", "Grace", "Hamish", "Isla"]
FIRST += ["Jack", "Kiri", "Liam", "Mia", "Noah", "Olivia", "Priya", "Quinn", "Ruby"]
LAST = ["Nguyen", "Smith", "Patel", "Brown", "Wilson", "Taylor", "Chen", "Kelly"]
LAST += ["Martin", "Singh", "Walker", "Young", "Harris", "Lee", "King", "Wright"]
CITIES = ["Sydney", "Melbourne", "Brisbane", "Perth", "Adelaide", "Hobart"]
USERS = 30


def generate(seed: int = SEED) -> dict[str, list[list[str]]]:
    """Every CSV file's rows, header first."""
    rng = random.Random(seed)
    categories = [["name", "description"]]
    items = [["item_id", "title", "category", "price"]]
    for name, (description, nouns) in CATEGORIES.items():
        categories.append([name, description])
        for noun in nouns:
            title = f"{rng.choice(ADJECTIVES)} {noun}"
            price = f"{rng.randint(5, 180)}.{rng.choice(['00', '50', '95'])}"
            items.append([f"item-{len(items):03d}", title, name, price])
    by_category: dict[str, list[str]] = {}
    for item_id, _, category, _ in items[1:]:
        by_category.setdefault(category, []).append(item_id)

    users = [["user_id", "name", "email", "phone", "city", "joined"]]
    names = rng.sample([(f, last) for f in FIRST for last in LAST], USERS)
    for n, (first, last) in enumerate(names, start=1):
        joined = START - timedelta(days=rng.randint(30, 700))
        users.append(
            [
                f"user-{n:03d}",
                f"{first} {last}",
                f"{first}.{last}@example.com".lower(),
                f"+1-202-555-01{n - 1:02d}",
                rng.choice(CITIES),
                joined.isoformat(),
            ]
        )

    interactions = []
    days = (END - START).days
    for user_id, *_ in users[1:]:
        favourites = rng.sample(sorted(by_category), 2)
        favoured = [i for c in favourites for i in by_category[c]]
        everything = [row[0] for row in items[1:]]
        seen: set[str] = set()
        for _ in range(rng.randint(6, 12)):
            pool = favoured if rng.random() < 0.75 else everything
            choices = [i for i in pool if i not in seen]
            if not choices:
                continue
            item_id = rng.choice(choices)
            seen.add(item_id)
            day = START + timedelta(days=rng.randint(0, days))
            event = "purchase" if rng.random() < 0.3 else "view"
            interactions.append([user_id, item_id, event, day.isoformat()])
        if rng.random() < 0.6:  # November's trend: new outdoor gear
            for item_id in rng.sample(by_category[GROWING], 2):
                if item_id not in seen:
                    seen.add(item_id)
                    day = NOVEMBER + timedelta(days=rng.randint(0, 29))
                    interactions.append([user_id, item_id, "view", day.isoformat()])
    interactions.sort(key=lambda row: (row[3], row[0], row[1]))
    return {
        "categories": categories,
        "items": items,
        "users": users,
        "interactions": [["user_id", "item_id", "event", "date"], *interactions],
    }


def growth(tables: dict[str, list[list[str]]]) -> dict[str, int]:
    """Each category's November interactions less its October ones."""
    category = {row[0]: row[2] for row in tables["items"][1:]}
    months = Counter(
        (category[item_id], day[:7])
        for _, item_id, _, day in tables["interactions"][1:]
    )
    return {
        name: months[name, "2026-11"] - months[name, "2026-10"] for name in CATEGORIES
    }


def checks(tables: dict[str, list[list[str]]]) -> dict:
    changes = growth(tables)
    ranked = sorted(changes, key=changes.__getitem__, reverse=True)
    if ranked[0] != GROWING or changes[ranked[0]] - changes[ranked[1]] < 5:
        raise ValueError(f"no clear November growth: {changes}")
    seen = sorted({r[1] for r in tables["interactions"][1:] if r[0] == FIXED_USER})
    if len(seen) < 5:
        raise ValueError(f"{FIXED_USER} has too little history: {seen}")
    return {
        "user": FIXED_USER,
        "items": [row[0] for row in tables["items"][1:]],
        "seen": seen,
        "item_pattern": ITEM_PATTERN,
        "question": QUESTION,
        "answer": GROWING,
    }


def write(out: Path, seed: int = SEED) -> None:
    tables = generate(seed)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in tables.items():
        with (out / f"{name}.csv").open("w", newline="") as stream:
            csv.writer(stream, lineterminator="\n").writerows(rows)
    text = json.dumps(checks(tables), indent=2) + "\n"
    (out / "checks.json").write_text(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--seed", type=int, default=SEED)
    given = parser.parse_args()
    write(given.out, given.seed)
