import argparse
import asyncio
import logging
import sys
from functools import partial
from typing import Any, Optional

import discord
from discord.ext import commands

from src.core import chisel, serf
from src.core.stone import FORMATS
from src.util import (
    Query,
    open_toml,
    resolve_query,
    resolve_user_token,
    resolve_zone,
)

MAX_GATEWAY_MESSAGE = 256 * 1024 * 1024  # bytes
MAX_CHAT_MESSAGE = 2000  # characters
CONFIRM_TIMEOUT = 60  # seconds
USAGE = (
    "<me|users|everyone> <num COUNT [FROM [TO]] | now [FROM] | date FROM [TO]>"
    " [newest|oldest]"
)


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
    def __init__(self, account: str) -> None:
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
        # Operational state — populated in on_ready (needs self.user to exist)
        self.config: Any = None
        self.server: Optional[dict] = None

    async def setup_hook(self) -> None:
        await self.add_cog(Core(self))

    # ------------------------------------------------------------------
    # LIFECYCLE / EVENTS
    # ------------------------------------------------------------------
    def init_state(self) -> None:
        self.config = open_toml("config")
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
        self.bot.config = open_toml("config")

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
        """A server by its name in config.toml, its name in Discord, or its id."""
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
        self, ctx: commands.Context, words: tuple[str, ...], newest: bool
    ) -> Optional[tuple[Any, Query]]:
        """The channel and messages a command is for.

        None, after saying what's wrong, if its arguments can't be used.
        """
        channel = await self._target_channel(ctx)
        if channel is None:
            return None
        if not words:
            extra = f" [{'|'.join(FORMATS)} ...]" if ctx.command is self.note else " [-y]"
            await ctx.send(f"Usage: ¡{ctx.invoked_with} {USAGE}{extra}")
            return None
        for word in words:
            if word in ("newest", "oldest"):
                newest = word == "newest"
        words = tuple(word for word in words if word not in ("newest", "oldest"))
        try:
            return channel, resolve_query(words, self.bot.config, newest)
        except ValueError as e:
            await ctx.send(str(e))
            return None

    @commands.command(aliases=["nott"])
    async def note(self, ctx: commands.Context, *words: str) -> None:
        formats = [word for word in words if word in FORMATS] or ["list"]
        words = tuple(word for word in words if word not in FORMATS)
        read = await self._read(ctx, words, newest=False)
        if read is None:
            return
        channel, query = read
        run = [self.bot.user.id, f"channel {channel.id}", *map(str, query)]
        places = await serf.with_threads(self.bot, channel, query.start)
        folder = chisel.shelf(self.bot.account, channel)
        with chisel.Ledger(formats, run, folder) as ledger:
            await serf.sweep(
                self.bot.user,
                places,
                query,
                ledger.add,
                ledger,
                required=channel,
                before=ctx.message.id,
            )

    @commands.command(aliases=["delet"])
    async def delete(self, ctx: commands.Context, *words: str) -> None:
        ask = "-y" not in words
        words = tuple(word for word in words if word != "-y")
        read = await self._read(ctx, words, newest=True)
        if read is None:
            return
        channel, query = read
        if not ask and query.count is None and query.start is None:
            await ctx.send("now needs a date with -y")
            return
        # Its own Intern: a second command would otherwise redirect this one.
        intern = serf.Intern(self.bot.user)
        # before, so that the newest message isn't the command itself.
        intern.setup(query, channel, before=ctx.message.id)
        await intern.reap()
        if not intern.whisp_cache:
            await ctx.send("No messages found")
            return
        if not ask:
            await self._tidy(ctx.message)
        elif not await self._confirm(ctx, intern.whisp_cache):
            return
        await intern.shred()

    async def _tidy(self, *messages: discord.Message) -> None:
        """Remove a finished command's messages, or they'd be your newest ones."""
        for message in messages:
            try:
                await message.delete()
            except discord.HTTPException as e:
                print(f"Couldn't remove '{message.content}': {e}")

    async def _confirm(self, ctx: commands.Context, whisps: list[Any]) -> bool:
        """Ask in the channel. Anything but a yes from you, there and next, is a no."""
        zone = resolve_zone(self.bot.config)
        question = await ctx.send(f"{serf.deletion_question(whisps, zone)} (yes/no)")

        def answers(message: discord.Message) -> bool:
            return (
                message.author.id == self.bot.user.id
                and message.channel.id == ctx.channel.id
                and message.id != question.id
            )

        try:
            answer = await self.bot.wait_for(
                "message", check=answers, timeout=CONFIRM_TIMEOUT
            )
        except asyncio.TimeoutError:
            answer = None
        word = answer.content.strip().lower() if answer else ""
        # Anything else you wrote instead of answering stays.
        answered = word in ("y", "yes", "n", "no")
        await self._tidy(ctx.message, question, *[answer] * answered)
        return word in ("y", "yes")


def main() -> None:
    parser = argparse.ArgumentParser(prog="run")
    parser.add_argument("user", help="account name from src/tokens.toml")
    args = parser.parse_args()

    try:
        token = resolve_user_token(args.user)
        open_toml("config")  # if it's missing, say so before connecting
        client = MessageCollector(args.user)
        client.run(token, log_level=logging.WARNING)
    except Exception as e:
        print(f"Error starting bot: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
