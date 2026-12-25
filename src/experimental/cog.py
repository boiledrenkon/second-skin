# ------------------------------------------------------------------------------
# EXPERIMENTAL                                                                 |
# ------------------------------------------------------------------------------
# Half-baked bot features, loaded only by ./run <user> --experimental.
# This package may import from src.core; src.core must not depend on it.
import asyncio
from typing import Optional

import discord
from discord.ext import commands

from src.experimental import studio
from src.experimental.stalker import Stalker


def name(user) -> str:
    return f"{user.display_name}"


class Experimental(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.stalker: Optional[Stalker] = None
        self.repeating: Optional[object] = None  # marks the live ¡repeat

    # ------------------------------------------------------------------
    # EVENTS
    # ------------------------------------------------------------------
    @commands.Cog.listener()
    async def on_ready(self) -> None:
        self.stalker = None

    @commands.Cog.listener()
    async def on_message(self, message) -> None:
        if self.stalker is not None:
            batch = self.stalker.on_message(message)
            if batch:
                # studio.summaries is blocking (sync LLM calls + sleeps), so
                # run it off the event loop to keep the bot's heartbeat alive.
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, studio.summaries, batch)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, raw_reaction) -> None:
        if self.stalker is not None and (self.bot.server or {}).get("channel"):
            message = await self.stalker.on_raw_react(raw_reaction, self.bot)
            if message is not None:
                await self.bot.server.get("channel").send(message)

    @commands.Cog.listener()
    async def on_reaction_add(self, reaction, user) -> None:
        # React 👴 to a message and we reply to it with a GPT-4o-composed,
        # Uncle-Joe-voiced mp3. studio.go is blocking, so offload it.
        if user == self.bot.user and str(reaction.emoji) == "👴":
            loop = asyncio.get_running_loop()
            path = await loop.run_in_executor(
                None,
                studio.go,
                reaction.message.author.display_name,
                reaction.message.content,
            )
            await reaction.message.channel.send(
                file=discord.File(path),
                reference=reaction.message,
            )

    # ------------------------------------------------------------------
    # USER STALKING
    # ------------------------------------------------------------------
    @commands.command()
    async def which_user(self, ctx: commands.Context) -> None:
        if self.stalker is not None:
            await ctx.send(f"Now stalking {name(self.stalker.user)}")
        else:
            await ctx.send("No target currently")

    @commands.command()
    async def set_user(self, ctx: commands.Context, message: str) -> None:
        try:
            user_id = int(message)
        except ValueError:
            await ctx.send(f"Poorly formatted user_id: {message}")
            return

        user = await self.bot.fetch_user(user_id)
        u_n = name(user)
        if self.stalker is not None:
            await ctx.send(f"Switching target from {name(self.stalker.user)} to {u_n}")
        else:
            await ctx.send(f"Target set to {u_n}")
        self.stalker = Stalker(user)

    @commands.command()
    async def reset_user(self, ctx: commands.Context) -> None:
        if self.stalker is not None:
            await ctx.send(f"Saying goodbye to: {name(self.stalker.user)}")
        self.stalker = None

    # ------------------------------------------------------------------
    # MISC
    # ------------------------------------------------------------------
    @commands.command()
    async def repeat(self, ctx: commands.Context, message: str) -> None:
        self.repeating = mine = object()  # also ends any earlier repeat
        while self.repeating is mine:
            await ctx.send(message)
            await asyncio.sleep(0.5)

    @commands.command()
    async def reset_repeat(self, ctx: commands.Context) -> None:
        self.repeating = None

    @commands.command()
    async def where(self, ctx: commands.Context) -> None:
        print(dir(ctx))

    @commands.command()
    async def diagnostic(self, ctx: commands.Context, message: str) -> None:
        print(dir(ctx))
        print(message)
