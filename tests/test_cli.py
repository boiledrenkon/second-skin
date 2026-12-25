"""End-to-end CLI tests: the real discord.py-self client against a local fake API.

Run from the repo root: .venv/bin/python -m unittest
"""
import contextlib
import io
import json
import os
import shlex
import tempfile
import time
import unittest
from datetime import datetime as dt, timedelta, timezone
from pathlib import Path
from unittest import mock

import discord
from aiohttp import web

from src import util
from src.core import chisel, cli, serf

ME, PAL, STRANGER = "1", "2", "3"
GUILD = "500"
GENERAL, NEWS, SECRET, FORUM, EMPTY, DM = "600", "601", "602", "603", "604", "700"
GROUP_DM = "701"
THREAD, OLD_THREAD, POST = "800", "801", "802"
START = dt(2024, 1, 21, tzinfo=timezone.utc)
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
        "content": f"msg {n}", "timestamp": when.isoformat(),
        "edited_timestamp": None, "tts": False, "mention_everyone": False,
        "mentions": [], "mention_roles": [], "attachments": [], "embeds": [],
        "pinned": False, "type": 0, **extra,
    }


def reply(data, status=200):
    # Exact content type, as Discord sends it; the library won't parse otherwise.
    return web.Response(
        body=json.dumps(data).encode(), status=status,
        headers={"Content-Type": "application/json"},
    )


def page(messages, limit, before=None, after=None, around=None):
    """What Discord returns: up to limit messages, newest first."""
    ordered = sorted(messages, key=lambda m: int(m["id"]))
    if around is not None:  # the nearest ones, so not always the one asked for
        nearest = sorted(ordered, key=lambda m: abs(int(m["id"]) - around))[:limit]
        return sorted(nearest, key=lambda m: int(m["id"]), reverse=True)
    if after is not None:
        return [m for m in ordered if int(m["id"]) > after][:limit][::-1]
    return [m for m in ordered if before is None or int(m["id"]) < before][-limit:][::-1]


async def fake_headers(cls, *_):
    """Stands in for a lookup of current browser details on the internet."""
    return cls(platform="Windows", major_version=140, encoded_super_properties="",
               super_properties={"browser_user_agent": "test"})


