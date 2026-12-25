from datetime import datetime as dt
from inspect import iscoroutinefunction
from functools import wraps
import os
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


def resolve_input(start_date, cache_size, config):
    if start_date:
        if len(start_date) != 8 or not start_date.isdigit():
            raise ValueError(f"Bad date '{start_date}': use MMDDYYYY")
        start_date = dt.strptime(start_date, "%m%d%Y").replace(
            tzinfo=resolve_zone(config)
        )
    if cache_size:
        cache_size = int(cache_size)
    return start_date or None, cache_size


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
