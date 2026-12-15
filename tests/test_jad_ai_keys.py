"""JAD AI runs on DeepSeek alone and copes with a good, bad or missing key."""

import httpx
import pytest

from app.core.config import Settings, settings
from app.modules.jad_ai import llm

ANSWER = b'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


@pytest.fixture
def deepseek(monkeypatch):
    """Stands in for DeepSeek: set ["status"], read ["requests"]."""
    state = {"status": 200, "requests": []}

    def handle(request):
        state["requests"].append(request)
        return httpx.Response(state["status"], content=ANSWER if state["status"] == 200 else b"refused")

    real = httpx.AsyncClient
    monkeypatch.setattr(llm.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(settings, "jad_ai_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "a-key")
    monkeypatch.setattr(llm, "_refused_until", 0.0)
    return state


async def ask() -> str:
    return "".join([t async for t in llm.stream_chat([{"role": "user", "content": "Hi"}], llm.StreamResult())])


@pytest.mark.asyncio
@pytest.mark.parametrize("openai_key", ["", "any-openai-key"])
async def test_valid_key_answers_through_deepseek_only(deepseek, monkeypatch, openai_key):
    monkeypatch.setattr(settings, "openai_api_key", openai_key)
    assert llm.is_available()
    assert await ask() == "Hello"
    assert llm.is_available()
    assert [r.url.host for r in deepseek["requests"]] == ["api.deepseek.com"]


@pytest.mark.parametrize("value", ["", "   ", '""', "your-deepseek-api-key"])
def test_missing_key_hides_jad(deepseek, monkeypatch, value):
    cleaned = Settings(deepseek_api_key=value).deepseek_api_key
    assert cleaned == ""
    monkeypatch.setattr(settings, "deepseek_api_key", cleaned)
    assert not llm.is_available()


def test_stray_spaces_and_quotes_around_a_key_are_ignored():
    made = Settings(deepseek_api_key=' "real-key"\n')
    assert made.deepseek_api_key == "real-key"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 402, 403])
async def test_refused_key_hides_jad_then_tries_again(deepseek, monkeypatch, status):
    deepseek["status"] = status
    with pytest.raises(RuntimeError):
        await ask()
    assert not llm.is_available()
    now = llm.time.monotonic()
    monkeypatch.setattr(llm.time, "monotonic", lambda: now + llm.REFUSED_PAUSE_SECONDS + 1)
    assert llm.is_available()


@pytest.mark.asyncio
async def test_an_outage_does_not_hide_jad(deepseek):
    deepseek["status"] = 503
    with pytest.raises(RuntimeError):
        await ask()
    assert llm.is_available()
