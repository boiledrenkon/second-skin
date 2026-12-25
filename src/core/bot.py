import argparse
import logging
import sys
from datetime import datetime as dt
from functools import partial
from typing import Any, Optional, Sequence

import discord
from discord.ext import commands

from src.core import chisel, serf
from src.util import open_toml, resolve_input, resolve_user_token, resolve_users

MAX_GATEWAY_MESSAGE = 256 * 1024 * 1024  # bytes
MAX_CHAT_MESSAGE = 2000  # characters
USAGE = "<m|g|a><k|n|d> [MMDDYYYY[-HHMM]] [count] [newest|oldest]"


def location(server: dict) -> str:
    channel, guild = server.get("channel"), server.get("server")
    if channel is None:
        return f"{guild}, no channel set"
    return f"{channel}::{guild}" if guild else str(channel)


def pages(lines: list[str]) -> list[str]:
    """Join lines into as few chat messages as they fit in."""
    joined: list[str] = []
    for line in lines:
        if joined and len(joined[-1]) + 1 + len(line) <= MAX_CHAT_MESSAGE:
            joined[-1] += f"\n{line}"
        else:
            joined.append(line)
    return joined


class MessageCollector(commands.Bot):
    def __init__(self, account: str, extras: Sequence[type[commands.Cog]] = ()) -> None:
        super().__init__(
            command_prefix="¡",
            self_bot=True,
            help_command=None,
            chunk_guilds_at_startup=False,  # member lists aren't used
        )
        # Discord's first message lists every server you're in. Over the default
        # 4 MB, the connection drops and retries forever without an error.
        self.http.ws_connect = partial(
            self.http.ws_connect, max_message_size=MAX_GATEWAY_MESSAGE
        )
        self.account = account  # name in tokens.toml
        self.cog_types = (Core, *extras)
        # Operational state — populated in on_ready (needs self.user to exist)
        self.config: Any = None
        self.server: Optional[dict] = None

    async def setup_hook(self) -> None:
        for cog in self.cog_types:
            await self.add_cog(cog(self))

    # ------------------------------------------------------------------
    # LIFECYCLE / EVENTS
    # ------------------------------------------------------------------
    def init_state(self) -> None:
        self.config = open_toml("servers")
        self.server = None

    async def on_ready(self) -> None:
        self.init_state()
        print("Online")


