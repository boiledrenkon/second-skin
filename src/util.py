from datetime import datetime as dt
from inspect import iscoroutinefunction
from functools import wraps
import os
import re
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
    with open(os.path.join(SRC_DIR, f"{file}.toml"), "r") as masks:
        souls = tl.load(masks)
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
    """The timezone typed dates are in, from servers.toml."""
    name = config.get("timezone", "UTC")
    try:
        return ZoneInfo(name)
    except (LookupError, OSError, TypeError, ValueError):
        raise ValueError(
            f"Bad timezone {name!r} in src/servers.toml: use a name like Europe/Paris"
        ) from None


def resolve_input(words, config):
    """Read "[date[-time]] [number ...]" as (start or None, numbers)."""
    words = list(words)
    start = None
    if words and re.fullmatch(r"\d{8}(-\d{4})?", words[0]):
        word = words.pop(0)
        try:
            start = dt.strptime(word, "%m%d%Y-%H%M" if "-" in word else "%m%d%Y")
        except ValueError:
            raise _bad_date(word) from None
        start = start.replace(tzinfo=resolve_zone(config))
    elif words and not re.fullmatch(r"\d{1,5}", words[0]):
        # A longer number is a mistyped date. As a count it would match everything.
        raise _bad_date(words[0])
    for word in words:
        if not re.fullmatch(r"\d+", word):
            raise ValueError(f"Not a number: {word}")
    return start, [int(word) for word in words]


def _bad_date(word):
    return ValueError(f"Bad date '{word}': use MMDDYYYY or MMDDYYYY-HHMM")


def resolve_users(config) -> set[int]:
    """User ids from the [users] table (name = id) in servers.toml."""
    return {int(user_id) for user_id in config.get("users", {}).values()}


# ------------------------------------------------------------------------------
# FORMS                                                                        |
# ------------------------------------------------------------------------------
def powerset(seq):
    if len(seq) <= 1:
        yield seq
        yield []
    else:
        for item in powerset(seq[1:]):
            yield [seq[0]] + item
            yield item


def generate_table():
    return {sum(se): se for se in list(powerset([2**r for r in range(0, 4)]))}


def resolve_key(key):
    table = generate_table()
    formats = table.get(key)
    if formats:
        return formats
    else:
        print("No matching key found.")
        return []


# ------------------------------------------------------------------------------
# BROADCAST                                                                    |
# ------------------------------------------------------------------------------
def robo_caller():
    souls = open_toml("tokens")
    return souls["keys"]
