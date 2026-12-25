import argparse
import logging
import sys
from typing import Any, Optional, Sequence

from discord.ext import commands

from src.core import chisel, serf
from src.util import open_toml, resolve_input, resolve_user_token, resolve_users


def location(server: dict) -> str:
    cname = str(server.get("channel"))
    sname = str(server.get("server"))
    return f"{cname}::{sname}"


class MessageCollector(commands.Bot):
    def __init__(self, account: str, extras: Sequence[type[commands.Cog]] = ()) -> None:
        super().__init__(
            command_prefix="¡",
            self_bot=True,
            help_command=None,
            chunk_guilds_at_startup=False,  # member lists aren't used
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
    async def which_channel(self, ctx: commands.Context, flag: Optional[str] = None) -> None:
        if self.bot.server is not None:
            await ctx.send(f"Now connected to: {location(self.bot.server)}")
        else:
            await ctx.send("Not connected currently")
            if flag == "l":
                channels = "\n".join(f"{srv}" for srv in self.bot.config.get("servers"))
                await ctx.send(f"list: \n{channels}")

    @commands.command()
    async def set_channel(self, ctx: commands.Context, server: str) -> None:
        entry = self.bot.config.get("servers", {}).get(server)
        if entry is not None:
            channel = self.bot.get_channel(entry.get("gen"))
            if channel is None:
                # Connecting anyway would make ¡delet act on the current channel.
                await ctx.send(f"No access to {server}'s channel")
                return
            self.bot.server = {
                "channel": channel,
                "server": self.bot.get_guild(entry.get("id")),
            }
            await ctx.send(f"Now connected to: {location(self.bot.server)}")
        else:
            await ctx.send("Channel not found")

    @commands.command()
    async def reset_channel(self, ctx: commands.Context) -> None:
        if self.bot.server is not None:
            await ctx.send(f"Disconnecting from: {location(self.bot.server)}")
        self.bot.server = None

    @commands.command()
    async def sendto(self, ctx: commands.Context, *args) -> None:
        if self.bot.server is not None:
            channel = self.bot.server.get("channel")
            await channel.send(" ".join(args))
        else:
            await ctx.send("Not connected currently")

    # ------------------------------------------------------------------
    # COLLECTION
    # ------------------------------------------------------------------
    def _target_channel(self, ctx: commands.Context) -> Any:
        if self.bot.server is not None and self.bot.server.get("channel") is not None:
            return self.bot.server.get("channel")
        return ctx.channel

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
        channel = self._target_channel(ctx)
        users = resolve_users(self.bot.config)
        listed = sorted(users) if collect_flags[:1] == "g" else None
        place = f"channel {channel.id}"
        run = [self.bot.user.id, collect_flags, str(start), count, place, listed]
        # Not self.bot.intern: a second command would redirect this collection.
        intern = serf.Intern(self.bot.user)
        intern.setup(collect_flags, channel, start, count, users)
        folder = chisel.shelf(self.bot.account, channel)
        with chisel.Ledger(form_key, run, folder) as ledger:
            left = count
            if collect_flags[1] == "k":
                left = count - ledger.count
                if left < 1:
                    return
            cursor = ledger.cursors.get(channel.id)
            intern.setup(collect_flags, channel, start, left, users, cursor)
            async for last, basket in intern.pages():
                ledger.add(channel.id, last, basket)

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
        self._setup_intern(ctx, collect_flags, start_date, target)
        try:
            await self.bot.intern.reap()
            await self.bot.intern.shred()
        finally:
            self.bot.intern.reset()

    def _setup_intern(
        self,
        ctx: commands.Context,
        collect_flags: str,
        start_date: str,
        target: Optional[str],
    ) -> None:
        start, count = resolve_input(start_date, target, self.bot.config)
        self.bot.intern.setup(
            collect_flags,
            self._target_channel(ctx),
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