class Core(commands.Cog):
    def __init__(self, bot: MessageCollector) -> None:
        self.bot = bot

    # ------------------------------------------------------------------
    # CONFIG
    # ------------------------------------------------------------------
    @commands.command()
    async def reset_cfg(self, ctx: commands.Context) -> None:
        self.bot.config = open_toml("servers")

    # ------------------------------------------------------------------
    # CHANNEL / SERVER CONNECTION
    # ------------------------------------------------------------------
    @commands.command()
    async def which_connection(self, ctx: commands.Context) -> None:
        if self.bot.server is not None:
            await ctx.send(f"Now connected to: {location(self.bot.server)}")
        else:
            await ctx.send("Not connected currently")

    @commands.command(name="list")
    async def list_(self, ctx: commands.Context, *options: str) -> None:
        """¡list [servers | channels] [here]"""
        unknown = set(options) - {"servers", "channels", "here"}
        if unknown:
            await ctx.send(f"Unknown option: {', '.join(sorted(unknown))}")
            return
        guild = self.bot.server.get("server") if self.bot.server else None
        if "channels" in options:
            guild = guild or ctx.guild
            if guild is None:
                await ctx.send("Set a server first")
                return
        elif "servers" in options:
            guild = None
        if guild is None:
            lines = serf.server_lines(self.bot.guilds, self.bot.config)
        else:
            lines = serf.channel_lines(guild)
        if "here" not in options:
            print("\n".join(lines))  # only you can see the terminal
            return
        for page in pages(lines):
            await ctx.send(page, allowed_mentions=discord.AllowedMentions.none())

    def _find_server(self, where: str) -> Optional[discord.Guild]:
        """A server by its name in servers.toml, its name in Discord, or its id."""
        entry = self.bot.config.get("servers", {}).get(where)
        if entry:
            return self.bot.get_guild(int(entry["id"]))
        for guild in self.bot.guilds:
            if where.lower() == guild.name.lower() or where == str(guild.id):
                return guild
        return None

    async def _find_channels(self, ctx: commands.Context, where: str) -> list[Any]:
        """Channels and threads matching a name, #mention or id.

        Names are looked up in the connected server, or else the one you're in.
        """
        guild = self.bot.server.get("server") if self.bot.server else ctx.guild
        if guild is not None:
            name = where.removeprefix("#").lower()
            for group in (guild.channels, guild.threads):
                found = [
                    channel
                    for channel in group
                    if channel.name.lower() == name
                    and isinstance(channel, discord.abc.Messageable)
                ]
                if found:
                    return found
        channel_id = where.strip("<#>")
        if not channel_id.isdigit():
            return []
        channel = self.bot.get_channel(int(channel_id))
        if channel is None:  # e.g. an archived thread
            try:
                channel = await self.bot.fetch_channel(int(channel_id))
            except (discord.Forbidden, discord.NotFound, discord.InvalidData):
                return []
        return [channel] if isinstance(channel, discord.abc.Messageable) else []

    @commands.command()
    async def set_server(self, ctx: commands.Context, *, where: str = "") -> None:
        guild = self._find_server(where) if where else ctx.guild
        if guild is None:
            await ctx.send(f"Server not found: {where}" if where else "Not in a server")
            return
        self.bot.server = {"channel": None, "server": guild}
        await ctx.send(f"Now connected to: {location(self.bot.server)}")

    @commands.command()
    async def set_channel(self, ctx: commands.Context, *, where: str = "") -> None:
        found = await self._find_channels(ctx, where) if where else [ctx.channel]
        if len(found) != 1:
            # Connecting anyway would make ¡delet act on the wrong channel.
            problem = "Several channels match" if found else "Channel not found:"
            await ctx.send(f"{problem} {where}")
            return
        [channel] = found
        self.bot.server = {"channel": channel, "server": getattr(channel, "guild", None)}
        await ctx.send(f"Now connected to: {location(self.bot.server)}")

    @commands.command()
    async def reset_connection(self, ctx: commands.Context) -> None:
        if self.bot.server is not None:
            await ctx.send(f"Disconnecting from: {location(self.bot.server)}")
        self.bot.server = None

    @commands.command()
    async def sendto(self, ctx: commands.Context, *args) -> None:
        if self.bot.server is None:
            await ctx.send("Not connected currently")
            return
        channel = await self._target_channel(ctx)
        if channel is not None:
            await channel.send(" ".join(args))

    # ------------------------------------------------------------------
    # COLLECTION
    # ------------------------------------------------------------------
    async def _target_channel(self, ctx: commands.Context) -> Any:
        """The connected channel, or the current one if not connected.

        None, after saying so, if only a server is set: falling back to the
        current channel could delete from somewhere unexpected.
        """
        if self.bot.server is None:
            return ctx.channel
        channel = self.bot.server.get("channel")
        if channel is None:
            await ctx.send(f"Connected to {location(self.bot.server)}")
        return channel

    async def _read(
        self, ctx: commands.Context, flags: str, words: tuple[str, ...], newest: bool
    ) -> Optional[tuple[Any, Optional[dt], list[int], bool]]:
        """(channel, start, numbers, newest) from a command's arguments.

        None, after saying what's wrong, if they can't be used.
        """
        channel = await self._target_channel(ctx)
        if channel is None:
            return None
        if not flags:
            await ctx.send(f"Usage: ¡{ctx.invoked_with} {USAGE}")
            return None
        for word in words:
            if word in ("newest", "oldest"):
                newest = word == "newest"
        words = tuple(word for word in words if word not in ("newest", "oldest"))
        try:
            start, numbers = resolve_input(words, self.bot.config)
            serf.Intern(self.bot.user).setup(
                flags,
                channel,
                start,
                numbers[0] if numbers else None,
                resolve_users(self.bot.config),
            )
        except ValueError as e:
            await ctx.send(str(e))
            return None
        return channel, start, numbers, newest

    @commands.command(aliases=["nott"])
    async def note(self, ctx: commands.Context, flags: str = "", *words: str) -> None:
        read = await self._read(ctx, flags, words, newest=False)
        if read is None:
            return
        channel, start, numbers, newest = read
        count = (numbers[0] if numbers else 0) or None
        form_key = numbers[1] if len(numbers) > 1 else 1
        users = resolve_users(self.bot.config)
        listed = sorted(users) if flags[0] == "g" else None
        place = f"channel {channel.id}"
        run = [self.bot.user.id, flags, str(start), count, place, listed]
        if newest:
            run.append("newest")
        places = await serf.with_threads(self.bot, channel, start)
        folder = chisel.shelf(self.bot.account, channel)
        with chisel.Ledger(form_key, run, folder) as ledger:
            await serf.sweep(
                self.bot.user,
                places,
                flags,
                start,
                count,
                users,
                ledger.add,
                ledger,
                required=channel,
                newest=newest,
                before=ctx.message.id,
            )

    @commands.command(aliases=["delet"])
    async def delete(self, ctx: commands.Context, flags: str = "", *words: str) -> None:
        read = await self._read(ctx, flags, words, newest=True)
        if read is None:
            return
        channel, start, numbers, newest = read
        if len(numbers) > 1:
            await ctx.send("Too many numbers: expected one count")
            return
        if flags[1] == "n" and start is None:
            # Nothing here asks first, unlike ./cli.
            await ctx.send("Flag n needs a date")
            return
        # Its own Intern: a second command would otherwise redirect this one.
        intern = serf.Intern(self.bot.user)
        intern.setup(
            flags,
            channel,
            start,
            numbers[0] if numbers else None,
            resolve_users(self.bot.config),
            newest=newest,
            # So that the newest message isn't the command itself.
            before=ctx.message.id,
        )
        await intern.reap()
        await intern.shred()


def main() -> None:
    parser = argparse.ArgumentParser(prog="run")
    parser.add_argument("user", help="account name from src/tokens.toml")
    parser.add_argument(
        "-x",
        "--experimental",
        action="store_true",
        help="also load src/experimental",
    )
    args = parser.parse_args()

    try:
        token = resolve_user_token(args.user)
        extras = []
        if args.experimental:
            # Imported here so the core bot runs without the AI dependencies.
            try:
                from src.experimental.cog import Experimental
            except ModuleNotFoundError as e:
                sys.exit(f"Missing {e.name}: run ./install --experimental")

            extras.append(Experimental)
        client = MessageCollector(args.user, extras)
        client.run(token, log_level=logging.WARNING)
    except Exception as e:
        print(f"Error starting bot: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
