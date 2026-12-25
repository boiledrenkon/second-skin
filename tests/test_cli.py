"""End-to-end CLI tests: the real discord.py client against a local fake API.

Run from the repo root: .venv/bin/python -m unittest
"""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime as dt, timedelta
from pathlib import Path
from unittest import mock

import discord
from aiohttp import web

from src.core import chisel, cli, serf

ME, PAL, STRANGER = "1", "2", "3"
GUILD = "500"
GENERAL, NEWS, SECRET, FORUM, EMPTY, DM = "600", "601", "602", "603", "604", "700"
START = dt(2024, 1, 21)
CONFIG = {
    "servers": {"home": {"id": int(GUILD), "gen": int(GENERAL)}},
    "users": {"pal": int(PAL)},
}


def user(user_id):
    return {"id": user_id, "username": f"u{user_id}", "discriminator": "0", "avatar": None}


def message(when, author, channel, n=0, **extra):
    snowflake = discord.utils.time_snowflake(when) + n
    return {
        "id": str(snowflake), "channel_id": channel, "author": user(author),
        "content": f"msg {n}", "timestamp": when.isoformat() + "+00:00",
        "edited_timestamp": None, "tts": False, "mention_everyone": False,
        "mentions": [], "mention_roles": [], "attachments": [], "embeds": [],
        "pinned": False, "type": 0, **extra,
    }


def reply(data, status=200):
    # Exact content type, as Discord sends it; discord.py won't parse otherwise.
    return web.Response(
        body=json.dumps(data).encode(), status=status,
        headers={"Content-Type": "application/json"},
    )


class FakeDiscord:
    def __init__(self):
        self.messages = {GENERAL: [], NEWS: [], EMPTY: []}
        self.undeletable = set()
        self.fail_after = None  # history requests allowed before a 400
        self.history_calls = 0
        self.sent = []

    def app(self):
        app = web.Application()
        app.router.add_get("/users/@me", self.me)
        app.router.add_get("/guilds/{g}", self.guild)
        app.router.add_get("/guilds/{g}/channels", self.channels)
        app.router.add_get("/channels/{c}", self.channel)
        app.router.add_get("/channels/{c}/messages", self.history)
        app.router.add_post("/channels/{c}/messages", self.send)
        app.router.add_delete("/channels/{c}/messages/{m}", self.delete)
        return app

    def _channel(self, channel_id):
        names = {GENERAL: "general", NEWS: "news", SECRET: "secret", FORUM: "forum", EMPTY: "empty"}
        kind = {NEWS: 5, FORUM: 15}.get(channel_id, 0)
        return {"id": channel_id, "type": kind, "guild_id": GUILD, "name": names[channel_id],
                "position": int(channel_id), "permission_overwrites": []}

    async def me(self, request):
        return reply(user(ME))

    async def guild(self, request):
        return reply({"id": GUILD, "name": "Home", "roles": [], "emojis": [],
                                  "features": [], "owner_id": ME, "region": "x"})

    async def channels(self, request):
        return reply([self._channel(c) for c in (GENERAL, NEWS, SECRET, FORUM, EMPTY)])

    async def channel(self, request):
        if request.match_info["c"] == DM:
            return reply({"id": DM, "type": 1, "recipients": [user(PAL)]})
        return reply(self._channel(request.match_info["c"]))

    async def history(self, request):
        channel = request.match_info["c"]
        if channel == SECRET:
            return reply({"code": 50001, "message": "Missing Access"}, status=403)
        self.history_calls += 1
        if self.fail_after is not None and self.history_calls > self.fail_after:
            return reply({"code": 0, "message": "boom"}, status=400)
        after, limit = int(request.query.get("after", 0)), int(request.query["limit"])
        found = sorted((m for m in self.messages[channel] if int(m["id"]) > after),
                       key=lambda m: int(m["id"]))[:limit]
        return reply(found[::-1])  # Discord answers newest first

    async def send(self, request):
        body = await request.json()
        self.sent.append((request.match_info["c"], body["content"]))
        return reply(message(START, ME, request.match_info["c"]))

    async def delete(self, request):
        channel, target = request.match_info["c"], request.match_info["m"]
        if target in self.undeletable:
            return reply({"code": 50021, "message": "System message"}, status=403)
        self.messages[channel] = [m for m in self.messages[channel] if m["id"] != target]
        return web.Response(status=204)


class CliTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.discord = FakeDiscord()
        # 500 hourly messages, authors cycling me / pal / stranger.
        self.discord.messages[GENERAL] = [
            message(START + timedelta(hours=n), (ME, PAL, STRANGER)[n % 3], GENERAL, n)
            for n in range(1, 501)
        ]
        self.discord.messages[DM] = [
            message(START + timedelta(hours=n), (ME, PAL)[n % 2], DM, n) for n in range(4)
        ]
        self.discord.messages[NEWS] = [message(START + timedelta(hours=2), ME, NEWS, 900)]
        runner = web.AppRunner(self.discord.app())
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.logs = Path(scratch.name) / "scrolls" / "logs"
        for patch in (
            mock.patch.object(discord.http.Route, "BASE", f"http://127.0.0.1:{port}"),
            mock.patch.object(chisel, "BASE_DIR", scratch.name),
            mock.patch.object(serf, "HISTORY_PAUSE", 0),
            mock.patch.object(serf, "DELETE_PAUSE", 0),
            mock.patch.object(cli, "open_toml", lambda _: CONFIG),
            mock.patch.object(cli, "resolve_user_token", lambda _: "token"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    async def cli(self, line, answer=None):
        out = io.StringIO()
        prompt = mock.Mock(side_effect=EOFError if answer is None else [answer])
        with contextlib.redirect_stdout(out), mock.patch("builtins.input", prompt):
            await cli.run(cli.build_parser().parse_args(["me", *line.split()]))
        self.prompt = prompt
        return out.getvalue()

    def saved(self):
        return [json.loads(path.read_text()) for path in sorted(self.logs.rglob("*.json"))]

    def count(self, channel=GENERAL):
        return len(self.discord.messages[channel])

    async def test_note_everyone_pages_through_the_whole_channel(self):
        await self.cli("note an 01212024 -s home")
        [log] = self.saved()
        self.assertEqual(len(log), 500)
        self.assertEqual(len({m["message_id"] for m in log}), 500)

    async def test_note_without_a_date_starts_at_the_beginning(self):
        await self.cli("note an -c 600")
        self.assertEqual(len(self.saved()[0]), 500)

    async def test_note_group_keeps_only_listed_users(self):
        await self.cli("note gn 01212024 -s home")
        self.assertEqual({m["name"] for m in self.saved()[0]}, {"u2"})

    async def test_note_group_needs_users(self):
        with mock.patch.dict(CONFIG, users={}), self.assertRaisesRegex(ValueError, "users"):
            await self.cli("note gn 01212024 -s home")

    async def test_note_day_stops_at_midnight(self):
        await self.cli("note ad 01222024 -s home")
        [log] = self.saved()
        self.assertEqual({m["created_at"][:10] for m in log}, {"2024-01-22"})
        self.assertEqual(len(log), 24)

    async def test_note_every_editor_key(self):
        await self.cli("note ak 01212024 3 -s home --key 15")
        names = sorted(path.name for path in self.logs.rglob("*.json"))
        self.assertEqual([name.split("-")[3] for name in names], ["1", "2", "4", "8"])
        for log in self.saved():
            self.assertEqual(len(log), 3)

    async def test_note_guild_covers_readable_text_channels(self):
        out = await self.cli("note mn 01212024 -g home")
        self.assertIn("Skipped secret", out)
        self.assertEqual(len(self.saved()[0]), 166 + 1)

    async def test_note_error_saves_partial_and_raises(self):
        self.discord.fail_after = 2
        with self.assertRaises(discord.HTTPException):
            await self.cli("note an 01212024 -s home")
        self.assertEqual(len(self.saved()[0]), 200)

    def partial(self):
        return list((self.logs.parent / "partial").glob("*"))

    async def interrupt(self, line, after):
        self.discord.history_calls = 0
        self.discord.fail_after = after
        with self.assertRaises(discord.HTTPException):
            await self.cli(line)
        self.discord.fail_after = None
        self.discord.history_calls = 0

    async def test_note_resumes_into_the_same_file(self):
        await self.cli("note an 01212024 -s home --key 15")
        whole = self.saved()
        for path in self.logs.rglob("*.json"):
            path.unlink()
        await self.interrupt("note an 01212024 -s home --key 15", after=2)
        out = await self.cli("note an 01212024 -c 600 --key 15")  # same channel
        self.assertIn("200 messages already saved", out)
        self.assertEqual(self.discord.history_calls, 5)  # 7 from the start
        self.assertEqual(self.saved(), whole)
        self.assertEqual(self.partial(), [])

    async def test_note_resumes_after_a_crash_mid_write(self):
        await self.interrupt("note an -s home", after=4)
        for path in self.logs.rglob("*.json"):
            path.unlink()  # a crash leaves only the progress file
        [progress] = self.partial()
        progress.write_bytes(progress.read_bytes()[:-50])
        await self.cli("note an -s home")
        ids = [m["message_id"] for m in self.saved()[0]]
        self.assertEqual(ids, [int(m["id"]) for m in self.discord.messages[GENERAL]])

    async def test_note_resumes_counts_and_days(self):
        await self.interrupt("note ak 01212024 450 -s home", after=2)
        await self.cli("note ak 01212024 450 -s home")
        self.assertEqual(len(self.saved()[0]), 450)

        for path in self.logs.rglob("*.json"):
            path.unlink()
        self.discord.messages[GENERAL] = [
            message(START + timedelta(minutes=5 * n), PAL, GENERAL, n) for n in range(500)
        ]
        await self.interrupt("note ad 01212024 -s home", after=2)
        await self.cli("note ad 01212024 -s home")
        self.assertEqual(len(self.saved()[0]), 288)

    async def test_note_resumes_a_guild(self):
        # general takes 7 requests and news 1; fail once both have been saved.
        await self.interrupt("note an -g home", after=8)
        late = message(START + timedelta(hours=600), PAL, GENERAL, 7)
        self.discord.messages[GENERAL].append(late)
        await self.cli("note an -g home")
        ids = [m["message_id"] for m in self.saved()[0]]
        expected = self.discord.messages[GENERAL] + self.discord.messages[NEWS]
        self.assertEqual(ids, [int(m["id"]) for m in expected])

    async def test_note_does_not_resume_a_different_or_finished_run(self):
        await self.interrupt("note an -s home", after=2)
        self.assertNotIn("Resuming", await self.cli("note mn -s home"))
        self.assertIn("Resuming", await self.cli("note an -s home"))
        self.assertNotIn("Resuming", await self.cli("note an -s home"))
        self.assertEqual(len(self.saved()), 3)

    async def test_note_sorts_exports_into_folders(self):
        for place, folder in (("-c 600", "me/Home/general"), ("-g home", "me/Home"),
                              ("-c 700", "me/DMs/u2")):
            with self.subTest(place):
                out = await self.cli(f"note an {place}")
                self.assertEqual(Path(out.split()[-1]).parent, self.logs / folder)

    def test_folder_names_stay_inside_logs(self):
        for name, folder in (("a/b: c", "a_b_ c"), ("..", "_"), ("", "_"), ("🎄 chat", "🎄 chat")):
            self.assertEqual(chisel._safe(name), folder)
        self.assertLessEqual(len(chisel._safe("🎄" * 100).encode()), 255)

    async def test_note_refuses_to_run_twice_at_once(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with chisel.Ledger(1, ["run"], "me"):
                with self.assertRaisesRegex(ValueError, "already running"):
                    chisel.Ledger(1, ["run"], "me")

    async def test_failed_start_leaves_no_progress_file(self):
        await self.interrupt("note an -s home", after=0)
        self.assertEqual(self.partial(), [])

    async def test_delete_count_is_exact(self):
        await self.cli("delete mk 01212024 5 -s home", answer="y")
        self.assertEqual(self.count(), 495)

    async def test_delete_count_is_exact_across_a_guild(self):
        await self.cli("delete mk 01212024 5 -g home", answer="y")
        self.assertEqual(self.count() + self.count(NEWS), 496)

    async def test_delete_only_touches_own_messages(self):
        await self.cli("delete mn -s home --yes")
        self.prompt.assert_not_called()
        authors = {m["author"]["id"] for m in self.discord.messages[GENERAL]}
        self.assertEqual(authors, {PAL, STRANGER})
        for flags in ("an", "gn"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                await self.cli(f"delete {flags} -s home --yes")

    async def test_delete_needs_a_yes(self):
        for answer in ("", "n", None):
            await self.cli("delete mn -s home", answer=answer)
            self.prompt.assert_called_once()
        self.assertEqual(self.count(), 500)

    async def test_delete_does_nothing_after_a_failed_collection(self):
        self.discord.fail_after = 2
        with self.assertRaises(discord.HTTPException):
            await self.cli("delete mn -s home --yes")
        self.assertEqual(self.count(), 500)

    async def test_delete_skips_system_messages(self):
        mine = [m["id"] for m in self.discord.messages[GENERAL] if m["author"]["id"] == ME]
        self.discord.undeletable = {mine[0]}
        out = await self.cli("delete mn -s home --yes")
        self.assertIn(f"Deleted {len(mine) - 1}, skipped 1", out)

    async def test_direct_messages(self):
        await self.cli("note an -c 700 --key 2")
        self.assertEqual(len(self.saved()[0]), 4)
        await self.cli("delete mn -c 700", answer="y")
        self.assertEqual({m["author"]["id"] for m in self.discord.messages[DM]}, {PAL})

    async def test_empty_channel(self):
        self.assertIn("No messages found", await self.cli("note an -c 604"))
        self.assertIn("No messages found", await self.cli("delete mn -c 604"))

    async def test_sendto(self):
        await self.cli("sendto -s home hello there")
        self.assertEqual(self.discord.sent, [(GENERAL, "hello there")])

    async def test_channels_survives_types_discord_py_does_not_know(self):
        out = await self.cli("channels home")
        self.assertEqual(out.split(), [GENERAL, "general", NEWS, "news", SECRET, "secret", EMPTY, "empty"])

    async def test_bad_input(self):
        for line in ("note an 1212024 -s home", "note ad -s home",
                     "note ak 01212024 -s home", "note an -s nowhere"):
            with self.subTest(line), self.assertRaises(ValueError):
                await self.cli(line)


if __name__ == "__main__":
    unittest.main()
