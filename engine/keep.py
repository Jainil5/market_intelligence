"""Keeps the result of slow calculations until the data behind them changes.

SQLite itself counts the changes to each table (the triggers below), so a change by the worker or the API is seen by
the app as well. A result also lasts no longer than the day it was made, because many calculations start from today.
"""

import pickle
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, date, datetime
from functools import wraps
from threading import Lock

from engine import database

MOST = 40  # results of one function
# What the view `tracked` is made from: the stocks the user follows.
FOLLOWED = ("instruments", "index_members", "settings", "transactions", "watchlist_items", "alerts")


def changes(tables: tuple[str, ...]) -> tuple[int, ...]:
    """A number for each table that is different after every change to it."""
    counted = {r["name"]: r["n"] for r in database.rows("SELECT name, n FROM changes")}
    return tuple(counted[t] for t in tables)  # a table that is not counted must fail here, not give old results


def until_changed(*tables: str) -> Callable:
    """Decorator. Every caller gets its own copy, so changing what came back does no harm."""
    def decorate(work: Callable) -> Callable:
        kept: OrderedDict[str, tuple[tuple, bytes]] = OrderedDict()
        lock = Lock()  # two screens at once: the second waits for the first, instead of doing the same work

        @wraps(work)
        def wrapped(*args, **kwargs):
            key = repr((database.path(), args, sorted(kwargs.items())))
            with lock:
                # Read before the work: a change halfway makes the next call do it again.
                state = (changes(tables), date.today(), datetime.now(UTC).date())
                if key in kept and kept[key][0] == state:
                    kept.move_to_end(key)
                    return pickle.loads(kept[key][1])  # our own bytes, from this process
                result = work(*args, **kwargs)
                kept[key] = (state, pickle.dumps(result, pickle.HIGHEST_PROTOCOL))
                if len(kept) > MOST:
                    kept.popitem(last=False)
                return result
        return wrapped
    return decorate
