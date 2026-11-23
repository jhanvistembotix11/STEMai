"""Self-check for the model fallback chain: python test_llm_fallback.py"""
import asyncio

import app.router_openrouter as ro
from app import model_pool
from app.router_openrouter import OpenRouterClient, OpenRouterError

import os
os.environ["OPENROUTER_API_KEYS"] = "key-a,key-b"

# Every check below is about the fallback *order*, so the live catalogue is
# stubbed out — these must pass with no network.
model_pool._fetched_at = ro.time.time()
model_pool._catalogue = {False: [], True: []}
model_pool._SEED = []   # openrouter/free is the real last resort; not part of these checks


def run(models, script, budget=45.0):
    """script: {model: status or 'ok'} — replays one outcome per model."""
    model_pool._stats.clear()
    ro.LLM_BUDGET_SECONDS = budget
    calls = []
    client = OpenRouterClient()

    async def fake_chat(model, messages, temperature=0.4, max_tokens=900, response_format=None):
        calls.append(model)
        outcome = script.get(model, 502)
        if outcome == "ok":
            return f"hello from {model}"
        if outcome in (402, 429):
            model_pool.record_fail(model, outcome)
        raise OpenRouterError(outcome, f"boom {outcome}", model)

    client.chat = fake_chat
    try:
        content, used = asyncio.run(
            client.chat_with_fallback(models=models, messages=[], temperature=0.4)
        )
        return calls, content, used, None
    except OpenRouterError as e:
        return calls, None, None, e


A, B, C = "primary", "second", "free:free"

# 402 on the primary falls through to the next model, no retry on the dead one.
calls, content, used, err = run([A, B, C], {A: 402, B: "ok"})
assert err is None and used == B, (calls, err)
assert calls == [A, B], calls

# 429 gets one retry on the same model, then moves on.
calls, content, used, err = run([A, B], {A: 429, B: "ok"})
assert calls == [A, A, B], calls
assert used == B

# A rejected key: with a live key left in the pool we move on; once the whole
# pool is rejected we stop rather than burning every model on a dead key.
ro._key_rested.clear()
calls, content, used, err = run([A, B, C], {A: 401, B: "ok"})
assert used == B, (calls, err)
for k in ro._keys():
    ro._rest_key(k, 401)
calls, content, used, err = run([A, B, C], {A: 401})
assert isinstance(err, OpenRouterError) and err.status == 401, err
assert err.client_status == 502, "401 must not log the user out of the app"
ro._key_rested.clear()

# All models dead → the most informative error wins. A 404 from a retired
# fallback slug must not mask the 402 that actually blocked the real model.
calls, content, used, err = run([A, B], {A: 402, B: 404})
assert err.status == 402, err.status
assert "credits" in err.user_message or "budget" in err.user_message, err.user_message

# But a lone 404 still reports as a bad model slug.
calls, content, used, err = run([A, B], {A: 404, B: 404})
assert err.status == 404 and "CHAT_MODEL" in err.user_message, err.user_message

# A later real failure still supersedes an earlier one.
calls, content, used, err = run([A, B], {A: 404, B: 402})
assert err.status == 402, err.status

# A model in cooldown is skipped on the next request.
model_pool._stats.clear()
model_pool.record_fail(A, 402)
client = OpenRouterClient()
seen = []

async def only_b(model, messages, **kw):
    seen.append(model)
    return "ok"

client.chat = only_b
asyncio.run(client.chat_with_fallback(models=[A, B], messages=[]))
assert seen == [B], seen

# Every candidate cooling down → still try rather than fail outright.
model_pool.record_fail(B, 402)
seen.clear()
client.chat = only_b
asyncio.run(client.chat_with_fallback(models=[A, B], messages=[]))
assert seen == [A], seen

# No pins + an empty live pool is the only way to have nothing to call.
try:
    asyncio.run(OpenRouterClient().chat_with_fallback(models=[], messages=[]))
    raise SystemExit("expected OpenRouterError")
except OpenRouterError as e:
    assert "no models available" in str(e), e

# With no pins, the live pool supplies the candidates on its own.
model_pool._stats.clear()
model_pool._catalogue = {False: ["pool-a", "pool-b"], True: ["pool-vision"]}
seen.clear()
client.chat = only_b
asyncio.run(client.chat_with_fallback(models=[], messages=[]))
assert seen == ["pool-a"], seen

