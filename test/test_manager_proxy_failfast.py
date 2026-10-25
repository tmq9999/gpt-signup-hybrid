"""Pool proxy có cấu hình mà không còn proxy dùng được -> job dừng (không chạy direct); template SID không bị loại."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web.manager import JobManager, ProxyUnavailableError  # noqa: E402
from web.proxy_pool import get_proxy_pool  # noqa: E402

TEMPLATE = "proxy.example:5959:user-{sid}-x:secret"
PLAIN = "proxy.example:8080:user:secret"


class ProxyFailFastTest(unittest.TestCase):
    def setUp(self) -> None:
        self.pool = get_proxy_pool()
        self.saved = (list(self.pool.entries), self.pool.mode)
        self.addCleanup(lambda: self.pool.configure(self.saved[0], mode=self.saved[1]))
        self.pool.reset_dead()
        self.manager = JobManager(max_concurrent=1)
        self.logs: list[str] = []
        self.job = SimpleNamespace(log_lines=[])

    def resolve(self):
        return asyncio.run(self.manager._resolve_proxy_for_job(self.job, self.logs.append))

    def test_all_dead_pool_fails_instead_of_direct(self) -> None:
        self.pool.configure([PLAIN], mode="round_robin")
        self.pool.mark_dead(PLAIN)
        with self.assertRaises(ProxyUnavailableError):
            self.resolve()

    def test_empty_pool_runs_direct_with_log(self) -> None:
        self.pool.configure([], mode="round_robin")
        self.assertEqual(self.resolve(), (None, None))
        self.assertTrue(any("pool rỗng" in line for line in self.logs))

    def test_live_pool_returns_concrete_url(self) -> None:
        self.pool.configure([PLAIN], mode="round_robin")
        url, line = self.resolve()
        self.assertEqual(line, PLAIN)
        self.assertTrue(url.startswith("http://"))

    def test_template_line_survives_network_failure(self) -> None:
        self.pool.configure([TEMPLATE], mode="round_robin")
        self.job._active_proxy_line = TEMPLATE
        self.manager._job_log = lambda job, msg: self.logs.append(msg)
        self.manager._note_proxy_failure(self.job, "net::ERR_PROXY_CONNECTION_FAILED")
        self.assertEqual(self.pool.live_entries(), [TEMPLATE])

    def test_plain_line_is_marked_dead_on_network_failure(self) -> None:
        self.pool.configure([PLAIN], mode="round_robin")
        self.job._active_proxy_line = PLAIN
        self.manager._job_log = lambda job, msg: self.logs.append(msg)
        self.manager._note_proxy_failure(self.job, "net::ERR_PROXY_CONNECTION_FAILED")
        self.assertEqual(self.pool.live_entries(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