class FakeDiscord:
    def __init__(self):
        self.threads = {}  # thread id -> channel id
        self.archived = set()  # threads that refuse deletions
        self.thread_pages = 0
        self.messages = {GENERAL: [], NEWS: [], EMPTY: []}
        self.undeletable = set()
        self.fail_after = None  # history requests allowed before a 400
        self.history_calls = 0
        self.sent = []
        self.searches = []

    def app(self):
        app = web.Application()
        app.router.add_get("/users/@me", self.me)
        app.router.add_get("/users/@me/guilds", self.guilds)
        app.router.add_get("/users/@me/channels", self.dms)
        app.router.add_get("/guilds/{g}", self.guild)
        app.router.add_get("/guilds/{g}/channels", self.channels)
        app.router.add_get("/channels/{c}", self.channel)
        app.router.add_get("/channels/{c}/messages", self.history)
        app.router.add_get("/channels/{c}/threads/search", self.search_threads)
        app.router.add_get("/guilds/{g}/messages/search", self.search)
        app.router.add_get("/channels/{c}/messages/search", self.search)
        app.router.add_post("/channels/{c}/messages", self.send)
        app.router.add_delete("/channels/{c}/messages/{m}", self.delete)
        return app

    def _channel(self, channel_id):
        names = {GENERAL: "general", NEWS: "news", SECRET: "secret", FORUM: "forum", EMPTY: "empty"}
        kind = {NEWS: 5, FORUM: 15}.get(channel_id, 0)
        return {"id": channel_id, "type": kind, "guild_id": GUILD, "name": names[channel_id],
                "position": int(channel_id), "permission_overwrites": []}

    def add_thread(self, thread, channel, messages):
        self.threads[thread] = channel
        self.messages[thread] = messages

    def _thread(self, thread):
        messages = self.messages[thread]
        return {"id": thread, "type": 11, "guild_id": GUILD, "parent_id": self.threads[thread],
                "owner_id": PAL, "name": f"thread{thread}",
                "message_count": len(messages), "member_count": 1, "rate_limit_per_user": 0,
                "last_message_id": messages[-1]["id"] if messages else None,
                "thread_metadata": {"archived": thread in self.archived, "locked": False,
                                    "auto_archive_duration": 1440,
                                    "archive_timestamp": START.isoformat()}}

    async def search_threads(self, request):
        channel, query = request.match_info["c"], request.query
        if channel == SECRET:
            return reply({"code": 50001, "message": "Missing Access"}, status=403)
        assert (query["sort_by"], query["sort_order"]) == ("creation_time", "desc")
        self.thread_pages += 1
        before, limit = int(query.get("max_id", 1 << 63)), int(query["limit"])
        found = sorted((int(t) for t, c in self.threads.items() if c == channel and int(t) < before),
                       reverse=True)
        return reply({"threads": [self._thread(str(t)) for t in found[:limit]], "members": [],
                      "has_more": len(found) > limit, "total_results": len(found)})

    async def me(self, request):
        return reply(user(ME))

    async def dms(self, request):
        return reply([
            {"id": DM, "type": 1, "recipients": [user(PAL)]},
            {"id": GROUP_DM, "type": 3, "name": "the gang", "icon": None, "owner_id": ME,
             "recipients": [user(PAL), user(STRANGER)]},
        ])

    async def guilds(self, request):
        return reply([{"id": GUILD, "name": "My Home"}, {"id": "501", "name": "Another"}])

    async def guild(self, request):
        return reply({"id": GUILD, "name": "Home", "roles": [], "emojis": [],
                                  "features": [], "owner_id": ME, "region": "x"})

    async def channels(self, request):
        unknown = {**self._channel(EMPTY), "id": "605", "type": 99}
        return reply([self._channel(c) for c in (GENERAL, NEWS, SECRET, FORUM, EMPTY)] + [unknown])

    async def channel(self, request):
        if request.match_info["c"] == DM:
            return reply({"id": DM, "type": 1, "recipients": [user(PAL)]})
        if request.match_info["c"] in self.threads:
            return reply(self._thread(request.match_info["c"]))
        return reply(self._channel(request.match_info["c"]))

    async def history(self, request):
        channel = request.match_info["c"]
        if channel == SECRET:
            return reply({"code": 50001, "message": "Missing Access"}, status=403)
        self.history_calls += 1
        if self.fail_after is not None and self.history_calls > self.fail_after:
            return reply({"code": 0, "message": "boom"}, status=400)
        found = page(self.messages[channel], **{k: int(v) for k, v in request.query.items()})
        return reply(found)

    async def search(self, request):
        """Like Discord: every word has to match, and results don't name their server."""
        query = request.query
        self.searches.append(query)
        if "c" in request.match_info:
            channels = [request.match_info["c"]]
        else:
            channels = query.getall("channel_id", None) or [c for c in self.messages if c != DM]
        low, high = int(query.get("min_id", 0)), int(query.get("max_id", 1 << 63))
        found = [
            m for c in channels for m in self.messages[c]
            if all(word in m["content"].lower() for word in query["content"].lower().split())
            and m["author"]["id"] in query.getall("author_id", [ME, PAL, STRANGER])
            and low < int(m["id"]) < high
        ]
        found.sort(key=lambda m: int(m["id"]), reverse=query.get("sort_order") != "asc")
        hits = found[:int(query["limit"])]
        threads = {m["channel_id"] for m in hits} & set(self.threads)
        return reply({"messages": [[m] for m in hits], "total_results": len(found),
                      "threads": [self._thread(t) for t in threads], "members": []})

    async def send(self, request):
        body = await request.json()
        self.sent.append((request.match_info["c"], body["content"]))
        return reply(message(START, ME, request.match_info["c"]))

    async def delete(self, request):
        channel, target = request.match_info["c"], request.match_info["m"]
        if channel in self.archived:
            return reply({"code": 50083, "message": "Thread is archived"}, status=400)
        if target in self.undeletable:
            return reply({"code": 50021, "message": "System message"}, status=403)
        self.messages[channel] = [m for m in self.messages[channel] if m["id"] != target]
        return web.Response(status=204)


class CliTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Not UTC, so that a date without a timezone shows up as a wrong result.
        zone = mock.patch.dict(os.environ, TZ="America/New_York")
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)  # cleanups run in reverse: this one first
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
            mock.patch.object(discord.utils.Headers, "default", classmethod(fake_headers)),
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
            await cli.run(cli.build_parser().parse_args(["me", *shlex.split(line)]))
        self.prompt = prompt
        return out.getvalue()

    def saved(self):
        return [json.loads(path.read_text()) for path in sorted(self.logs.rglob("*.json"))]

    def count(self, channel=GENERAL):
        return len(self.discord.messages[channel])

    async def test_note_everyone_pages_through_the_whole_channel(self):
        await self.cli("note everyone now 01212024 -s home")
        [log] = self.saved()
        self.assertEqual(len(log), 500)
        self.assertEqual(len({m["message_id"] for m in log}), 500)

    async def test_note_without_a_date_starts_at_the_beginning(self):
        await self.cli("note everyone now -c 600")
        self.assertEqual(len(self.saved()[0]), 500)

    async def test_note_group_keeps_only_listed_users(self):
        await self.cli("note users now 01212024 -s home")
        self.assertEqual({m["name"] for m in self.saved()[0]}, {"u2"})

    async def test_note_group_needs_users(self):
        with mock.patch.dict(CONFIG, users={}), self.assertRaisesRegex(ValueError, "users"):
            await self.cli("note users now 01212024 -s home")

    async def test_note_day_stops_at_midnight(self):
        await self.cli("note everyone date 01222024 -s home")
        [log] = self.saved()
        self.assertEqual({m["created_at"][:10] for m in log}, {"2024-01-22"})
        self.assertEqual(len(log), 24)

    async def test_note_formats(self):
        def key(m):
            return f"{m['created_at']}###{m['name']}###{m['message_id']}"

        out = await self.cli("note everyone num 3 01212024 -s home --format list full-list map full-map")
        logs = {}
        for path in out.split()[-4:]:
            spec = Path(path).name.split("-", 3)[3].rsplit("-", 1)[0]
            logs[spec] = json.loads(Path(path).read_text())
        simple, full = logs["list"], logs["full-list"]
        self.assertEqual((len(logs), len(simple), len(simple[0]), len(full[0])), (4, 3, 6, 29))
        self.assertEqual([{k: m[k] for k in simple[0]} for m in full], simple)
        self.assertEqual(logs["map"], {key(m): m for m in simple})
        self.assertEqual(logs["full-map"], {key(m): m for m in full})
        await self.cli("note everyone num 3 -s home")
        self.assertEqual(len(self.saved()), 5)  # one file by default

    async def test_note_guild_covers_readable_text_channels(self):
        out = await self.cli("note me now 01212024 -g home")
        self.assertIn("Skipped secret", out)
        self.assertEqual(len(self.saved()[0]), 166 + 1)

    async def test_note_error_saves_partial_and_raises(self):
        self.discord.fail_after = 2
        with self.assertRaises(discord.HTTPException):
            await self.cli("note everyone now 01212024 -s home")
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
        await self.cli("note everyone now 01212024 -s home --format list full-list map full-map")
        whole = self.saved()
        for path in self.logs.rglob("*.json"):
            path.unlink()
        await self.interrupt("note everyone now 01212024 -s home --format list full-list map full-map", after=2)
        out = await self.cli("note everyone now 01212024 -c 600 --format full-map map full-list list")  # same channel
        self.assertIn("200 messages already saved", out)
        self.assertEqual(self.discord.history_calls, 5)  # 7 from the start
        self.assertEqual(self.saved(), whole)
        self.assertEqual(self.partial(), [])

    async def test_note_resumes_after_a_crash_mid_write(self):
        await self.interrupt("note everyone now -s home", after=4)
        for path in self.logs.rglob("*.json"):
            path.unlink()  # a crash leaves only the progress file
        [progress] = self.partial()
        progress.write_bytes(progress.read_bytes()[:-50])
        await self.cli("note everyone now -s home")
        ids = [m["message_id"] for m in self.saved()[0]]
        self.assertEqual(ids, [int(m["id"]) for m in self.discord.messages[GENERAL]])

    async def test_note_resumes_counts_and_days(self):
        await self.interrupt("note everyone num 450 01212024 -s home", after=2)
        await self.cli("note everyone num 450 01212024 -s home")
        self.assertEqual(len(self.saved()[0]), 450)

        for path in self.logs.rglob("*.json"):
            path.unlink()
        self.discord.messages[GENERAL] = [
            message(START + timedelta(minutes=5 * n), PAL, GENERAL, n) for n in range(500)
        ]
        await self.interrupt("note everyone date 01212024 -s home", after=2)
        await self.cli("note everyone date 01212024 -s home")
        self.assertEqual(len(self.saved()[0]), 288)

    async def test_note_resumes_a_guild(self):
        # general takes 7 requests and news 1; fail once both have been saved.
        await self.interrupt("note everyone now -g home", after=8)
        late = message(START + timedelta(hours=600), PAL, GENERAL, 7)
        self.discord.messages[GENERAL].append(late)
        await self.cli("note everyone now -g home")
        ids = [m["message_id"] for m in self.saved()[0]]
        expected = self.discord.messages[GENERAL] + self.discord.messages[NEWS]
        self.assertEqual(ids, [int(m["id"]) for m in expected])

    async def test_note_does_not_resume_a_different_or_finished_run(self):
        await self.interrupt("note everyone now -s home", after=2)
        self.assertNotIn("Resuming", await self.cli("note me now -s home"))
        self.assertIn("Resuming", await self.cli("note everyone now -s home"))
        self.assertNotIn("Resuming", await self.cli("note everyone now -s home"))
        self.assertEqual(len(self.saved()), 3)

    async def test_note_sorts_exports_into_folders(self):
        for place, folder in (("-c 600", "me/Home/general"), ("-g home", "me/Home"),
                              ("-c 700", "me/DMs/u2")):
            with self.subTest(place):
                out = await self.cli(f"note everyone now {place}")
                self.assertEqual(Path(out.split()[-1]).parent, self.logs / folder)

    async def test_exports_never_share_a_name(self):
        for _ in range(3):
            await self.cli("note everyone now -c 600")
        self.assertEqual(len(self.saved()), 3)

    async def test_dates_are_in_the_configured_timezone(self):
        # New York's clocks went forward on this day, so it was 23 hours long.
        self.discord.messages[GENERAL] = [
            message(dt(2024, 3, 10, tzinfo=timezone.utc) + timedelta(hours=n), ME, GENERAL, n)
            for n in range(48)
        ]
        with mock.patch.dict(CONFIG, timezone="America/New_York"):
            await self.cli("note everyone date 03102024 -s home")
            await self.cli("delete me date 03102024 -s home", answer="n")
        [log] = self.saved()
        self.assertEqual(len(log), 23)
        self.assertEqual((log[0]["created_at"], log[-1]["created_at"]),
                         ("2024-03-10 05:00:00+00:00", "2024-03-11 03:00:00+00:00"))
        self.assertIn("2024-03-10 00:00 to 2024-03-10 23:00", self.prompt.call_args.args[0])

    async def test_bad_timezone(self):
        for zone in ("Mars/Base", "", "../etc", 5):
            with self.subTest(zone), mock.patch.dict(CONFIG, timezone=zone), \
                 self.assertRaisesRegex(ValueError, "timezone"):
                await self.cli("note everyone now 01212024 -s home")

    def hours(self, channel, *hours, author=ME):
        return [message(START + timedelta(hours=n), author, channel, n) for n in hours]

    async def test_note_guild_includes_threads_and_forum_posts(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 1, 2))
        self.discord.add_thread(OLD_THREAD, GENERAL, self.hours(OLD_THREAD, 3))
        self.discord.archived = {OLD_THREAD}
        self.discord.add_thread(POST, FORUM, self.hours(POST, 4, 5, 6))
        await self.cli("note me now 01212024 -g home --format full-list")
        [log] = self.saved()
        counts = {name: sum(m["channel"] == name for m in log)
                  for name in ("general", "news", "thread800", "thread801", "thread802")}
        self.assertEqual(counts, {"general": 166, "news": 1, "thread800": 2,
                                  "thread801": 1, "thread802": 3})
        self.assertEqual({m["guild"] for m in log}, {"Home"})

    async def test_note_guild_pages_through_threads(self):
        threads = [str(n) for n in range(1000, 1060)]
        for thread in threads:
            self.discord.add_thread(thread, FORUM, self.hours(thread, 1))
        await self.cli("note everyone now -g home --format full-list")
        found = [m["channel"] for m in self.saved()[0] if m["channel"].startswith("thread")]
        self.assertEqual(found, [f"thread{thread}" for thread in threads])
        self.assertEqual(self.discord.thread_pages, 3 + 3)  # forum, then one per text channel

    async def test_note_guild_skips_threads_that_ended_before_the_date(self):
        self.discord.add_thread(THREAD, FORUM, self.hours(THREAD, 1))
        self.discord.add_thread(POST, FORUM, self.hours(POST, 24))  # first moment of the 22nd
        self.discord.messages[GENERAL] = self.discord.messages[NEWS] = []
        await self.cli("note everyone now 01222024 -g home")
        self.assertEqual(len(self.saved()[0]), 1)
        # One for each of three empty text channels, two for the post, none for the thread.
        self.assertEqual(self.discord.history_calls, 5)

    async def test_note_and_delete_in_one_thread(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 1, 2) + self.hours(THREAD, 3, author=PAL))
        out = await self.cli(f"note everyone now -c {THREAD}")
        self.assertEqual(Path(out.split()[-1]).parent, self.logs / "me/Home/thread800")
        self.assertEqual(len(self.saved()[0]), 3)
        await self.cli(f"delete me now -c {THREAD} --yes")
        self.assertEqual({m["author"]["id"] for m in self.discord.messages[THREAD]}, {PAL})

    async def test_note_channel_includes_its_threads_but_delete_does_not(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 1, 2))
        self.discord.add_thread(POST, FORUM, self.hours(POST, 1))
        for place in ("-s home", "-c 600"):
            out = await self.cli(f"note me now {place} --format full-list")
            path = Path(out.split()[-1])
            self.assertEqual(path.parent, self.logs / "me/Home/general")
            channels = [m["channel"] for m in json.loads(path.read_text())]
            self.assertEqual(channels, ["general"] * 166 + ["thread800"] * 2)
        await self.cli("delete me now -s home --yes")
        self.assertEqual((self.count(), self.count(THREAD)), (500 - 166, 2))

    async def test_note_channel_resumes_inside_a_thread(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, *range(1, 301)))
        # general takes 7 requests; fail after the thread's first page.
        await self.interrupt("note everyone now -s home", after=9)
        await self.cli("note everyone now -s home")
        ids = [m["message_id"] for m in self.saved()[0]]
        expected = self.discord.messages[GENERAL] + self.discord.messages[THREAD]
        self.assertEqual(ids, [int(m["id"]) for m in expected])

    async def test_note_count_spans_a_channel_and_its_threads(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 1, 2, 3))
        await self.cli("note everyone num 502 01212024 -s home")
        self.assertEqual(len(self.saved()[0]), 502)

    async def test_note_unreadable_channel_is_an_error(self):
        with self.assertRaises(discord.Forbidden):
            await self.cli(f"note everyone now -c {SECRET}")

    async def test_delete_guild_covers_threads_but_skips_archived_ones(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 1, 2))
        self.discord.add_thread(OLD_THREAD, GENERAL, self.hours(OLD_THREAD, 3))
        self.discord.archived = {OLD_THREAD}
        out = await self.cli("delete me now -g home --yes")
        self.assertIn(f"Deleted {166 + 1 + 2}, skipped 1", out)
        self.assertEqual((self.count(THREAD), self.count(OLD_THREAD)), (0, 1))

    def test_folder_names_stay_inside_logs(self):
        for name, folder in (("a/b: c", "a_b_ c"), ("..", "_"), ("", "_"), ("🎄 chat", "🎄 chat")):
            self.assertEqual(chisel._safe(name), folder)
        self.assertLessEqual(len(chisel._safe("🎄" * 100).encode()), 255)

    async def test_note_refuses_to_run_twice_at_once(self):
        with contextlib.redirect_stdout(io.StringIO()):
            with chisel.Ledger(["list"], ["run"], "me"):
                with self.assertRaisesRegex(ValueError, "already running"):
                    chisel.Ledger(["list"], ["run"], "me")

    async def test_failed_start_leaves_no_progress_file(self):
        await self.interrupt("note everyone now -s home", after=0)
        self.assertEqual(self.partial(), [])

    async def test_delete_count_is_exact(self):
        await self.cli("delete me num 5 01212024 -s home", answer="y")
        self.assertEqual(self.count(), 495)

    async def test_delete_count_is_exact_across_a_guild(self):
        await self.cli("delete me num 5 01212024 -g home", answer="y")
        self.assertEqual(self.count() + self.count(NEWS), 496)

    async def test_delete_only_touches_own_messages(self):
        await self.cli("delete me now -s home --yes")
        self.prompt.assert_not_called()
        authors = {m["author"]["id"] for m in self.discord.messages[GENERAL]}
        self.assertEqual(authors, {PAL, STRANGER})
        for flags in ("everyone now", "users now"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                await self.cli(f"delete {flags} -s home --yes")

    async def test_delete_needs_a_yes(self):
        for answer in ("", "n", None):
            await self.cli("delete me now -s home", answer=answer)
            self.prompt.assert_called_once()
        self.assertEqual(self.count(), 500)

    async def test_delete_does_nothing_after_a_failed_collection(self):
        self.discord.fail_after = 2
        with self.assertRaises(discord.HTTPException):
            await self.cli("delete me now -s home --yes")
        self.assertEqual(self.count(), 500)

    async def test_delete_skips_system_messages(self):
        mine = [m["id"] for m in self.discord.messages[GENERAL] if m["author"]["id"] == ME]
        self.discord.undeletable = {mine[0]}
        out = await self.cli("delete me now -s home --yes")
        self.assertIn(f"Deleted {len(mine) - 1}, skipped 1", out)

    async def test_direct_messages(self):
        await self.cli("note everyone now -c 700 --format full-list")
        self.assertEqual(len(self.saved()[0]), 4)
        await self.cli("delete me now -c 700", answer="y")
        self.assertEqual({m["author"]["id"] for m in self.discord.messages[DM]}, {PAL})

    async def test_empty_channel(self):
        self.assertIn("No messages found", await self.cli("note everyone now -c 604"))
        self.assertIn("No messages found", await self.cli("delete me now -c 604"))

    async def test_sendto(self):
        out = await self.cli("sendto -s home hello there")
        self.assertEqual(self.discord.sent, [(GENERAL, "hello there")])
        self.assertRegex(out, rf"^https://discord.com/channels/{GUILD}/{GENERAL}/\d+\n$")

    def links(self, channel, author=ME):
        guild = "@me" if channel == DM else GUILD
        return [f"https://discord.com/channels/{guild}/{channel}/{m['id']}"
                for m in self.discord.messages[channel] if m["author"]["id"] == author]

    async def test_delete_links_deletes_exactly_those(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 1, 2))
        gone = [*self.links(GENERAL)[3:5], self.links(THREAD)[0], self.links(DM)[1]]
        places = (GENERAL, THREAD, DM)
        before = [set(self.ids(place)) for place in places]
        out = await self.cli(f"delete-links {' '.join(gone)} {gone[0]} -y")
        self.prompt.assert_not_called()
        self.assertIn("Deleted 4, skipped 0", out)
        removed = [ids - set(self.ids(place)) for ids, place in zip(before, places)]
        wanted = [int(link.rsplit("/", 1)[1]) for link in gone]
        self.assertEqual(removed, [set(wanted[:2]), {wanted[2]}, {wanted[3]}])

    async def test_delete_links_refuses_other_peoples_messages(self):
        links = [*self.links(GENERAL)[:2], self.links(GENERAL, PAL)[0]]
        with self.assertRaisesRegex(ValueError, "Not your message"):
            await self.cli(f"delete-links {' '.join(links)} -y")
        self.assertEqual(self.count(), 500)

    async def test_delete_links_needs_a_yes(self):
        link = self.links(GENERAL)[0]
        for answer in ("n", None):
            await self.cli(f"delete-links {link}", answer=answer)
            self.prompt.assert_called_once()
        self.assertEqual(self.count(), 500)
        await self.cli(f"delete-links {link}", answer="y")
        self.assertEqual(self.count(), 499)

    async def test_delete_links_can_be_repeated(self):
        first, second = self.links(GENERAL)[:2]
        await self.cli(f"delete-links {first} -y")
        out = await self.cli(f"delete-links {first} {second} -y")
        self.assertIn("Not found", out)
        self.assertIn("Deleted 1, skipped 0", out)
        self.assertIn("No messages found", await self.cli(f"delete-links {first} -y"))
        self.assertEqual(self.count(), 498)

    async def test_delete_links_checks_every_link_first(self):
        good = self.links(GENERAL)[0]
        for bad in ("123", good.rsplit("/", 1)[0], f"{good}/1", good.replace("discord", "example")):
            with mock.patch.object(discord.Client, "login") as login:
                with self.assertRaisesRegex(ValueError, "Not a message link"):
                    await self.cli(f"delete-links {good} {bad} -y")
                login.assert_not_called()

    async def test_saved_links_delete_only_what_was_saved(self):
        out = await self.cli("note me num 3 --newest -s home --format full-list")
        saved = json.loads(Path(out.split()[-1]).read_text())
        late = message(START + timedelta(hours=600), ME, GENERAL, 7)
        self.discord.messages[GENERAL].append(late)
        await self.cli(f"delete-links {' '.join(m['jump_url'] for m in saved)} -y")
        self.assertEqual(self.count(), 501 - 3)
        self.assertIn(int(late["id"]), self.ids())
        self.assertFalse({m["message_id"] for m in saved} & set(self.ids()))

    def say(self, channel, hour, text, author=ME):
        m = message(START + timedelta(hours=hour), author, channel, 50, content=text)
        self.discord.messages[channel].append(m)
        self.discord.messages[channel].sort(key=lambda m: int(m["id"]))
        guild = "@me" if channel == DM else GUILD
        return f"https://discord.com/channels/{guild}/{channel}/{m['id']}"

    async def test_search_prints_matches_and_saves_nothing(self):
        self.discord.add_thread(THREAD, GENERAL, [])
        first = self.say(GENERAL, 30, "Acme is\nthe worst")
        second = self.say(THREAD, 40, "left acme")
        theirs = self.say(NEWS, 50, "acme news", author=PAL)
        dm = self.say(DM, 60, "acme again")
        self.assertEqual(await self.cli("search acme me now -g home"),
                         f"{second}\t2024-01-22 16:00\tu1\tleft acme\n"
                         f"{first}\t2024-01-22 06:00\tu1\tAcme is the worst\n")
        for line, links in (
            ("search acme everyone now -g home --oldest", [first, second, theirs]),
            ("search acme users now -g home", [theirs]),
            ("search acme everyone num 1 -g home", [theirs]),
            ("search 'worst acme' everyone now -s home", [first]),
            ("search acme me now -c 700", [dm]),
            ("search acme me date 01222024 -g home", [second, first]),
            ("search acme me date 01222024 01222024-1600 -g home", [first]),
            ("search acme me now 01222024-1600 -g home", [second]),
        ):
            with self.subTest(line):
                out = await self.cli(line)
                self.assertEqual([row.split("\t")[0] for row in out.splitlines()], links)
        self.assertEqual(await self.cli("search nothing me now -g home"), "No messages found\n")
        self.assertFalse(self.logs.exists())

    async def test_search_reads_every_page(self):
        out = await self.cli("search msg me now -s home")
        links = [row.split("\t")[0] for row in out.splitlines()]
        self.assertEqual(links, self.links(GENERAL)[::-1])
        self.assertEqual(len(self.discord.searches), 7)  # 166 messages, 25 at a time
        out = await self.cli("search msg me num 30 -s home --oldest")
        self.assertEqual([row.split("\t")[0] for row in out.splitlines()], self.links(GENERAL)[:30])

    async def test_search_needs_text(self):
        with self.assertRaisesRegex(ValueError, "needs some text"):
            await self.cli("search ' ' me now -s home")

    async def test_found_messages_can_be_saved_and_deleted(self):
        self.discord.add_thread(THREAD, GENERAL, [])
        links = [self.say(GENERAL, 30, "acme one"), self.say(THREAD, 40, "acme two")]
        out = await self.cli("search acme me now -g home")
        found = " ".join(row.split("\t")[0] for row in out.splitlines())
        out = await self.cli(f"note-links {found} --format list full-list")
        paths = [Path(line) for line in out.splitlines()]
        self.assertEqual({path.parent for path in paths}, {self.logs / "me/Home"})
        simple, full = (json.loads(path.read_text()) for path in paths)
        self.assertEqual({m["content"] for m in simple}, {"acme one", "acme two"})
        self.assertEqual({m["jump_url"] for m in full}, set(links))
        self.assertEqual({m["channel"] for m in full}, {"general", "thread800"})
        self.assertEqual(self.partial(), [])
        self.assertIn("Deleted 2, skipped 0", await self.cli(f"delete-links {found} -y"))

    async def test_note_links_folders_and_missing_messages(self):
        mine, theirs = self.links(GENERAL)[0], self.links(GENERAL, PAL)[0]
        gone = mine.rsplit("/", 1)[0] + "/1"
        out = await self.cli(f"note-links {theirs} {gone} {mine} {mine}")
        self.assertIn("Not found: 1 in general", out)
        path = Path(out.splitlines()[-1])
        self.assertEqual(path.parent, self.logs / "me/Home/general")
        ids = [m["message_id"] for m in json.loads(path.read_text())]
        self.assertEqual(ids, sorted(int(link.rsplit("/", 1)[1]) for link in (mine, theirs)))
        out = await self.cli(f"note-links {mine} {self.links(DM)[0]}")
        self.assertEqual(Path(out.splitlines()[-1]).parent, self.logs / "me")
        self.assertEqual(await self.cli(f"note-links {gone}"),
                         "Not found: 1 in general\nNo messages found\n")

    async def test_dms(self):
        self.assertEqual(await self.cli("dms"), f"{DM}\tu{PAL}\n{GROUP_DM}\tthe gang\n")

    def test_unknown_account_lists_names_but_not_tokens(self):
        tokens = {"tokens": {"mine": "s3cret", "blank": ""}}
        with mock.patch.object(util, "open_toml", lambda _: tokens):
            self.assertEqual(util.resolve_user_token("mine"), "s3cret")
            for name in ("other", "blank"):
                with self.assertRaises(ValueError) as raised:
                    util.resolve_user_token(name)
                self.assertRegex(str(raised.exception), "Accounts: mine$")

    async def test_servers_lists_all_and_marks_configured_ones(self):
        self.assertEqual(await self.cli("servers"), "501\tAnother\n500\tMy Home\t(home)\n")

    async def test_channels_lists_only_text_channels(self):
        out = await self.cli("channels home")
        self.assertEqual(out.split(), [GENERAL, "general", NEWS, "news", SECRET, "secret", EMPTY, "empty"])

    def ids(self, channel=GENERAL):
        return [int(m["id"]) for m in self.discord.messages[channel]]

    async def test_delete_takes_the_newest_unless_told_otherwise(self):
        mine = [m["id"] for m in self.discord.messages[GENERAL] if m["author"]["id"] == ME]
        for line, gone in (("delete me num 2", mine[-2:]), ("delete me num 2 01212024", mine[-4:-2]),
                           ("delete me num 1 --oldest", mine[:1])):
            with self.subTest(line):
                before = self.ids()
                await self.cli(f"{line} -s home --yes")
                self.assertEqual(set(before) - set(self.ids()), set(map(int, gone)))

    async def test_newest_stops_at_the_date(self):
        for flags in ("now", "num 400"):
            with self.subTest(flags):
                self.discord.messages[GENERAL] = self.hours(GENERAL, *range(300))
                await self.cli(f"delete me {flags} 01222024 -s home --yes")
                self.assertEqual(self.count(), 24)

    async def test_times_of_day(self):
        self.discord.messages[GENERAL] = self.hours(GENERAL, *range(48))
        with mock.patch.dict(CONFIG, timezone="America/New_York"):
            await self.cli("delete me now 01212024-1430 -s home", answer="n")
            self.assertIn("Delete 28 messages from general, 2024-01-21 15:00 to 2024-01-22 18:00",
                          self.prompt.call_args.args[0])
            for direction in ("--newest", "--oldest"):  # the rest of that day
                out = await self.cli(f"note everyone date 01212024-0500 -s home {direction}")
                log = json.loads(Path(out.split()[-1]).read_text())
                self.assertEqual((len(log), log[0]["created_at"]), (19, "2024-01-21 10:00:00+00:00"))

    async def test_date_ranges(self):
        # One message an hour from midnight UTC on January 21.
        for words, first, last in (
            ("date 01212024 01222024", 1, 47), ("date 01222024 01222024", 24, 47),
            ("date 01212024-0600 01212024-0900", 6, 8), ("date 01212024-0600 01222024", 6, 47),
            ("date 01212024 01222024-0600", 1, 29),
        ):
            for direction in ("--newest", "--oldest"):
                with self.subTest(words, direction=direction):
                    out = await self.cli(f"note everyone {words} -s home --format full-list {direction}")
                    log = json.loads(Path(out.split()[-1]).read_text())
                    self.assertEqual([m["content"] for m in log],
                                     [f"msg {n}" for n in range(first, last + 1)])
        for direction, hours in (("--newest", (46, 47)), ("--oldest", (1, 2))):
            out = await self.cli(f"note everyone num 2 01212024 01222024 -s home --format full-list {direction}")
            log = json.loads(Path(out.split()[-1]).read_text())
            self.assertEqual([m["content"] for m in log], [f"msg {n}" for n in hours])

    async def test_delete_stays_inside_the_range(self):
        kept = [m["id"] for n, m in enumerate(self.discord.messages[GENERAL], 1)
                if m["author"]["id"] != ME or not 24 <= n < 72]
        await self.cli("delete me date 01222024 01232024 -s home --yes")
        self.assertEqual([m["id"] for m in self.discord.messages[GENERAL]], kept)

    async def test_note_newest_is_written_in_date_order(self):
        for spec in ("list", "full-list"):
            out = await self.cli(f"note everyone num 250 --newest -s home --format {spec}")
            log = json.loads(Path(out.split()[-1]).read_text())
            self.assertEqual([m["message_id"] for m in log], self.ids()[-250:])

    async def test_note_newest_resumes(self):
        await self.interrupt("note everyone now --newest -s home", after=2)
        self.assertEqual([m["message_id"] for m in self.saved()[0]], self.ids()[-200:])
        self.assertNotIn("Resuming", await self.cli("note everyone now -s home"))  # another direction
        self.assertIn("Resuming", await self.cli("note everyone now --newest -s home"))
        self.assertEqual([[m["message_id"] for m in log] for log in self.saved()], [self.ids()] * 2)

    async def test_newest_counts_across_channels_and_threads(self):
        self.discord.add_thread(THREAD, GENERAL, self.hours(THREAD, 5, 497, 900))
        self.discord.add_thread(POST, FORUM, self.hours(POST, 901))
        out = await self.cli("note me num 3 --newest -s home --format full-list")
        log = json.loads(Path(out.split()[-1]).read_text())
        self.assertEqual([(m["channel"], m["content"]) for m in log],
                         [("thread800", "msg 497"), ("general", "msg 498"), ("thread800", "msg 900")])
        await self.cli("delete me num 2 -g home --yes")
        self.assertEqual((self.count(), self.count(THREAD), self.count(POST)), (500, 2, 0))

    async def test_a_mistyped_date_is_not_a_count(self):
        for words in ("1212024", "121024", "13012024", "01212024-2560", "01212024 5 6", "5 x"):
            with self.subTest(words), self.assertRaises(ValueError):
                await self.cli(f"delete me num {words} -s home --yes")
        for words in ("now 5", "now 01212024 01222024", "date 5", "date 01222024 01212024",
                      "date 01212024-1430 01212024-1430", "date 01212024 01222024 01232024"):
            with self.subTest(words), self.assertRaises(ValueError):
                await self.cli(f"delete me {words} -s home --yes")
        for line in ("delete mk 5 -s home --yes", "delete me now -s home --yes 01222024"):
            with self.subTest(line), self.assertRaises(SystemExit), \
                 contextlib.redirect_stderr(io.StringIO()):
                await self.cli(line)
        self.assertEqual(self.count(), 500)

    async def test_bad_input(self):
        for line in ("note everyone now 1212024 -s home", "note everyone date -s home",
                     "note everyone num 01212024 -s home", "note everyone now -s nowhere"):
            with self.subTest(line), self.assertRaises(ValueError):
                await self.cli(line)


if __name__ == "__main__":
    unittest.main()
