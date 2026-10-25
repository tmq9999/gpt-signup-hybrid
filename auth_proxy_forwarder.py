"""Forwarder HTTP proxy cục bộ: nhận kết nối không cần auth ở 127.0.0.1 rồi chuyển lên upstream HTTP proxy
có Basic auth (thêm Proxy-Authorization).

Lý do: Mimic xử lý 407 của HTTP proxy qua CDP; sau khi Playwright attach (connect_over_cdp) thì mọi điều
hướng đều lỗi ERR_INVALID_AUTH_CREDENTIALS. Trình duyệt trỏ vào forwarder (không có 407) nên không phụ thuộc
cơ chế đó. Chỉ lắng nghe 127.0.0.1, cổng ngẫu nhiên, sống cùng một lần chạy.

Giới hạn: upstream phải là HTTP proxy (CONNECT cho HTTPS). Request HTTP thường chỉ được thêm auth ở request
đầu tiên của mỗi kết nối.
"""
from __future__ import annotations

import asyncio
import base64

_HEAD_LIMIT = 64 * 1024
_UPSTREAM_TIMEOUT_SECONDS = 20.0
_CHUNK = 64 * 1024
_HOP_HEADERS = (b"proxy-authorization:", b"proxy-connection:")


class AuthProxyForwarder:
    def __init__(self, *, host: str, port: int, username: str, password: str) -> None:
        self._upstream = (host, port)
        token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        self._auth_header = f"Proxy-Authorization: Basic {token}".encode("ascii")
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def port(self) -> int:
        if self._server is None or not self._server.sockets:
            raise RuntimeError("forwarder chưa start")
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self.port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> "AuthProxyForwarder":
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    def _inject_auth(self, head: bytes) -> bytes:
        lines = head.rstrip(b"\r\n").split(b"\r\n")
        kept = [lines[0]] + [ln for ln in lines[1:] if not ln.lower().startswith(_HOP_HEADERS)]
        kept.append(self._auth_header)
        return b"\r\n".join(kept) + b"\r\n\r\n"

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        upstream_writer: asyncio.StreamWriter | None = None
        try:
            try:
                head = await asyncio.wait_for(
                    reader.readuntil(b"\r\n\r\n"), timeout=_UPSTREAM_TIMEOUT_SECONDS
                )
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
                return
            if len(head) > _HEAD_LIMIT:
                return
            try:
                up_reader, upstream_writer = await asyncio.wait_for(
                    asyncio.open_connection(*self._upstream), timeout=_UPSTREAM_TIMEOUT_SECONDS
                )
            except (OSError, asyncio.TimeoutError):
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return

            upstream_writer.write(self._inject_auth(head))
            await upstream_writer.drain()

            if head.split(b" ", 1)[0].upper() == b"CONNECT":
                try:
                    reply = await asyncio.wait_for(
                        up_reader.readuntil(b"\r\n\r\n"), timeout=_UPSTREAM_TIMEOUT_SECONDS
                    )
                except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
                    writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    return
                if b" 200" not in reply.split(b"\r\n", 1)[0]:
                    writer.write(reply)  # chuyển nguyên lỗi upstream (vd 407) cho trình duyệt
                    await writer.drain()
                    return
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()

            await self._pipe_both(reader, writer, up_reader, upstream_writer)
        except (ConnectionError, OSError):
            pass
        finally:
            for w in (writer, upstream_writer):
                if w is not None:
                    w.close()

    @staticmethod
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await src.read(_CHUNK)
                if not data:
                    return
                dst.write(data)
                await dst.drain()
        except (ConnectionError, OSError):
            return

    async def _pipe_both(self, c_reader, c_writer, u_reader, u_writer) -> None:
        pipes = [
            asyncio.ensure_future(self._pipe(c_reader, u_writer)),
            asyncio.ensure_future(self._pipe(u_reader, c_writer)),
        ]
        try:
            await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for pipe in pipes:
                pipe.cancel()
            await asyncio.gather(*pipes, return_exceptions=True)
