import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon import errors

from todos_telegram import server


USER = SimpleNamespace(id=1, first_name="Test", last_name=None, username=None)


class ReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = Mock()
        self.client.is_connected.return_value = True
        self.client.connect = AsyncMock()
        self.client.disconnect = AsyncMock()
        self.client.get_me = AsyncMock(return_value=USER)
        self.factory = self.enterContext(patch.object(
            server, "make_readonly_client", return_value=self.client,
        ))
        await self.enterAsyncContext(server.lifespan(None))

    async def test_offline_start_and_later_recovery(self):
        self.factory.assert_not_called()
        self.client.connect.side_effect = [ConnectionError(), TimeoutError(), None]
        with self.assertRaises(TimeoutError):
            await server.telegram_get_me()
        self.assertEqual(self.client.connect.await_count, 2)
        self.assertEqual((await server.telegram_get_me())["id"], 1)

    async def test_idle_disconnect_and_concurrent_requests(self):
        await server.telegram_get_me()
        self.client.is_connected.return_value = False

        async def connect():
            await asyncio.sleep(0)
            self.client.is_connected.return_value = True

        self.client.connect.side_effect = connect
        results = await asyncio.gather(*(server.telegram_get_me() for _ in range(8)))
        self.assertEqual(len(results), 8)
        self.assertEqual(self.client.connect.await_count, 2)

    async def test_mid_page_failure_restarts_page_once(self):
        calls = []

        async def history(chat, **kwargs):
            calls.append((chat, kwargs))
            if len(calls) == 1:
                yield object()
                raise ConnectionError("Cannot send requests while disconnected")

        self.client.iter_messages = history
        result = await server.telegram_messages_since("me", 15)
        self.assertEqual(result, {"messages": [], "next_after_id": 15, "has_more": False})
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(self.client.connect.await_count, 2)

    async def test_concurrent_failures_share_reset_and_preserve_download(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def download(*args):
            started.set()
            await finish.wait()
            return {"ok": True}

        with patch.object(server, "download_attachment", download):
            pending = asyncio.create_task(server.telegram_download_attachment("me", 1))
            await started.wait()
            self.client.get_me.side_effect = [ConnectionError(), USER, USER, USER]
            readers = [asyncio.create_task(server.telegram_get_me()) for _ in range(2)]
            await asyncio.sleep(0)
            self.client.disconnect.assert_not_awaited()
            finish.set()
            self.assertEqual(await pending, {"ok": True})
            await asyncio.wait_for(asyncio.gather(*readers), 2)
        self.client.disconnect.assert_awaited_once()
        self.assertEqual(self.client.connect.await_count, 2)

    async def test_revoked_session_is_reloaded_on_next_call(self):
        for failure in (None, errors.SessionRevokedError(request=None)):
            self.client.get_me.side_effect = [USER, failure]
            with self.assertRaisesRegex(RuntimeError, "telegram-todos-login"):
                await server.telegram_get_me()
        self.client.get_me.side_effect = None
        await server.telegram_get_me()
        self.assertEqual(self.factory.call_count, 3)

    async def test_no_retry_on_flood_wait_or_cancellation(self):
        await server.telegram_get_me()
        for failure in (errors.FloodWaitError(request=None, capture=30), asyncio.CancelledError()):
            self.client.get_me.side_effect = failure
            with self.assertRaises(type(failure)):
                await server.telegram_get_me()
        self.assertEqual(server.connection.active, 0)
        self.client.connect.assert_awaited_once()
