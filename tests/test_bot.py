"""Bot tests: the real command parser and event dispatch, fake message history."""
import asyncio
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import discord

from src.core import bot, chisel, serf
from src.util import BASE_DIR
from tests.test_cli import CONFIG, DM, GENERAL, GUILD, ME, PAL, START, message, user

CORE = {"reset_cfg", "which_channel", "set_channel", "reset_channel", "sendto",
        "note", "nott", "delete", "delet"}
EXPERIMENTAL = {"which_user", "set_user", "reset_user", "repeat", "reset_repeat", "where", "diagnostic"}


class BotTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = bot.MessageCollector("me")
        await self.bot._async_setup_hook()  # what login() does first
        await self.bot.setup_hook()
        self.state = self.bot._connection
        self.state.user = discord.ClientUser(state=self.state, data=user(ME))
        self.dm = discord.DMChannel(
            me=self.bot.user, state=self.state,
            data={"id": DM, "type": 1, "recipients": [user(PAL)]},
        )
        # 100 hourly messages alternating pal / me.
        self.history = [
            message(START + timedelta(hours=n), (ME, PAL)[n % 2], DM, n) for n in range(100)
        ]
        self.deleted, self.errors = [], []

        async def logs_from(channel, limit, before=None, after=None, around=None):
            found = [m for m in self.history if int(m["id"]) > (after or 0)]
            return found[:limit][::-1]

        async def delete_message(channel, message_id, **_):
            self.deleted.append(message_id)

        async def on_command_error(ctx, error):
            self.errors.append(error)

        self.bot.on_command_error = on_command_error
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.logs = Path(scratch.name) / "scrolls" / "logs"
        for patch in (
            mock.patch.object(self.state.http, "logs_from", logs_from),
            mock.patch.object(self.state.http, "delete_message", delete_message),
            mock.patch.object(chisel, "BASE_DIR", scratch.name),
            mock.patch.object(serf, "HISTORY_PAUSE", 0),
            mock.patch.object(serf, "DELETE_PAUSE", 0),
            mock.patch.object(bot, "open_toml", lambda _: CONFIG),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.bot.init_state()

    def message(self, content, author=ME):
        return discord.Message(
            state=self.state, channel=self.dm, data=message(START, author, DM, content=content)
        )

    async def settle(self):
        for _ in range(20):
            await asyncio.sleep(0.005)

    async def say(self, line):
        with contextlib.redirect_stdout(io.StringIO()):
            self.bot.dispatch("message", self.message(line))
            await self.settle()

    async def test_delete_uses_its_arguments(self):
        await self.say("¡delete mk 01212024 5")
        self.assertEqual(len(self.deleted), 5)

    async def test_delet_without_a_date_deletes_nothing(self):
        await self.say("¡delet mn")
        self.assertEqual(self.deleted, [])
        self.assertEqual(len(self.errors), 1)

    async def test_note_writes_each_editor_key(self):
        await self.say("¡note ad 01212024 0 5")
        self.assertEqual(len(list(self.logs.rglob("*.json"))), 2)

    async def test_note_resumes(self):
        self.history = [message(START + timedelta(hours=n), PAL, DM, n) for n in range(300)]
        fetch, calls = self.state.http.logs_from, []

        async def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 3:
                raise OSError("connection lost")
            return await fetch(*args, **kwargs)

        with mock.patch.object(self.state.http, "logs_from", flaky):
            await self.say("¡note ak 01212024 250")
            self.assertEqual(len(self.errors), 1)
            await self.say("¡note ak 01212024 250")
        [path] = self.logs.rglob("*.json")
        self.assertEqual(path.parent, self.logs / "me" / "DMs" / "u2")
        ids = [m["message_id"] for m in json.loads(path.read_text())]
        self.assertEqual(ids, [int(m["id"]) for m in self.history[:250]])

    async def test_experimental_is_opt_in(self):
        self.assertEqual({c.name for c in self.bot.commands}, CORE)
        from src.experimental.cog import Experimental

        await self.bot.add_cog(Experimental(self.bot))
        self.assertEqual({c.name for c in self.bot.commands}, CORE | EXPERIMENTAL)

    async def test_set_channel_without_access_keeps_the_old_one(self):
        self.bot.server = old = {"channel": self.dm, "server": None}
        with mock.patch.object(discord.abc.Messageable, "send", mock.AsyncMock()) as send:
            await self.say("¡set_channel home")
        self.assertIs(self.bot.server, old)
        self.assertIn("No access", send.await_args.args[0])

    async def test_repeat_stops(self):
        from src.experimental import cog

        await self.bot.add_cog(cog.Experimental(self.bot))
        real_sleep = asyncio.sleep
        with mock.patch.object(discord.abc.Messageable, "send", mock.AsyncMock()) as send, \
             mock.patch.object(cog, "asyncio", SimpleNamespace(sleep=lambda _: real_sleep(0.001))):
            await self.say("¡repeat hi")
            self.assertGreater(send.await_count, 1)
            await self.say("¡reset_repeat")
            stopped_at = send.await_count
            await self.settle()
            self.assertEqual(send.await_count, stopped_at)

    async def test_only_my_own_reaction_triggers_a_voice_reply(self):
        from src.experimental import cog

        await self.bot.add_cog(cog.Experimental(self.bot))
        pal = self.state.store_user(user(PAL))
        with mock.patch.object(cog.studio, "go", return_value=__file__) as go, \
             mock.patch.object(discord.abc.Messageable, "send", mock.AsyncMock()):
            reaction = SimpleNamespace(me=True, emoji="👴", message=self.message("hi", PAL))
            self.bot.dispatch("reaction_add", reaction, pal)
            await self.settle()
            go.assert_not_called()
            self.bot.dispatch("reaction_add", reaction, self.bot.user)
            await self.settle()
            go.assert_called_once()

    async def test_experimental_commands_and_events(self):
        from src.experimental import cog, stalker

        extra = cog.Experimental(self.bot)
        await self.bot.add_cog(extra)
        pal = self.state.store_user(user(PAL))
        guild = discord.Guild(state=self.state, data={"id": GUILD, "name": "Home"})
        home = discord.TextChannel(state=self.state, guild=guild, data={
            "id": GENERAL, "type": 0, "name": "general", "position": 0})
        channel = SimpleNamespace(send=mock.AsyncMock(), guild="Home")
        self.bot.server = {"channel": channel}
        with mock.patch.object(self.bot, "fetch_user", mock.AsyncMock(return_value=pal)), \
             mock.patch.object(self.bot, "fetch_channel", mock.AsyncMock(return_value=channel)), \
             mock.patch.object(discord.abc.Messageable, "send", mock.AsyncMock()) as send, \
             mock.patch.object(cog.studio, "summaries") as summaries, \
             mock.patch.object(cog.studio, "go", return_value=__file__) as go, \
             mock.patch.object(stalker, "SUMMARY_COUNT", 2):
            await self.say("¡set_user 2")
            self.assertEqual(extra.stalker.user, pal)
            for _ in range(2):
                self.bot.dispatch("message", discord.Message(
                    state=self.state, channel=home,
                    data=message(START, PAL, GENERAL, content="one two three four five six")))
            self.bot.dispatch("raw_reaction_add", SimpleNamespace(
                event_type="REACTION_ADD", channel_id=1, user_id=2, emoji="x"))
            self.bot.dispatch("reaction_add", SimpleNamespace(
                me=True, emoji="👴", message=self.message("hi", PAL)), self.bot.user)
            await self.settle()
            self.assertEqual(len(summaries.call_args.args[0]), 2)
            channel.send.assert_awaited_once()
            go.assert_called_once_with("u2", "hi")
            self.assertIn("file", send.await_args.kwargs)
            await self.say("¡reset_user")
            self.assertIsNone(extra.stalker)
        self.assertEqual(self.errors, [])

    def test_core_does_not_import_experimental_or_ai(self):
        code = (
            "import sys, src.core.bot, src.core.cli;"
            "print([m for m in sys.modules if m.startswith('src.experimental')"
            " or m in ('litellm', 'nltk', 'elevenlabs')])"
        )
        out = subprocess.run([sys.executable, "-W", "ignore", "-c", code],
                             cwd=BASE_DIR, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")
