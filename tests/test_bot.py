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
from tests.test_cli import (
    CONFIG, DM, GENERAL, GUILD, ME, PAL, START, THREAD, FakeDiscord, message, page, user,
)

CORE = {"list", "reset_cfg", "which_connection", "set_server", "set_channel", "reset_connection", "sendto",
        "note", "delete"}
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
            return page(self.history, limit, before, after)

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
            state=self.state, channel=self.dm,
            data=message(START + timedelta(days=30), author, DM, content=content),
        )

    async def settle(self):
        for _ in range(20):
            await asyncio.sleep(0.005)

    async def say(self, line):
        with contextlib.redirect_stdout(io.StringIO()):
            self.bot.dispatch("message", self.message(line))
            await self.settle()

    async def test_delete_uses_its_arguments(self):
        await self.say("¡delete me num 5 01212024")
        self.assertEqual(len(self.deleted), 5)

    async def test_delet_without_a_date_deletes_nothing(self):
        for line, answer in (
            ("¡delete", "Usage: ¡delete <me|users|everyone>"), ("¡delet", "Usage: ¡delet <me|users|everyone>"),
            ("¡delete me now", "now needs a date"), ("¡delete me date", "date needs a date"),
            ("¡delete me num", "num needs a count"), ("¡delete mk 5", "Expected me, users or everyone"),
            ("¡delete me", "Expected num, now or date"), ("¡delete me 5", "Expected num, now or date"),
            ("¡delete me num 1212024", "num needs a count"), ("¡delete me num 5 6", "Bad date '6'"),
            ("¡delete me now 01212024 01222024", "use date for a range"),
            ("¡delete me date 01222024 01212024", "ends before it starts"),
            ("¡note", "Usage: ¡note <me|users|everyone>"),
            ("¡note everyone list", "Expected num, now or date"),
        ):
            with self.subTest(line):
                self.assertIn(answer, await self.reply(line))
        self.assertEqual(self.deleted, [])

    async def test_delete_newest_spares_the_command_itself(self):
        mine = [int(m["id"]) for m in self.history if m["author"]["id"] == ME]
        command = self.message("¡delete me num 2")
        self.history.append(message(START + timedelta(days=30), ME, DM))
        self.assertEqual(int(self.history[-1]["id"]), command.id)
        await self.say("¡delete me num 2")
        self.assertEqual(self.deleted, mine[:-3:-1])
        self.deleted.clear()
        await self.say("¡delete me num 2 oldest")
        self.assertEqual(self.deleted, mine[:2])

    async def test_note_newest_with_a_format(self):
        await self.say("¡note everyone num 3 full-list newest")
        [path] = self.logs.rglob("*.json")
        self.assertIn("-full-list-", path.name)
        self.assertEqual([m["message_id"] for m in json.loads(path.read_text())],
                         [int(m["id"]) for m in self.history[-3:]])

    async def test_note_writes_each_format(self):
        await self.say("¡note everyone date 01212024 list map")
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
            await self.say("¡note everyone num 250 01212024")
            self.assertEqual(len(self.errors), 1)
            await self.say("¡note everyone num 250 01212024")
        [path] = self.logs.rglob("*.json")
        self.assertEqual(path.parent, self.logs / "me" / "DMs" / "u2")
        ids = [m["message_id"] for m in json.loads(path.read_text())]
        self.assertEqual(ids, [int(m["id"]) for m in self.history[:250]])

    async def test_note_includes_the_threads_of_a_channel(self):
        guild = discord.Guild(state=self.state, data={"id": GUILD, "name": "Home"})
        home = discord.TextChannel(state=self.state, guild=guild, data={
            "id": GENERAL, "type": 0, "name": "general", "position": 0})
        self.bot.server = {"channel": home, "server": guild}
        fake = FakeDiscord()
        fake.add_thread(THREAD, GENERAL, [])
        found = {"threads": [fake._thread(THREAD)], "has_more": False}
        self.history = [message(START, PAL, GENERAL)]
        with mock.patch.object(self.state.http, "request", mock.AsyncMock(return_value=found)):
            await self.say("¡note everyone now 01212024 full-list")
        self.assertEqual(self.errors, [])
        [path] = self.logs.rglob("*.json")
        self.assertEqual(path.parent, self.logs / "me" / "Home" / "general")
        self.assertEqual([m["channel"] for m in json.loads(path.read_text())],
                         ["general", "thread800"])

    async def test_experimental_is_opt_in(self):
        self.assertEqual({c.name for c in self.bot.commands}, CORE)
        from src.experimental.cog import Experimental

        await self.bot.add_cog(Experimental(self.bot))
        self.assertEqual({c.name for c in self.bot.commands}, CORE | EXPERIMENTAL)

    def home(self, *names):
        """A server with these text channels, then a forum thread, all cached."""
        guild = discord.Guild(state=self.state, data={"id": GUILD, "name": "My Home"})
        self.state._add_guild(guild)
        for n, name in enumerate(names):
            guild._add_channel(discord.TextChannel(state=self.state, guild=guild, data={
                "id": str(int(GENERAL) + n), "type": 0, "name": name, "position": n}))
        fake = FakeDiscord()
        fake.add_thread(THREAD, GENERAL, [])
        guild._add_thread(discord.Thread(guild=guild, state=self.state, data=fake._thread(THREAD)))
        return guild

    async def reply(self, line):
        with mock.patch.object(discord.abc.Messageable, "send", mock.AsyncMock()) as send:
            await self.say(line)
        self.assertEqual(self.errors, [])
        return send.await_args.args[0]

    async def test_set_server_then_channel(self):
        guild = self.home("general", "news", "12")
        for where in ("home", "my home", "My Home", GUILD):  # home is in config.toml
            with self.subTest(where):
                self.bot.server = None
                self.assertEqual(await self.reply(f"¡set_server {where}"),
                                 "Now connected to: My Home, no channel set")
                self.assertIs(self.bot.server["server"], guild)
        for where, channel_id, shown in (
            ("news", "601", "news::My Home"), ("#News", "601", "news::My Home"),
            ("<#600>", "600", "general::My Home"), ("600", "600", "general::My Home"),
            ("12", "602", "12::My Home"), ("thread800", THREAD, "thread800::My Home"),
            ("", DM, str(self.dm)),
        ):
            with self.subTest(where):
                await self.reply("¡set_server home")
                self.assertEqual(await self.reply(f"¡set_channel {where}".strip()),
                                 f"Now connected to: {shown}")
                self.assertEqual(self.bot.server["channel"].id, int(channel_id))

    async def test_a_bad_server_or_channel_keeps_the_old_one(self):
        self.home("general", "twin", "twin")
        await self.reply("¡set_server home")
        await self.reply("¡set_channel general")
        old = self.bot.server
        refused = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
        with mock.patch.object(self.state.http, "get_channel", mock.AsyncMock(side_effect=refused)):
            for line, answer in (
                ("¡set_channel nowhere", "Channel not found: nowhere"),
                ("¡set_channel 999", "Channel not found: 999"),
                ("¡set_channel twin", "Several channels match twin"),
                ("¡set_server nowhere", "Server not found: nowhere"),
                ("¡set_server", "Not in a server"),
            ):
                with self.subTest(line):
                    self.assertEqual(await self.reply(line), answer)
                    self.assertIs(self.bot.server, old)

    async def listed(self, line):
        """What a command prints in the terminal, checking that it sends nothing."""
        out = io.StringIO()
        with mock.patch.object(discord.abc.Messageable, "send", mock.AsyncMock()) as send, \
             contextlib.redirect_stdout(out):
            self.bot.dispatch("message", self.message(line))
            await self.settle()
        send.assert_not_awaited()
        return out.getvalue().rstrip("\n")

    async def test_list(self):
        self.home("general", "news")
        servers = f"{GUILD}\tMy Home\t(home)"
        channels = "600\tgeneral\n    800\tthread800\n601\tnews"
        self.assertEqual(await self.listed("¡list"), servers)
        self.assertEqual(await self.reply("¡list here"), servers)
        self.assertEqual(await self.reply("¡list channels"), "Set a server first")
        self.assertEqual(await self.reply("¡list all"), "Unknown option: all")
        await self.reply("¡set_server home")
        self.assertEqual(await self.listed("¡list"), channels)
        self.assertEqual(await self.reply("¡list channels here"), channels)
        self.assertEqual(await self.listed("¡list servers"), servers)

    def test_long_lists_are_split_between_lines(self):
        lines = [f"{n}\t{'x' * 90}" for n in range(100)]
        joined = bot.pages(lines)
        self.assertLessEqual(max(map(len, joined)), 2000)
        self.assertEqual("\n".join(joined).split("\n"), lines)
        self.assertEqual(bot.pages([]), [])

    async def test_a_server_without_a_channel_does_nothing(self):
        self.home("general")
        await self.reply("¡set_server home")
        for line in ("¡delete me now 01212024", "¡delet me now 01212024", "¡note everyone now 01212024", "¡sendto hi"):
            with self.subTest(line):
                self.assertEqual(await self.reply(line), "Connected to My Home, no channel set")
        self.assertEqual((self.deleted, list(self.logs.rglob("*.json"))), ([], []))
        await self.reply("¡reset_connection")
        await self.say("¡delete me num 5 01212024")  # not connected: where it's typed
        self.assertEqual(len(self.deleted), 5)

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
