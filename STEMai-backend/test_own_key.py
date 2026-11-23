"""The person's own OpenRouter key (Settings), with OpenRouter faked:

    python test_own_key.py

- their key is tried first, and the server's keys take over when OpenRouter refuses it;
- with no key of their own and the server's keys used up, the response carries X-Needs-Key: 1.
"""
import os

os.environ["OPENROUTER_API_KEYS"] = "sk-or-server-key-aaaaaaaaaaaaaaaaaaaa"

import httpx  # noqa: E402
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import router_openrouter as ro  # noqa: E402
from app.app import OwnKey  # noqa: E402

OWN = "sk-or-v1-own-key-bbbbbbbbbbbbbbbbbbbb"
used = []
refuse = set()


async def fake_post(self, url, headers=None, json=None, **kw):
    key = headers["Authorization"].split()[1]
    used.append(key)
    req = httpx.Request("POST", url)
    if key in refuse:
        return httpx.Response(402, json={"error": {"message": "Insufficient credits"}}, request=req)
    return httpx.Response(200, json={"choices": [{"message": {"content": "hello from " + key[-4:]}}]}, request=req)

httpx.AsyncClient.post = fake_post

api = FastAPI()


@api.get("/api/ask")
async def ask():
    try:
        return {"reply": await ro.OpenRouterClient().chat("some/model", [{"role": "user", "content": "hi"}])}
    except ro.OpenRouterError as e:
        raise HTTPException(e.client_status, e.user_message)

api.add_middleware(OwnKey)
client = TestClient(api)

# No own key: the server's key answers.
r = client.get("/api/ask")
assert r.json()["reply"] == "hello from aaaa" and used == ["sk-or-server-key-aaaaaaaaaaaaaaaaaaaa"], (r.text, used)

# Own key: tried first and used.
used.clear()
r = client.get("/api/ask", cookies={"or_key": OWN})
assert r.json()["reply"] == "hello from bbbb" and used == [OWN], (r.text, used)

# Own key out of credit: the server's key takes over in the same request.
used.clear()
refuse.add(OWN)
r = client.get("/api/ask", cookies={"or_key": OWN})
assert r.json()["reply"] == "hello from aaaa" and used == [OWN, "sk-or-server-key-aaaaaaaaaaaaaaaaaaaa"], (r.text, used)
assert "x-needs-key" not in r.headers

# Something that is not an OpenRouter key is ignored.
used.clear()
r = client.get("/api/ask", cookies={"or_key": "not-a-key"})
assert used == ["sk-or-server-key-aaaaaaaaaaaaaaaaaaaa"], used

# No own key and the server's keys used up: the page is told to ask for one.
refuse.add("sk-or-server-key-aaaaaaaaaaaaaaaaaaaa")
r = client.get("/api/ask")
assert r.status_code == 402 and r.headers.get("x-needs-key") == "1", (r.status_code, dict(r.headers))
assert "Settings" in r.json()["detail"], r.text

print("own key ok")
