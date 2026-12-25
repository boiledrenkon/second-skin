# ------------------------------------------------------------------------------
# CLI                                                                          |
# ------------------------------------------------------------------------------
# One-shot commands over Discord's HTTP API. No gateway connection, so neither
# the Discord app nor ./run has to be open.
import argparse
import asyncio
import sys
from datetime import datetime as dt, tzinfo
from typing import Any, Callable, Optional

import discord

from src.core import chisel, serf
from src.core.serf import Intern
from src.util import (
    open_toml,
    resolve_input,
    resolve_user_token,
    resolve_users,
    resolve_zone,
)

TEXT_CHANNEL_TYPES = (0, 5)  # text, announcement
FORUM_CHANNEL_TYPES = (15, 16)  # forum, media; these only hold threads


# ------------------------------------------------------------------------------
# ARGUMENTS                                                                    |
# ------------------------------------------------------------------------------
def form_key(value: str) -> int:
    key = int(value)
    if not 1 <= key <= 15:
        raise argparse.ArgumentTypeError("must be 1-15")
    return key


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cli")
    parser.add_argument("user", help="account name from src/tokens.toml")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("servers", help="list servers in src/servers.toml")

    channels = commands.add_parser("channels", help="list a server's text channels")
    channels.add_argument("guild", help="server name or id")

    note = commands.add_parser("note", help="save messages to scrolls/logs")
    _add_collection(note, [who + how for who in "mga" for how in "knd"])
    note.add_argument(
        "--key",
        type=form_key,
        default=1,
        help="editor key: 1 list, 2 full list, 4 map, 8 full map; add to combine",
    )

    delete = commands.add_parser("delete", help="delete your own messages")
    _add_collection(delete, ["mk", "mn", "md"])
    delete.add_argument("-y", "--yes", action="store_true", help="don't ask first")

    sendto = commands.add_parser("sendto", help="send a message")
    _add_place(sendto)
    sendto.add_argument("message", nargs="+")
    return parser


def _add_place(parser: argparse.ArgumentParser) -> Any:
    place = parser.add_mutually_exclusive_group(required=True)
    place.add_argument("-s", "--server", help="server name; uses its gen channel")
    place.add_argument("-c", "--channel", type=int, help="channel id")
    return place


def _add_collection(parser: argparse.ArgumentParser, flags: list[str]) -> None:
    parser.add_argument("flags", choices=flags, metavar="flags", help=", ".join(flags))
    parser.add_argument("date", nargs="?", help="start date, MMDDYYYY")
    parser.add_argument("target", nargs="?", help="message count, for k")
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


async def _threads(client: discord.Client, channel: Any) -> list[Any]:
    """Every thread in a channel that you can read, oldest first."""
    # Only this endpoint, which the library doesn't wrap, lists active threads
    # without a gateway. It returns archived and private ones too.
    route = discord.http.Route(
        "GET", "/channels/{channel_id}/threads/search", channel_id=channel.id
    )
    params = {"sort_by": "creation_time", "sort_order": "desc", "limit": 25}
    threads: list[Any] = []
    while True:
        data = await client.http.request(route, params=params)
        threads += [
            discord.Thread(guild=channel.guild, state=client._connection, data=d)
            for d in data["threads"]
        ]
        await asyncio.sleep(serf.HISTORY_PAUSE)
        if not data["threads"] or not data["has_more"]:
            return threads[::-1]
        params["max_id"] = threads[-1].id


async def _guild_places(
    client: discord.Client, guild_id: int, start: Optional[dt]
) -> list[Any]:
    """A server's text channels, each followed by its threads, and forum posts.

    Threads with no messages since start are left out.
    """
    since = discord.utils.time_snowflake(start) if start else 0
    places: list[Any] = []
    types = TEXT_CHANNEL_TYPES + FORUM_CHANNEL_TYPES
    for channel in await _guild_channels(client, guild_id, types):
        forum = isinstance(channel, discord.ForumChannel)
        if not forum:
            places.append(channel)
        try:
            threads = await _threads(client, channel)
        except discord.Forbidden:
            if forum:  # for a text channel, _collect says so
                print(f"Skipped {channel}: no access")
            continue
        places += [
            thread
            for thread in threads
            if thread.last_message_id is None or thread.last_message_id >= since
        ]
    return places


