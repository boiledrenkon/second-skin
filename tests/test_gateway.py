"""The bot's live connection, against a local fake gateway."""
import asyncio
import base64
import contextlib
import io
import json
import os
import unittest
import zlib
from unittest import mock

import discord
import yarl
from aiohttp import web

from src.core import bot
from tests.test_cli import CONFIG, DM, ME, PAL, START, FakeDiscord, fake_headers, message, user


class FakeGateway(FakeDiscord):
    def __init__(self, padding):
        super().__init__()
        self.padding = padding  # bytes added to the first message
        self.connections = 0

    def app(self):
        app = super().app()
        app.router.add_get("/gateway/", self.gateway)
        return app

    async def gateway(self, request):
        self.connections += 1
        ws = web.WebSocketResponse(compress=False)
        await ws.prepare(request)
        stream = zlib.compressobj()

        async def send(op, data=None, event=None):
            raw = json.dumps({"op": op, "d": data, "s": 1 if event else None, "t": event})
            await ws.send_bytes(stream.compress(raw.encode()) + stream.flush(zlib.Z_SYNC_FLUSH))

        await send(10, {"heartbeat_interval": 40000})
        async for received in ws:
            op = json.loads(received.data)["op"]
            if op == 1:
                await send(11)
            elif op == 2:
                await send(0, {
                    "user": user(ME), "users": [user(PAL)], "guilds": [], "session_id": "s",
                    "resume_gateway_url": str(request.url.with_scheme("ws").with_query(None)),
                    "private_channels": [{"id": DM, "type": 1, "recipient_ids": [PAL]}],
                    # Random, so that it stays this big when compressed.
                    "padding": base64.b64encode(os.urandom(self.padding)).decode(),
                }, "READY")
                await send(0, {"guilds": [], "merged_members": [],
                               "merged_presences": {"guilds": [], "friends": []}}, "READY_SUPPLEMENTAL")
        return ws


class GatewayTest(unittest.IsolatedAsyncioTestCase):
    async def connect(self, padding):
        """Bring the bot online, give it a command and return the fake Discord."""
        fake = FakeGateway(padding)
        runner = web.AppRunner(fake.app())
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        address = f"127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        with mock.patch.object(discord.http.Route, "BASE", f"http://{address}"), \
             mock.patch.object(discord.gateway.DiscordWebSocket, "DEFAULT_GATEWAY",
                               yarl.URL(f"ws://{address}/gateway/")), \
             mock.patch.object(discord.utils.Headers, "default", classmethod(fake_headers)), \
             mock.patch.object(bot, "open_toml", lambda _: CONFIG), \
             contextlib.redirect_stdout(io.StringIO()):
            client = bot.MessageCollector("me")
            async with client:
                running = asyncio.create_task(client.start("token"))
                try:
                    await client.wait_for("ready", timeout=10)
                    client._connection.parse_message_create(
                        message(START, ME, DM, content="¡which_connection"))
                    for _ in range(100):
                        if fake.sent:
                            break
                        await asyncio.sleep(0.02)
                finally:
                    running.cancel()
                    await asyncio.gather(running, return_exceptions=True)
        return fake

    async def test_goes_online_and_answers(self):
        for size, padding in (("small", 0), ("over 4 MB", 5_000_000)):
            with self.subTest(size):
                fake = await self.connect(padding)
                self.assertEqual(fake.sent, [(DM, "Not connected currently")])
                self.assertEqual(fake.connections, 1)


if __name__ == "__main__":
    unittest.main()
