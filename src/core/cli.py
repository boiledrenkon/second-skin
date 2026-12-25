# ------------------------------------------------------------------------------
# CLI                                                                          |
# ------------------------------------------------------------------------------
# One-shot commands over Discord's HTTP API. No gateway connection, so neither
# the Discord app nor ./run has to be open.
import argparse
import asyncio
import os
import re
import sys
from datetime import datetime as dt, tzinfo
from typing import Any, Optional

import discord

from src.core import chisel, serf
from src.core.serf import Intern
from src.core.stone import FORMATS
from src.util import (
    HOW,
    WHO,
    Query,
    resolve_query,
    open_toml,
    resolve_user_token,
    resolve_zone,
)

TEXT_CHANNEL_TYPES = (0, 5)  # text, announcement
FORUM_CHANNEL_TYPES = (15, 16)  # forum, media; these only hold threads
SEARCH_PAGE = 25  # results per request, the most Discord gives
MESSAGE_LINK = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(?:@me|\d+)/(\d+)/(\d+)"
)


# ------------------------------------------------------------------------------
# ARGUMENTS                                                                    |
# ------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cli")
    parser.add_argument("user", help="account name from src/tokens.toml")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("servers", help="list your servers")

    channels = commands.add_parser("channels", help="list a server's text channels")
    channels.add_argument("guild", help="server name or id")

    commands.add_parser("dms", help="list your DMs and group DMs")

    note = commands.add_parser("note", help="save messages to scrolls/logs")
    _add_collection(note, WHO, newest=False)
    _add_format(note)

    search = commands.add_parser("search", help="print messages containing some text")
    search.add_argument("text", help="words to look for, quoted if more than one")
    _add_collection(search, WHO, newest=True)

    note_links = commands.add_parser("note-links", help="save exactly these messages")
    note_links.add_argument("links", nargs="+", metavar="link", help="message link")
    _add_format(note_links)

    delete = commands.add_parser("delete", help="delete your own messages")
    _add_collection(delete, ("me",), newest=True)
    delete.add_argument("-y", "--yes", action="store_true", help="don't ask first")

    links = commands.add_parser(
        "delete-links", help="delete exactly these messages of yours"
    )
    links.add_argument("links", nargs="+", metavar="link", help="message link")
    links.add_argument("-y", "--yes", action="store_true", help="don't ask first")

    sendto = commands.add_parser("sendto", help="send a message")
    _add_place(sendto)
    sendto.add_argument("message", nargs="+")
    return parser


def _add_format(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        nargs="+",
        choices=FORMATS,
        default=["list"],
        metavar="FORMAT",
        help=f"one or more of {', '.join(FORMATS)} (default: list); one file each",
    )


def _add_place(parser: argparse.ArgumentParser) -> Any:
    place = parser.add_mutually_exclusive_group(required=True)
    place.add_argument("-s", "--server", help="server name; uses its gen channel")
    place.add_argument("-c", "--channel", type=int, help="channel id")
    return place


def _add_collection(
    parser: argparse.ArgumentParser, who: tuple[str, ...], newest: bool
) -> None:
    parser.add_argument("who", choices=who, help="whose messages")
    parser.add_argument(
        "how",
        choices=HOW,
        help="num: this many; now: everything up to now; date: a day or range",
    )
    parser.add_argument(
        "when",
        nargs="*",
        help="num COUNT [FROM [TO]], now [FROM], date FROM [TO]; "
        "dates are MMDDYYYY or MMDDYYYY-HHMM",
    )
    direction = parser.add_mutually_exclusive_group()
    for name, value in (("newest", True), ("oldest", False)):
        direction.add_argument(
            f"--{name}",
            dest="newest",
            action="store_const",
            const=value,
            default=newest,
            help=f"{name} first" + (" (default)" if value == newest else ""),
        )
    _add_place(parser).add_argument(
        "-g", "--guild", help="server name or id; covers every text channel and thread"
    )


# ------------------------------------------------------------------------------
# PLACES                                                                       |
# ------------------------------------------------------------------------------
def _server(config: dict, name: str) -> dict:
    servers = config.get("servers", {})
    if name not in servers:
        raise ValueError(f"Unknown server '{name}'. Known: {', '.join(servers)}")
    return servers[name]


def _guild_id(config: dict, name: str) -> int:
    return int(name) if name.isdigit() else int(_server(config, name)["id"])


def _channel_id(config: dict, args: Any) -> int:
    return args.channel or int(_server(config, args.server)["gen"])


