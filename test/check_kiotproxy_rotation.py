"""Verify KiotProxy API key pool, rotation (/new -> /current fallback), ProxyPool integration, Settings Store allowlist, and live Docker endpoints."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from db.engine import DatabaseEngine
from db.repositories import (
    RepositoryError,
    SettingsRepository,
    _EXACT_KEYS,
    _SENSITIVE_KEYS,
    _validate_type_constraint,
)
from web.kiotproxy import (
    KiotProxyKeyDeadError,
    KiotProxyRotator,
    _build_proxy_url_from_kiot_data,
    extract_kiotproxy_key,
    is_kiotproxy_line,
    mask_kiotproxy_key,
    normalize_kiotproxy_keys,
    to_kiotproxy_line,
)
from web.proxy_format import has_template, mask_proxy
from web.proxy_pool import ProxyPool


def test_settings_allowlist_and_validators() -> None:
    expected_keys = {
        "kiotproxy.enabled": True,
        "kiotproxy.keys": ["K1111111111111111", "K2222222222222222"],
        "kiotproxy.region": "bac",
        "kiotproxy.protocol": "http",
        "kiotproxy.auth_mode": "ip",
        "kiotproxy.rotation_policy": "new_then_current",
    }
    for k, v in expected_keys.items():
        assert k in _EXACT_KEYS, f"Missing {k} in _EXACT_KEYS"
        _validate_type_constraint(k, v)
    assert "kiotproxy.keys" in _SENSITIVE_KEYS

    with tempfile.TemporaryDirectory() as tmpdir:
        eng = DatabaseEngine(Path(tmpdir) / "test.db")
        repo = SettingsRepository(eng)
        repo.bulk_set(expected_keys)
        for k, v in expected_keys.items():
            assert repo.get(k) == v

        # Invalid cases must raise RepositoryError
        bad_cases = [
            ("kiotproxy.enabled", "yes"),
            ("kiotproxy.keys", "not-a-list"),
            ("kiotproxy.keys", [""]),
            ("kiotproxy.region", "invalid_region"),
            ("kiotproxy.protocol", "ftp"),
            ("kiotproxy.auth_mode", "basic"),
            ("kiotproxy.rotation_policy", "invalid_policy"),
        ]
        for k, bad_val in bad_cases:
            raised = False
            try:
                repo.set(k, bad_val)
            except RepositoryError:
                raised = True
            assert raised, f"Expected RepositoryError for {k}={bad_val!r}"
        eng.close()


def test_kiotproxy_parsing_and_proxy_format() -> None:
    keys = normalize_kiotproxy_keys(
        "K1234567890abcdef\nkiotproxy://Kfedcba0987654321\nkiot:K1234567890abcdef\n  \nKthirdKey99999999"
    )
    assert keys == ["K1234567890abcdef", "Kfedcba0987654321", "KthirdKey99999999"]

    line = to_kiotproxy_line("K1234567890abcdef")
    assert line == "kiotproxy://K1234567890abcdef"
    assert is_kiotproxy_line(line)
    assert is_kiotproxy_line("kiot:K1234567890abcdef")
    assert not is_kiotproxy_line("http://1.2.3.4:8080")
    assert extract_kiotproxy_key(line) == "K1234567890abcdef"
    assert mask_kiotproxy_key(line) == "K123...cdef"
    assert has_template(line) is True
    assert mask_proxy(line) == "kiotproxy://K123...cdef"

    # authMode=ip
    url_ip, raw_ip = _build_proxy_url_from_kiot_data(
        {"http": "103.21.100.55:20311", "socks5": "103.21.100.55:20311", "realIpAddress": "103.21.100.55"},
        protocol="http",
    )
    assert url_ip == "http://103.21.100.55:20311"
    assert raw_ip == "103.21.100.55:20311"

    # authMode=password inline
    url_pw, raw_pw = _build_proxy_url_from_kiot_data(
        {"http": "103.21.100.55:20311:userA:passB", "socks5": "103.21.100.55:20311:userA:passB"},
        protocol="socks5",
    )
    assert url_pw == "socks5://userA:passB@103.21.100.55:20311"
    assert raw_pw == "103.21.100.55:20311:userA:passB"

    # authMode=password via proxyUser / proxyPass fields
    url_pw2, raw_pw2 = _build_proxy_url_from_kiot_data(
        {"http": "103.21.100.55:20311", "proxyUser": "u1", "proxyPass": "p2"},
        protocol="http",
    )
    assert url_pw2 == "http://u1:p2@103.21.100.55:20311"
    assert raw_pw2 == "103.21.100.55:20311:u1:p2"


async def test_rotator_and_pool_integration() -> None:
    pool = ProxyPool()
    pool.configure(["1.1.1.1:8080"])
    assert pool.size == 1

    pool.configure_kiotproxy(["KkeyAlpha11111111", "KkeyBeta22222222"], enabled=True)
    assert pool.size == 3
    assert pool.static_entries == ["1.1.1.1:8080"]
    assert pool.entries[:2] == ["kiotproxy://KkeyAlpha11111111", "kiotproxy://KkeyBeta22222222"]

    # Disable kiotproxy -> only static entry remains active
    pool.configure_kiotproxy(None, enabled=False)
    assert pool.size == 1
    assert pool.entries == ["1.1.1.1:8080"]

    # Test KiotProxyRotator /new -> /current cooldown fallback & dead key handling
    rotator = KiotProxyRotator()
    rotator.configure(
        enabled=True,
        keys=["KkeyCooldown1111", "KkeyDead22222222"],
        region="bac",
        protocol="http",
        auth_mode="ip",
        rotation_policy="new_then_current",
        sync_pool=False,
    )

    async def fake_call_async(client, key: str, *, is_new: bool):
        if key == "KkeyCooldown1111":
            if is_new:
                # Simulate cooldown on /new
                return False, None, "Vui lòng đợi 45 giây để đổi proxy mới (code=400)", False
            # /current succeeds!
            return (
                True,
                {
                    "http": "103.21.88.99:20311",
                    "socks5": "103.21.88.99:20311",
                    "realIpAddress": "103.21.88.99",
                    "region": "bac",
                    "location": "Hanoi",
                    "ttc": 45,
                    "ttl": 1755,
                },
                "",
                False,
            )
        # Dead key
        return False, None, "Không tìm thấy key (code=40400006)", True

    with patch.object(rotator, "_call_kiot_endpoint_async", side_effect=fake_call_async):
        logs: list[str] = []
        url = await rotator.resolve_key_async("KkeyCooldown1111", log=logs.append)
        assert url == "http://103.21.88.99:20311"
        snap = rotator.status_snapshot()
        st0 = snap["states"][0]
        assert st0["status"] == "live"
        assert st0["real_ip"] == "103.21.88.99"
        assert st0["last_action"] == "current"

        # Dead key must raise KiotProxyKeyDeadError and mark status="dead"
        raised_dead = False
        try:
            await rotator.resolve_key_async("KkeyDead22222222", log=logs.append)
        except KiotProxyKeyDeadError:
            raised_dead = True
        assert raised_dead is True
        snap2 = rotator.status_snapshot()
        st1 = snap2["states"][1]
        assert st1["status"] == "dead"

        # pick_key() must now skip KkeyDead22222222 and only pick KkeyCooldown1111
        assert rotator.pick_key() == "KkeyCooldown1111"
        assert rotator.pick_key() == "KkeyCooldown1111"


def test_ui_and_live_docker_endpoints() -> None:
    html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="kiotproxy-settings-box"' in html
    assert 'id="kiotproxy-enabled-toggle"' in html
    assert 'id="kiotproxy-keys-textarea"' in html
    assert 'id="kiotproxy-btn-rotate-all"' in html
    assert 'id="kiotproxy-btn-save"' in html

    js = (ROOT / "web" / "static" / "settings_panel.js").read_text(encoding="utf-8")
    assert "/api/kiotproxy/config" in js
    assert "/api/kiotproxy/rotate" in js
    assert "/api/kiotproxy/current" in js

    headers = {
        "Content-Type": "application/json",
        "X-API-Token": "gsh-docker-desktop",
    }
    req = urllib.request.Request(
        "http://127.0.0.1:8083/api/kiotproxy/config",
        headers=headers,
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        assert resp.status == 200
        body = json.loads(resp.read().decode("utf-8"))
        assert "enabled" in body
        assert "keys" in body
        assert "states" in body
        assert "rotation_policy" in body


def main() -> None:
    test_settings_allowlist_and_validators()
    test_kiotproxy_parsing_and_proxy_format()
    asyncio.run(test_rotator_and_pool_integration())
    test_ui_and_live_docker_endpoints()
    print("ALL KIOTPROXY ROTATION TESTS PASSED (UNIT + LIVE DOCKER)")


if __name__ == "__main__":
    main()