# An image in the messages picks the vision pool without the caller saying so.
seen.clear()
client.chat = only_b
asyncio.run(client.chat_with_fallback(models=[], messages=[
    {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:..."}}]}
]))
assert seen == ["pool-vision"], seen

# A measured-fast model outranks a slow one on the next request.
model_pool.record_ok("pool-b", 0.2)
model_pool.record_ok("pool-a", 20.0)
assert asyncio.run(model_pool.candidates())[0] == "pool-b"
model_pool._catalogue = {False: [], True: []}

print("all fallback checks passed")

# Cooldown length depends on why the model failed: a rate limit clears in a
# minute, an exhausted budget or a retired slug is sidelined far longer.
model_pool._stats.clear()
now = model_pool.time.time()
model_pool.record_fail("rl", 429)
model_pool.record_fail("broke", 402)
model_pool.record_fail("gone", 404)
model_pool.record_fail("fine", 500)
assert 30 < model_pool._stats["rl"]["until"] - now <= 61
assert model_pool._stats["broke"]["until"] - now > 600
assert model_pool._stats["gone"]["until"] - now > 3000
assert not model_pool.cooling_down("fine")

# A sane Retry-After wins; a junk one falls back to the default.
model_pool._stats.clear()
model_pool.record_fail("rl", 429, "12")
assert 10 < model_pool._stats["rl"]["until"] - model_pool.time.time() <= 13
model_pool._stats.clear()
model_pool.record_fail("rl", 429, "Tue, 01 Sep 2026 06:00:00 GMT")
assert 55 < model_pool._stats["rl"]["until"] - model_pool.time.time() <= 61

# The catalogue filter keeps chat models and drops music/guardrail ones.
def _m(mid, ins=("text",), outs=("text",), ctx=32000, free=True):
    return {"id": mid, "context_length": ctx,
            "architecture": {"input_modalities": list(ins), "output_modalities": list(outs)},
            "pricing": {"prompt": "0" if free else "1", "completion": "0" if free else "1"},
            "supported_parameters": ["max_tokens", "temperature"]}

assert model_pool._usable(_m("a/b:free"), vision=False)
assert not model_pool._usable(_m("a/b:free"), vision=True)          # no image input
assert model_pool._usable(_m("a/vl:free", ins=("text", "image")), vision=True)
assert not model_pool._usable(_m("google/lyria-3", outs=("audio",)), vision=False)
assert not model_pool._usable(_m("nvidia/content-safety:free"), vision=False)
assert not model_pool._usable(_m("a/tiny:free", ctx=4096), vision=False)
assert not model_pool._usable(_m("openai/gpt-4o-mini", free=False), vision=False)

# The key pool spreads requests instead of hammering one key's quota.
ro._key_rested.clear()
assert ro.key_pool_status() == {"configured": 2, "available": 2}
picked = {OpenRouterClient()._key() for _ in range(40)}
assert picked == {"key-a", "key-b"}, picked

# A provider-side 429 is the model's problem, not the key's — the key stays in
# the pool (the model cooldown already handles it).
ro._rest_key("key-a", 429, '{"error":{"metadata":{"provider_name":"Novita"}}}')
assert ro.key_pool_status()["available"] == 2

# A key that hit its own rate limit is rested; the other one serves every request.
ro._rest_key("key-a", 429)
assert ro.key_pool_status()["available"] == 1
assert {OpenRouterClient()._key() for _ in range(20)} == {"key-b"}

# Both rested → still try one rather than refusing; the cap may have lifted.
ro._rest_key("key-b", 429)
assert OpenRouterClient()._key() in ("key-a", "key-b")
ro._key_rested.clear()

# No keys at all is a config error the operator can act on.
os.environ["OPENROUTER_API_KEYS"] = ""
try:
    OpenRouterClient()._key()
    raise SystemExit("expected OpenRouterError")
except OpenRouterError as e:
    assert e.status == 401 and "OPENROUTER_API_KEYS" in e.user_message, e
os.environ["OPENROUTER_API_KEYS"] = "key-a,key-b"

# A benchmarked model outranks an unbenchmarked one before we have measured
# anything ourselves; our own measurement then overrides the benchmark.
model_pool._stats.clear()
model_pool._prior.clear()
model_pool._catalogue = {False: ["slow", "fast"], True: []}
model_pool._prior.update({"fast": 0.7, "slow": 9.0})
assert asyncio.run(model_pool.candidates()) == ["fast", "slow"]
# Our own calls override the benchmark, but gradually: one lucky sample does
# not beat a published median, a consistent run of them does.
model_pool.record_ok("slow", 0.1)
assert asyncio.run(model_pool.candidates()) == ["fast", "slow"]
for _ in range(10):
    model_pool.record_ok("slow", 0.1)
assert asyncio.run(model_pool.candidates())[0] == "slow"
model_pool._prior.clear()
model_pool._catalogue = {False: [], True: []}

print("pool checks passed")