async def _channel(client: discord.Client, channel_id: int) -> Any:
    channel = await client.fetch_channel(channel_id)
    if not isinstance(channel, discord.abc.Messageable):
        raise ValueError(f"{channel_id} is not a text channel")
    # Without a gateway there is no guild cache, so fetch_channel leaves a
    # nameless placeholder here; folders and full formats need the real one.
    if getattr(channel, "guild", None) is not None:
        channel.guild = await client.fetch_guild(channel.guild.id)
    return channel


async def _guild_channels(
    client: discord.Client, guild_id: int, types: tuple[int, ...] = TEXT_CHANNEL_TYPES
) -> list[Any]:
    # Not Guild.fetch_channels(): it raises on channel types it doesn't know, so
    # a single new kind of channel would break the whole server.
    guild = await client.fetch_guild(guild_id)
    data = await client.http.get_all_guild_channels(guild_id)
    return [
        (discord.ForumChannel if d["type"] in FORUM_CHANNEL_TYPES else discord.TextChannel)(
            state=client._connection, guild=guild, data=d
        )
        for d in sorted(data, key=lambda d: d["position"])
        if d["type"] in types
    ]


async def _guild_places(
    client: discord.Client, guild_id: int, start: Optional[dt]
) -> list[Any]:
    """A server's text channels, each followed by its threads, and forum posts."""
    places: list[Any] = []
    types = TEXT_CHANNEL_TYPES + FORUM_CHANNEL_TYPES
    for channel in await _guild_channels(client, guild_id, types):
        forum = isinstance(channel, discord.ForumChannel)
        if not forum:
            places.append(channel)
        try:
            places += await serf.threads(client, channel, start)
        except discord.Forbidden:
            if forum:  # for a text channel, sweep() says so
                print(f"Skipped {channel}: no access")
    return places


async def _places(
    client: discord.Client, config: dict, args: Any, query: Optional[Query] = None
) -> list[Any]:
    if getattr(args, "guild", None):
        return await _guild_places(client, _guild_id(config, args.guild), query.start)
    channel = await _channel(client, _channel_id(config, args))
    if args.command == "note":
        return await serf.with_threads(client, channel, query.start)
    return [channel]  # delete and sendto only touch what was named


# ------------------------------------------------------------------------------
# COMMANDS                                                                     |
# ------------------------------------------------------------------------------
async def _note(client: discord.Client, config: dict, args: Any, query: Query) -> None:
    places = await _places(client, config, args, query)
    if not places:
        print("No messages found")
        return
    if args.guild:
        place = f"guild {_guild_id(config, args.guild)}"
    else:
        place = f"channel {_channel_id(config, args)}"
    run = [client.user.id, place, *map(str, query)]
    folder = chisel.shelf(args.user, places[0], whole_server=bool(args.guild))
    with chisel.Ledger(args.format, run, folder) as ledger:
        required = None if args.guild else places[0]
        await serf.sweep(client.user, places, query, ledger.add, ledger, required)


async def _search(
    client: discord.Client, config: dict, args: Any, query: Query
) -> None:
    """Print matches from Discord's own search, one per line, saving nothing."""
    if args.guild:
        place = guild = await client.fetch_guild(_guild_id(config, args.guild))
    else:
        place = await _channel(client, _channel_id(config, args))
        guild = getattr(place, "guild", None)
    filters: dict[str, Any] = {}
    if query.who != "everyone":
        ids = query.users if query.who == "users" else (client.user.id,)
        filters["authors"] = [discord.Object(user_id) for user_id in ids]
    if query.start:
        filters["after"] = discord.Object(discord.utils.time_snowflake(query.start) - 1)
    if query.end:
        filters["before"] = discord.Object(discord.utils.time_snowflake(query.end))
    zone = resolve_zone(config)
    found = 0
    async for whisp in place.search(
        args.text, limit=query.count, oldest_first=not query.newest, **filters
    ):
        found += 1
        # Not jump_url: without a gateway, a server's results don't know their server.
        link = (
            f"https://discord.com/channels/{guild.id if guild else '@me'}"
            f"/{whisp.channel.id}/{whisp.id}"
        )
        when = f"{whisp.created_at.astimezone(zone):%Y-%m-%d %H:%M}"
        text = " ".join(whisp.content.split())
        print(f"{link}\t{when}\t{whisp.author.name}\t{text}")
        if found % SEARCH_PAGE == 0:
            await asyncio.sleep(serf.HISTORY_PAUSE)
    if not found:
        print("No messages found")


async def _delete(client: discord.Client, config: dict, args: Any, query: Query) -> None:
    whisps: list[Any] = []
    places = await _places(client, config, args, query)
    await serf.sweep(
        client.user,
        places,
        query,
        lambda _, __, basket: whisps.extend(basket),
        required=None if args.guild else places[0],
    )
    await _shred(client, config, args, whisps)


