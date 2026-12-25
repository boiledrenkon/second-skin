import asyncio
from datetime import datetime as dt, timedelta, tzinfo
from typing import Any, AsyncIterator, Callable, Collection, Optional

import discord

from src.util import Query

HISTORY_PAUSE = 0.25
DELETE_PAUSE = 2
THREAD_ARCHIVED = 50083  # Discord error code


class Intern:
    def __init__(self, user: Any) -> None:
        # Static
        self._user = user

        # Operations
        self.reset()

    def setup(
        self,
        query: Query,
        channel: Any,
        cursor: Optional[int] = None,
        before: Optional[int] = None,
    ) -> None:
        """Prepare a collection run.

        cursor is the id of the last message an earlier run got to. Going from the
        newest, before is the message id to start below (default: now).
        """
        self.reset()
        self.whisp_cache = []

        self._query = query
        self._channel = channel
        self._sun = query.start
        # history() skips the whole millisecond of a datetime cursor.
        self._floor = query.start and query.start - timedelta(milliseconds=1)
        if query.newest:
            tops = [before, query.end and discord.utils.time_snowflake(query.end)]
            top = min((top for top in tops if top is not None), default=None)
            self._cursor = top and discord.Object(top)
        else:
            self._cursor = self._floor
        if cursor is not None:
            self._cursor = discord.Object(cursor)
            self._sun = self._cursor.created_at

    def reset(self) -> None:
        self.whisp_cache = None

        self._query: Optional[Query] = None
        self._channel = None
        self._sun = None  # created_at of the last message seen
        self._cursor = None  # where the next page starts
        self._floor = None  # nothing up to here is collected
        self._count = 0  # matching messages so far

    def _wanted(self, whisp: Any) -> bool:
        query = self._query
        if query.end is not None and whisp.created_at >= query.end:
            return False
        if query.who == "me":
            return whisp.author == self._user
        return query.who == "everyone" or whisp.author.id in query.users

    def _more(self) -> bool:
        """Whether to read on; pages() also stops when the channel runs out."""
        query = self._query
        if query.count is not None and self._count >= query.count:
            return False
        return query.newest or query.end is None or self._sun < query.end

    async def ama(self) -> Optional[list[Any]]:
        """Next page of matching messages, or None once the channel runs out."""
        newest = self._query.newest
        if newest:
            bounds = {"before": self._cursor, "after": self._floor}
        else:
            bounds = {"after": self._cursor}
        history = self._channel.history(limit=200, oldest_first=not newest, **bounds)
        whisps = [whisp async for whisp in history]
        if not whisps:
            return None
        self._cursor = whisps[-1]
        self._sun = whisps[-1].created_at
        basket = [whisp for whisp in whisps if self._wanted(whisp)]
        await asyncio.sleep(HISTORY_PAUSE)
        return basket

    async def pages(self) -> AsyncIterator[tuple[int, list[Any]]]:
        """Yield (id of the last message read, matching messages) per page."""
        while self._more():
            basket = await self.ama()
            if basket is None:
                break
            if self._query.count is not None:
                # Pages overshoot, and shred() deletes whatever is in here.
                del basket[self._query.count - self._count :]
            self._count += len(basket)
            print(f"\nCollecting from: {self._sun}")
            print(f"Basket size: {self._count}")
            yield self._cursor.id, basket

    async def reap(self) -> None:
        """Fill whisp_cache.

        Errors propagate so that a partial collection is never mistaken for a
        complete one; whatever was collected first stays in whisp_cache.
        """
        async for _, basket in self.pages():
            self.whisp_cache += basket

    async def shred(self, whisps: Optional[list[Any]] = None) -> tuple[int, int]:
        """Delete whisps (default: whisp_cache) and return (deleted, skipped).

        Messages Discord won't delete, such as system messages and those in
        archived threads, are skipped.
        """
        if whisps is None:
            whisps = self.whisp_cache
        print(
            f"""
                I  stawted at {dt.now()}
                \t-john_alite
                """
        )
        skipped = 0
        for count, whisp in enumerate(whisps, 1):
            print(f"#{count}", end="", flush=True)
            await asyncio.sleep(DELETE_PAUSE)
            try:
                await whisp.delete()
            except discord.HTTPException as e:
                refused = isinstance(e, (discord.Forbidden, discord.NotFound))
                if not refused and e.code != THREAD_ARCHIVED:
                    raise
                skipped += 1
                print(f" skipped: {e}")
        print(
            f"""\n
                I  finished at {dt.now()}
                \t-john_alite
                """
        )
        return len(whisps) - skipped, skipped


