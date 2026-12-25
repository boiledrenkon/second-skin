import argparse
import logging
import sys
from functools import partial
from typing import Any, Optional, Sequence

import discord
from discord.ext import commands

from src.core import chisel, serf
from src.util import open_toml, resolve_input, resolve_user_token, resolve_users

MAX_GATEWAY_MESSAGE = 256 * 1024 * 1024  # bytes
MAX_CHAT_MESSAGE = 2000  # characters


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
        self.intern: Optional[serf.Intern] = None
        self.config: Any = None
        self.server: Optional[dict] = None

    async def setup_hook(self) -> None:
        for cog in self.cog_types:
            await self.add_cog(cog(self))

    # ------------------------------------------------------------------
    # LIFECYCLE / EVENTS
    # ------------------------------------------------------------------
    def init_state(self) -> None:
        self.intern = serf.Intern(self.user)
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

    @commands.command()
    async def note(
        self,
        ctx: commands.Context,
        collect_flags: str = "an",
        start_date: str = "09102023",
        target: Optional[str] = None,
        form_key: int = 1,
    ) -> None:
        await self.nott(ctx, collect_flags, start_date, target, form_key)

    @commands.command()
    async def nott(
        self,
        ctx: commands.Context,
        collect_flags: str,
        start_date: str,
        target: Optional[str] = None,
        form_key: int = 1,
    ) -> None:
        start, count = resolve_input(start_date, target, self.bot.config)
        channel = await self._target_channel(ctx)
        if channel is None:
            return
        users = resolve_users(self.bot.config)
        listed = sorted(users) if collect_flags[:1] == "g" else None
        place = f"channel {channel.id}"
        run = [self.bot.user.id, collect_flags, str(start), count, place, listed]
        # Bad flags fail here, before any request. Not self.bot.intern: a second
        # command would redirect this collection.
        serf.Intern(self.bot.user).setup(collect_flags, channel, start, count, users)
        places = await serf.with_threads(self.bot, channel, start)
        folder = chisel.shelf(self.bot.account, channel)
        with chisel.Ledger(form_key, run, folder) as ledger:
            await serf.sweep(
                self.bot.user,
                places,
                collect_flags,
                start,
                count,
                users,
                ledger.add,
                ledger,
                required=channel,
            )

    @commands.command()
    async def delete(
        self,
        ctx: commands.Context,
        collect_flags: str = "mn",
        start_date: str = "01282024",
        target: Optional[str] = None,
    ) -> None:
        await self.delet(ctx, collect_flags, start_date, target)

    @commands.command()
    async def delet(
        self,
        ctx: commands.Context,
        collect_flags: str,
        start_date: str,
        target: Optional[str] = None,
    ) -> None:
        channel = await self._target_channel(ctx)
        if channel is None:
            return
        self._setup_intern(channel, collect_flags, start_date, target)
        try:
            await self.bot.intern.reap()
            await self.bot.intern.shred()
        finally:
            self.bot.intern.reset()

    def _setup_intern(
        self,
        channel: Any,
        collect_flags: str,
        start_date: str,
        target: Optional[str],
    ) -> None:
        start, count = resolve_input(start_date, target, self.bot.config)
        self.bot.intern.setup(
            collect_flags,
            channel,
            start,
            count,
            resolve_users(self.bot.config),
        )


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
