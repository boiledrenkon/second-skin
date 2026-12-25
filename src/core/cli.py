# ------------------------------------------------------------------------------
# CLI                                                                          |
# ------------------------------------------------------------------------------
# One-shot commands over Discord's HTTP API. No gateway connection, so neither
# the Discord app nor ./run has to be open.
import argparse
import asyncio
import sys
from typing import Any, Optional

import discord

from src.core import chisel
from src.core.serf import Intern
from src.util import open_toml, resolve_input, resolve_user_token, resolve_users

TEXT_CHANNEL_TYPES = (0, 5)  # text, announcement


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
    parser.add_argument("date", nargs="?", help="start date, MMDDYYYY (UTC)")
    parser.add_argument("target", nargs="?", help="message count, for k")
    _add_place(parser).add_argument(
        "-g", "--guild", help="server name or id; covers every text channel"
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


async def _channel(client: discord.Client, channel_id: int) -> Any:
    channel = await client.fetch_channel(channel_id)
    if not isinstance(channel, discord.abc.Messageable):
        raise ValueError(f"{channel_id} is not a text channel")
    # Without a gateway there is no guild cache, so fetch_channel leaves a bare
    # Object here; the full message formats need a real Guild.
    if isinstance(getattr(channel, "guild", None), discord.Object):
        channel.guild = await client.fetch_guild(channel.guild.id)
    return channel


async def _guild_channels(client: discord.Client, guild_id: int) -> list[Any]:
    # Not Guild.fetch_channels(): 1.7.3 raises on channel types it doesn't know,
    # so a single forum channel would break the whole server.
    guild = await client.fetch_guild(guild_id)
    data = await client.http.get_all_guild_channels(guild_id)
    return [
        discord.TextChannel(state=client._connection, guild=guild, data=d)
        for d in sorted(data, key=lambda d: d["position"])
        if d["type"] in TEXT_CHANNEL_TYPES
    ]


async def _places(client: discord.Client, config: dict, args: Any) -> list[Any]:
    if getattr(args, "guild", None):
        return await _guild_channels(client, _guild_id(config, args.guild))
    channel_id = args.channel or int(_server(config, args.server)["gen"])
    return [await _channel(client, channel_id)]


# ------------------------------------------------------------------------------
# COMMANDS                                                                     |
# ------------------------------------------------------------------------------
async def _collect(
    client: discord.Client, config: dict, args: Any, whisps: list[Any]
) -> None:
    """Append matching messages to whisps, channel by channel.

    Fills a caller-owned list so a failure part-way still leaves the caller with
    everything collected before it.
    """
    start, target = resolve_input(args.date, args.target)
    users = resolve_users(config)
    intern = Intern(client.user)
    # Check the flags before making any requests.
    intern.setup(args.flags, None, start, target, users)

    for channel in await _places(client, config, args):
        left = None if target is None else target - len(whisps)
        if args.flags[1] == "k" and left < 1:
            break
        intern.setup(args.flags, channel, start, left, users)
        try:
            await intern.reap()
        except discord.Forbidden:
            if not args.guild:
                raise
            print(f"Skipped {channel}: no access")
        finally:
            whisps += intern.whisp_cache


async def _note(client: discord.Client, config: dict, args: Any) -> None:
    whisps: list[Any] = []
    try:
        await _collect(client, config, args, whisps)
    finally:
        if whisps:
            for path in chisel.editor(whisps, args.key):
                print(path)
        else:
            print("No messages found")


async def _delete(client: discord.Client, config: dict, args: Any) -> None:
    whisps: list[Any] = []
    await _collect(client, config, args, whisps)
    if not whisps:
        print("No messages found")
        return
    if not args.yes and not _confirm(whisps):
        return
    deleted, skipped = await Intern(client.user).shred(whisps)
    print(f"Deleted {deleted}, skipped {skipped}")


def _confirm(whisps: list[Any]) -> bool:
    first = min(whisp.created_at for whisp in whisps)
    last = max(whisp.created_at for whisp in whisps)
    places = ", ".join(dict.fromkeys(str(whisp.channel) for whisp in whisps))
    try:
        answer = input(
            f"\nDelete {len(whisps)} messages from {places}, "
            f"{first:%Y-%m-%d} to {last:%Y-%m-%d}? [y/N] "
        )
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


async def _login(client: discord.Client, token: str) -> None:
    await client.login(token, bot=False)
    # discord.py only fills in client.user from the gateway's READY event.
    # Without it, "my messages" matches nothing.
    data = await client.http.request(discord.http.Route("GET", "/users/@me"))
    state = client._connection
    state.user = discord.ClientUser(state=state, data=data)


async def run(args: argparse.Namespace) -> None:
    config = open_toml("servers")
    if args.command == "servers":
        for name, entry in config.get("servers", {}).items():
            print(f"{name}\t{entry.get('id')}")
        return

    token = resolve_user_token(args.user)
    client = discord.Client()
    try:
        await _login(client, token)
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
