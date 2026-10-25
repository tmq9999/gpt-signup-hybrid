"""Unit test AuthProxyForwarder với upstream proxy giả (asyncio), không cần mạng."""
from __future__ import annotations

import asyncio
import base64
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from auth_proxy_forwarder import AuthProxyForwarder  # noqa: E402

EXPECTED_AUTH = "Basic " + base64.b64encode(b"user-1:p@ss").decode()


class FakeUpstream:
    """HTTP proxy giả: CONNECT có đúng Proxy-Authorization -> 200 rồi echo; ngược lại 407."""

    def __init__(self) -> None:
        self.heads: list[bytes] = []
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        self.heads.append(head)
        if f"Proxy-Authorization: {EXPECTED_AUTH}".encode() not in head:
            writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        try:
            while data := await reader.read(1024):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()


class ForwarderTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.upstream = FakeUpstream()
        self.upstream_port = await self.upstream.start()

    async def asyncTearDown(self) -> None:
        await self.upstream.stop()

    def forwarder(self, **overrides) -> AuthProxyForwarder:
        params = {"host": "127.0.0.1", "port": self.upstream_port, "username": "user-1", "password": "p@ss"}
        params.update(overrides)
        return AuthProxyForwarder(**params)

    async def test_connect_is_authenticated_and_tunnels_bytes(self) -> None:
        async with self.forwarder() as fw:
            reader, writer = await asyncio.open_connection("127.0.0.1", fw.port)
            writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\nProxy-Connection: keep-alive\r\n\r\n")
            await writer.drain()
            reply = await reader.readuntil(b"\r\n\r\n")
            self.assertIn(b" 200", reply.split(b"\r\n", 1)[0])
            writer.write(b"hello-tunnel")
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.readexactly(12), 5), b"hello-tunnel")
            writer.close()
        head = self.upstream.heads[0]
        self.assertTrue(head.startswith(b"CONNECT example.com:443 HTTP/1.1"))
        self.assertIn(f"Proxy-Authorization: {EXPECTED_AUTH}".encode(), head)
        self.assertNotIn(b"Proxy-Connection", head)

    async def test_upstream_error_is_passed_back(self) -> None:
        async with self.forwarder(password="wrong") as fw:
            reader, writer = await asyncio.open_connection("127.0.0.1", fw.port)
            writer.write(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
            await writer.drain()
            reply = await reader.readuntil(b"\r\n\r\n")
            self.assertIn(b"407", reply.split(b"\r\n", 1)[0])
            writer.close()

    async def test_unreachable_upstream_returns_502(self) -> None:
        async with self.forwarder(port=1) as fw:
            reader, writer = await asyncio.open_connection("127.0.0.1", fw.port)
            writer.write(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
            await writer.drain()
            reply = await reader.readuntil(b"\r\n\r\n")
            self.assertIn(b"502", reply.split(b"\r\n", 1)[0])
            writer.close()

    async def test_listens_on_loopback_only_and_stops(self) -> None:
        fw = self.forwarder()
        port = await fw.start()
        self.assertEqual(fw._server.sockets[0].getsockname()[0], "127.0.0.1")
        await fw.stop()
        with self.assertRaises(OSError):
            await asyncio.open_connection("127.0.0.1", port)


if __name__ == "__main__":
    unittest.main(verbosity=2)
