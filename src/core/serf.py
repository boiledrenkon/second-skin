import asyncio
from datetime import datetime as dt, timedelta
from typing import Any, AsyncIterator, Callable, Collection, Optional

import discord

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
        collect_flags: str,
        channel: Any,
        start: Optional[dt],
        target: Optional[int],
        users: Optional[Collection[int]] = None,
        cursor: Optional[int] = None,
    ) -> None:
        """Prepare a collection run. start needs a timezone.

        cursor is the id of the last message an earlier run got to.
        """
        self.reset()
        self.whisp_cache = []

        self._channel = channel
        self._start = start
        self._sun = start
        # history() skips the whole millisecond of a datetime cursor.
        self._cursor = start and start - timedelta(milliseconds=1)
        if cursor is not None:
            self._cursor = discord.Object(cursor)
            self._sun = self._cursor.created_at
        self._user_group = users
        self._set_modes(collect_flags, target)

    def reset(self) -> None:
        self.whisp_cache = None

        self._channel = None
        self._ama_cb = None
        self._reap_cb = None
        self._start = None
        self._sun = None  # created_at of the last message seen
        self._cursor = None  # where the next page starts
        self._count = 0  # matching messages so far

        # Optional
        self._user_group = None  # user ids, for g
        self._target = None  # message count, only set for k
        self._end = None  # end of the day, only set for d

    def _how_to_div(self, ing: str) -> Callable:
        def the_user(whisp) -> bool:
            return whisp.author == self._user

        def a_user(whisp) -> bool:
            return whisp.author.id in self._user_group

        def any_user(_) -> bool:
            return True

        breath: dict[str, Callable] = {"m": the_user, "g": a_user, "a": any_user}
        return breath[ing]

    def _how_to_reap(self, ing: str) -> Callable:
        def some() -> bool:
            return self._count < self._target

        def alll() -> bool:
            return True  # pages() stops when the channel runs out

        def day() -> bool:
            return self._sun < self._end

        slic: dict[str, Callable] = {"k": some, "n": alll, "d": day}
        return slic[ing]

    def _set_modes(self, collect_flags: str, target: Optional[int]) -> None:
        sea, land = collect_flags[:1], collect_flags[1:]
        if sea not in ("m", "g", "a") or land not in ("k", "n", "d"):
            raise ValueError(f"Bad flags '{collect_flags}': use m/g/a then k/n/d")
        if sea == "g" and not self._user_group:
            raise ValueError("Flag g needs a [users] table in src/servers.toml")
        if land == "k":
            if target is None or target < 1:
                raise ValueError("Flag k needs a message count")
            self._target = target
        if land == "d":
            if self._start is None:
                raise ValueError("Flag d needs a date")
            # Midnight to midnight, even if the clocks change in between.
            self._end = self._start + timedelta(days=1)
        self._ama_cb = self._how_to_div(sea)
        self._reap_cb = self._how_to_reap(land)

    async def ama(self) -> Optional[list[Any]]:
        """Next page of matching messages, or None once the channel runs out."""
        history = self._channel.history(
            limit=200, oldest_first=True, after=self._cursor
        )
        whisps = [whisp async for whisp in history]
        if not whisps:
            return None
        self._cursor = whisps[-1]
        self._sun = whisps[-1].created_at
        basket = [
            whisp
            for whisp in whisps
            if self._ama_cb(whisp)
            and (self._end is None or whisp.created_at < self._end)
        ]
        await asyncio.sleep(HISTORY_PAUSE)
        return basket

    async def pages(self) -> AsyncIterator[tuple[int, list[Any]]]:
        """Yield (id of the last message read, matching messages) per page."""
        while self._reap_cb():
            basket = await self.ama()
            if basket is None:
                break
            if self._target is not None:
                # Pages overshoot, and shred() deletes whatever is in here.
                del basket[self._target - self._count :]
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


def server_lines(guilds: Collection[Any], config: dict) -> list[str]:
    """Servers as "id, name", plus any name they have in servers.toml."""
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
    flags: str,
    start: Optional[dt],
    target: Optional[int],
    users: Collection[int],
    keep: Callable[[int, int, list[Any]], None],
    ledger: Any = None,
    required: Any = None,
) -> None:
    """Collect from each place in turn, continuing from ledger, if given.

    Passes each page to keep(channel id, last message id, matching messages).
    Places you can't read are skipped, except for required.
    """
    intern = Intern(user)
    count = ledger.count if ledger else 0
    cursors = dict(ledger.cursors) if ledger else {}
    for place in places:
        left = None if target is None else target - count
        if flags[1] == "k" and left < 1:
            break
        intern.setup(flags, place, start, left, users, cursors.get(place.id))
        try:
            async for last, basket in intern.pages():
                count += len(basket)
                keep(place.id, last, basket)
        except discord.Forbidden:
            if place is required:
                raise
            print(f"Skipped {place}: no access")