async def _places(client: discord.Client, config: dict, args: Any) -> list[Any]:
    if getattr(args, "guild", None):
        start, _ = resolve_input(args.date, args.target, config)
        return await _guild_places(client, _guild_id(config, args.guild), start)
    return [await _channel(client, _channel_id(config, args))]


# ------------------------------------------------------------------------------
# COMMANDS                                                                     |
# ------------------------------------------------------------------------------
async def _checked_places(client: discord.Client, config: dict, args: Any) -> list[Any]:
    """_places, but bad dates or flags fail before any request."""
    start, target = resolve_input(args.date, args.target, config)
    Intern(client.user).setup(args.flags, None, start, target, resolve_users(config))
    return await _places(client, config, args)


async def _collect(
    client: discord.Client,
    config: dict,
    args: Any,
    places: list[Any],
    keep: Callable[[int, int, list[Any]], None],
    ledger: Optional[chisel.Ledger] = None,
) -> None:
    """Pass each page to keep(channel id, last message id, matching messages).

    Continues from ledger, if given.
    """
    start, target = resolve_input(args.date, args.target, config)
    users = resolve_users(config)
    intern = Intern(client.user)
    count = ledger.count if ledger else 0
    cursors = ledger.cursors if ledger else {}

    for channel in places:
        left = None if target is None else target - count
        if args.flags[1] == "k" and left < 1:
            break
        cursor = cursors.get(channel.id)
        intern.setup(args.flags, channel, start, left, users, cursor)
        try:
            async for last, basket in intern.pages():
                count += len(basket)
                keep(channel.id, last, basket)
        except discord.Forbidden:
            if not args.guild:
                raise
            print(f"Skipped {channel}: no access")


async def _note(client: discord.Client, config: dict, args: Any) -> None:
    places = await _checked_places(client, config, args)
    if not places:
        print("No messages found")
        return
    start, target = resolve_input(args.date, args.target, config)
    if args.guild:
        place = f"guild {_guild_id(config, args.guild)}"
    else:
        place = f"channel {_channel_id(config, args)}"
    users = sorted(resolve_users(config)) if args.flags[0] == "g" else None
    run = [client.user.id, args.flags, str(start), target, place, users]
    folder = chisel.shelf(args.user, places[0], whole_server=bool(args.guild))
    with chisel.Ledger(args.key, run, folder) as ledger:
        await _collect(client, config, args, places, ledger.add, ledger)


async def _delete(client: discord.Client, config: dict, args: Any) -> None:
    whisps: list[Any] = []
    places = await _checked_places(client, config, args)
    await _collect(
        client, config, args, places, lambda _, __, basket: whisps.extend(basket)
    )
    if not whisps:
        print("No messages found")
        return
    if not args.yes and not _confirm(whisps, resolve_zone(config)):
        return
    deleted, skipped = await Intern(client.user).shred(whisps)
    print(f"Deleted {deleted}, skipped {skipped}")


def _confirm(whisps: list[Any], zone: tzinfo) -> bool:
    first = min(whisp.created_at for whisp in whisps).astimezone(zone)
    last = max(whisp.created_at for whisp in whisps).astimezone(zone)
    places = ", ".join(dict.fromkeys(str(whisp.channel) for whisp in whisps))
    try:
        answer = input(
            f"\nDelete {len(whisps)} messages from {places}, "
            f"{first:%Y-%m-%d} to {last:%Y-%m-%d}? [y/N] "
        )
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


async def run(args: argparse.Namespace) -> None:
    config = open_toml("servers")
    if args.command == "servers":
        for name, entry in config.get("servers", {}).items():
            print(f"{name}\t{entry.get('id')}")
        return

    token = resolve_user_token(args.user)
    client = discord.Client()
    try:
        await client.login(token)
        if args.command == "channels":
            guild_id = _guild_id(config, args.guild)
            for channel in await _guild_channels(client, guild_id):
                print(f"{channel.id}\t{channel}")
        elif args.command == "note":
            await _note(client, config, args)
        elif args.command == "delete":
            await _delete(client, config, args)
        elif args.command == "sendto":
            channel = (await _places(client, config, args))[0]
            await channel.send(" ".join(args.message))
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