def deletion_question(whisps: Collection[Any], zone: tzinfo) -> str:
    first = min(whisp.created_at for whisp in whisps).astimezone(zone)
    last = max(whisp.created_at for whisp in whisps).astimezone(zone)
    places = ", ".join(dict.fromkeys(str(whisp.channel) for whisp in whisps))
    return (
        f"Delete {len(whisps)} message{'s' * (len(whisps) != 1)} from {places}, "
        f"{first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M}?"
    )


def server_lines(guilds: Collection[Any], config: dict) -> list[str]:
    """Servers as "id, name", plus any name they have in config.toml."""
    names = {int(s["id"]): name for name, s in config.get("servers", {}).items()}
    return [
        f"{guild.id}\t{guild.name}" + (f"\t({names[guild.id]})" if guild.id in names else "")
        for guild in sorted(guilds, key=lambda guild: guild.name.lower())
    ]


def channel_lines(guild: discord.Guild) -> list[str]:
    """A server's channels you can read as "id, name", with active threads indented."""
    lines = []
    for channel in guild.text_channels + guild.forums:
        if guild.me and not channel.permissions_for(guild.me).read_messages:
            continue
        lines.append(f"{channel.id}\t{channel}")
        lines += [f"    {thread.id}\t{thread}" for thread in channel.threads]
    return lines


async def threads(
    client: discord.Client, channel: Any, start: Optional[dt] = None
) -> list[Any]:
    """The threads in a channel that you can read, oldest first.

    Threads with no messages since start are left out.
    """
    # Only this endpoint, which the library doesn't wrap, lists active threads
    # without a gateway. It returns archived and private ones too.
    route = discord.http.Route(
        "GET", "/channels/{channel_id}/threads/search", channel_id=channel.id
    )
    params = {"sort_by": "creation_time", "sort_order": "desc", "limit": 25}
    since = discord.utils.time_snowflake(start) if start else 0
    found: list[Any] = []
    while True:
        data = await client.http.request(route, params=params)
        found += [
            discord.Thread(guild=channel.guild, state=client._connection, data=d)
            for d in data["threads"]
        ]
        await asyncio.sleep(HISTORY_PAUSE)
        if not data["threads"] or not data["has_more"]:
            break
        params["max_id"] = found[-1].id
    return [
        thread
        for thread in reversed(found)
        if thread.last_message_id is None or thread.last_message_id >= since
    ]


async def with_threads(
    client: discord.Client, channel: Any, start: Optional[dt]
) -> list[Any]:
    """A channel followed by its threads, if it's a kind that has them."""
    if not isinstance(channel, discord.TextChannel):
        return [channel]
    return [channel, *await threads(client, channel, start)]


async def sweep(
    user: Any,
    places: list[Any],
    query: Query,
    keep: Callable[[int, int, list[Any]], None],
    ledger: Any = None,
    required: Any = None,
    before: Optional[int] = None,
) -> None:
    """Collect from each place in turn, continuing from ledger, if given.

    Passes each page to keep(channel id, last message id, matching messages).
    Places you can't read are skipped, except for required.
    """
    intern = Intern(user)
    if query.newest and query.count is not None and len(places) > 1:
        if ledger and ledger.count:
            return  # everything was saved at once, below
        # The newest of all places together, so none can be kept until the end.
        best: list[Any] = []
        for place in places:
            floor = best[-1].created_at if len(best) == query.count else query.start
            intern.setup(query._replace(start=floor), place, before=before)
            try:
                best += [whisp async for _, basket in intern.pages() for whisp in basket]
            except discord.Forbidden:
                if place is required:
                    raise
                print(f"Skipped {place}: no access")
            best = sorted(best, key=lambda whisp: whisp.id, reverse=True)[: query.count]
        if best:
            keep(places[0].id, best[-1].id, best)
        return
    count = ledger.count if ledger else 0
    cursors = dict(ledger.cursors) if ledger else {}
    for place in places:
        left = None if query.count is None else query.count - count
        if left is not None and left < 1:
            break
        intern.setup(query._replace(count=left), place, cursors.get(place.id), before)
        try:
            async for last, basket in intern.pages():
                count += len(basket)
                keep(place.id, last, basket)
        except discord.Forbidden:
            if place is required:
                raise
            print(f"Skipped {place}: no access")
