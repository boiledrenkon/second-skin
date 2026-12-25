from datetime import datetime as dt, timedelta
from inspect import iscoroutinefunction
from functools import wraps
import os
import re
from typing import NamedTuple, Optional
from zoneinfo import ZoneInfo

import toml as tl


# Repo root, resolved relative to this file (src/util.py), so paths work no
# matter which directory ./run is launched from.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")


# -------------------------------------------------------------------------------
# PRINT                                                                        |
# -------------------------------------------------------------------------------
def gend():
    date = dt.now()
    return f"{date.day}-{date.month}-{date.year}"


def debug(func):
    @wraps(func)
    def ray(*args, **kwargs):
        print(f"Calling {func.__name__} with {args}, {kwargs}")
        result = func(*args, **kwargs)
        print(f"exiting {func.__name__}")
        return result

    @wraps(func)
    async def peat(*args, **kwargs):
        print(f"Calling {func.__name__} with {args}, {kwargs}")
        result = await func(*args, **kwargs)
        print(f"exiting {func.__name__}")
        return result

    return peat if iscoroutinefunction(func) else ray


# ------------------------------------------------------------------------------
# GENERAL                                                                      |
# ------------------------------------------------------------------------------
def open_toml(file: str):
    try:
        with open(os.path.join(SRC_DIR, f"{file}.toml"), "r") as masks:
            souls = tl.load(masks)
    except FileNotFoundError:
        raise FileNotFoundError(f"No src/{file}.toml: run ./install") from None
    return souls


# ------------------------------------------------------------------------------
# MAIN                                                                         |
# ------------------------------------------------------------------------------
def resolve_user_token(name):
    souls = open_toml("tokens")
    return (
        souls["tokens"][name]
        if souls["tokens"].get(name)
        else exit("Please use valid username")
    )


def resolve_zone(config) -> ZoneInfo:
    """The timezone typed dates are in, from config.toml."""
    name = config.get("timezone", "UTC")
    try:
        return ZoneInfo(name)
    except (LookupError, OSError, TypeError, ValueError):
        raise ValueError(
            f"Bad timezone {name!r} in src/config.toml: use a name like Europe/Paris"
        ) from None


WHO = ("me", "users", "everyone")
HOW = ("num", "now", "date")


class Query(NamedTuple):
    """Which messages to collect."""

    who: str
    users: tuple[int, ...]  # ids, for who == "users"
    count: Optional[int]
    start: Optional[dt]
    end: Optional[dt]  # the first moment after the range
    newest: bool  # which end to start from


def resolve_query(words, config, newest=False) -> Query:
    """Read one of these, after me, users or everyone:

    num COUNT [FROM [TO]], now [FROM], date FROM [TO]
    """
    who, how, *rest = *words, *[""] * (2 - len(words))
    if who not in WHO:
        raise ValueError(f"Expected me, users or everyone, not '{who}'")
    if how not in HOW:
        raise ValueError(f"Expected num, now or date after {who}, not '{how}'")
    users = tuple(sorted(resolve_users(config))) if who == "users" else ()
    if who == "users" and not users:
        raise ValueError("users needs a [users] table in src/config.toml")

    count = None
    if how == "num":
        # A longer number is a misplaced date, and would match everything.
        if not rest or not re.fullmatch(r"\d{1,5}", rest[0]) or int(rest[0]) < 1:
            raise ValueError("num needs a count first, from 1 to 99999")
        count = int(rest.pop(0))
    if how == "date" and not rest:
        raise ValueError("date needs a date: MMDDYYYY or MMDDYYYY-HHMM")
    if how == "now" and len(rest) > 1:
        raise ValueError("now takes one date: use date for a range")
    if len(rest) > 2:
        raise ValueError(f"Unexpected '{rest[2]}'")

    zone = resolve_zone(config)
    dates = [_date(word, zone) for word in rest]
    start = dates[0] if dates else None
    end = None
    if how == "date" or len(dates) == 2:
        end = dates[-1]
        if len(dates) == 1 or "-" not in rest[-1]:
            # Through the end of that day, even if the clocks change on it.
            end = end.replace(hour=0, minute=0) + timedelta(days=1)
        if end <= start:
            raise ValueError("The range ends before it starts")
    return Query(who, users, count, start, end, newest)


def _date(word, zone):
    if re.fullmatch(r"\d{8}(-\d{4})?", word):
        try:
            form = "%m%d%Y-%H%M" if "-" in word else "%m%d%Y"
            return dt.strptime(word, form).replace(tzinfo=zone)
        except ValueError:
            pass
    raise ValueError(f"Bad date '{word}': use MMDDYYYY or MMDDYYYY-HHMM")


def resolve_users(config) -> set[int]:
    """User ids from the [users] table (name = id) in config.toml."""
    return {int(user_id) for user_id in config.get("users", {}).values()}


# ------------------------------------------------------------------------------
# BROADCAST                                                                    |
# ------------------------------------------------------------------------------
def robo_caller():
    souls = open_toml("tokens")
    return souls["keys"]