def _read_links(links: list[str]) -> dict[int, list[int]]:
    """Message ids by channel id, without repeats."""
    targets: dict[int, dict[int, None]] = {}  # inner dicts as ordered sets
    for link in links:
        match = MESSAGE_LINK.fullmatch(link)
        if match is None:
            raise ValueError(f"Not a message link: '{link}'")
        channel_id, message_id = map(int, match.groups())
        targets.setdefault(channel_id, {})[message_id] = None
    return {channel_id: list(ids) for channel_id, ids in targets.items()}


async def _fetch_links(
    client: discord.Client, targets: dict[int, list[int]]
) -> list[Any]:
    whisps: list[Any] = []
    for channel_id, message_ids in targets.items():
        channel = await _channel(client, channel_id)
        for message_id in message_ids:
            await asyncio.sleep(serf.HISTORY_PAUSE)
            try:
                whisps.append(await channel.fetch_message(message_id))
            except discord.NotFound:  # e.g. deleted by an earlier, interrupted run
                print(f"Not found: {message_id} in {channel}")
    return whisps


async def _delete_links(
    client: discord.Client, config: dict, args: Any, targets: dict[int, list[int]]
) -> None:
    whisps = await _fetch_links(client, targets)
    for whisp in whisps:
        # Discord itself lets moderators delete other people's.
        if whisp.author != client.user:
            raise ValueError(f"Not your message, nothing deleted: {whisp.jump_url}")
    await _shred(client, config, args, whisps)


async def _note_links(
    client: discord.Client, args: Any, targets: dict[int, list[int]]
) -> None:
    places: dict[int, list[Any]] = {}
    for whisp in await _fetch_links(client, targets):
        places.setdefault(whisp.channel.id, []).append(whisp)
    if not places:
        print("No messages found")
        return
    # The channel's folder, or the closest one that covers them all.
    folder = os.path.commonpath(
        [chisel.shelf(args.user, whisps[0].channel) for whisps in places.values()]
    )
    run = [client.user.id, "links", *sorted(map(str, targets.items()))]
    with chisel.Ledger(args.format, run, folder) as ledger:
        for channel_id, whisps in places.items():
            if channel_id not in ledger.cursors:  # saved before a crash
                ledger.add(channel_id, whisps[-1].id, whisps)


async def _shred(
    client: discord.Client, config: dict, args: Any, whisps: list[Any]
) -> None:
    """Delete whisps, asking first unless told not to."""
    if not whisps:
        print("No messages found")
        return
    if not args.yes and not _confirm(whisps, resolve_zone(config)):
        return
    deleted, skipped = await Intern(client.user).shred(whisps)
    print(f"Deleted {deleted}, skipped {skipped}")


def _confirm(whisps: list[Any], zone: tzinfo) -> bool:
    try:
        answer = input(f"\n{serf.deletion_question(whisps, zone)} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


async def run(args: argparse.Namespace) -> None:
    config = open_toml("config")
    query = None
    if args.command in ("note", "search", "delete"):  # bad input fails before any request
        query = resolve_query([args.who, args.how, *args.when], config, args.newest)
    elif args.command in ("note-links", "delete-links"):
        targets = _read_links(args.links)
    if args.command == "search" and not args.text.strip():
        raise ValueError("search needs some text")
    token = resolve_user_token(args.user)
    client = discord.Client()
    try:
        await client.login(token)
        if args.command == "servers":
            print("\n".join(serf.server_lines(await client.fetch_guilds(), config)))
        elif args.command == "channels":
            guild_id = _guild_id(config, args.guild)
            for channel in await _guild_channels(client, guild_id):
                print(f"{channel.id}\t{channel}")
        elif args.command == "dms":
            for channel in await client.fetch_private_channels():
                # str() of a DM is "Direct Message with name#0"; groups have no recipient.
                person = getattr(channel, "recipient", None)
                print(f"{channel.id}\t{person.name if person else channel}")
        elif args.command == "note":
            await _note(client, config, args, query)
        elif args.command == "note-links":
            await _note_links(client, args, targets)
        elif args.command == "search":
            await _search(client, config, args, query)
        elif args.command == "delete":
            await _delete(client, config, args, query)
        elif args.command == "delete-links":
            await _delete_links(client, config, args, targets)
        elif args.command == "sendto":
            channel = (await _places(client, config, args))[0]
            sent = await channel.send(" ".join(args.message))
            print(sent.jump_url)
    finally:
        await client.close()


def main(argv: Optional[list[str]] = None) -> None:
    args = build_parser().parse_args(argv)
    try:
        asyncio.run(run(args))
    except (discord.DiscordException, ValueError, OSError) as e:
        sys.exit(f"Error: {e}")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
