"""Smoke check for MultiloginSDK proxies.generate (mock transport, no network)."""

import httpx

from multilogin_sdk import MultiloginClient
from multilogin_sdk.models.proxies import ProxyGenerateRequest

seen: list[httpx.Request] = []


def handler(req: httpx.Request) -> httpx.Response:
    seen.append(req)
    return httpx.Response(
        200,
        json={
            "status": {"http_code": 200, "error_code": "", "message": ""},
            "data": {"connection_urls": ["h.example:1:user:secretpw"]},
        },
    )


session = httpx.Client(transport=httpx.MockTransport(handler))
client = MultiloginClient("tok", sessions={"cloud": session})
resp = client.proxies.generate(
    ProxyGenerateRequest(
        country="US", protocol="http", session_type="sticky", count=2
    )
)
q = dict(seen[0].url.params)
assert seen[0].url.path == "/proxynm/connection_url", seen[0].url
assert q == {
    "country": "US",
    "protocol": "http",
    "session_type": "sticky",
    "count": "2",
}, q
assert resp.data.connection_urls[0] == "h.example:1:user:secretpw"
assert "secretpw" not in repr(resp) and "user" not in repr(resp), repr(resp)
print("OK", repr(resp.data))
