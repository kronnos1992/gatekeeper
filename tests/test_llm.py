import asyncio
from types import SimpleNamespace

from app.Models.config import _load_dotenv, load_env
from app.Services.llm import LLMClient, _parse_json_content


def test_parse_json_content_variants():
    assert _parse_json_content('{"a": 1}') == {"a": 1}
    assert _parse_json_content('```json\n{"a": 2}\n```') == {"a": 2}
    assert _parse_json_content('Resposta: {"a": 3} assim.') == {"a": 3}
    assert _parse_json_content('{"action": {"type": "click", "ref": "e1"}} {"action": {"type": "done"}}') == {
        "action": {"type": "click", "ref": "e1"}
    }


def test_gemini_env_defaults(monkeypatch):
    for key in (
        "GATEKEEPER_LLM_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "GATEKEEPER_LLM_BASE_URL",
        "GATEKEEPER_LLM_MODEL",
        "GATEKEEPER_LLM_PROVIDERS",
        "GATEKEEPER_LLM_API_KEYS",
        "GATEKEEPER_LLM_MODELS",
        "GATEKEEPER_LLM_BASE_URLS",
        "GATEKEEPER_LLM_FALLBACK_MODEL",
        "GATEKEEPER_LLM_FALLBACK_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("app.Models.config._load_dotenv", lambda _root: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test-placeholder-key")
    env = load_env()
    assert env.llm_api_key == "test-placeholder-key"
    assert env.llm_base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert env.llm_model == "gemini-3.5-flash-lite"


def test_dotenv_does_not_override_environment(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("GK_TEST_A=from_file\nGK_TEST_B=from_file\n", encoding="utf-8")
    monkeypatch.setenv("GK_TEST_A", "from_env")
    monkeypatch.delenv("GK_TEST_B", raising=False)
    _load_dotenv(tmp_path)
    assert "from_env" == __import__("os").environ["GK_TEST_A"]
    assert "from_file" == __import__("os").environ["GK_TEST_B"]
    monkeypatch.delenv("GK_TEST_B", raising=False)


def test_gemini_payload_omits_json_object_response_format():
    captured: list[dict] = []

    async def fake_post(url: str, json: dict):
        captured.append(json)
        return SimpleNamespace(
            status_code=200,
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": '{"verdict": "PASS"}'}}]},
        )

    client = LLMClient(
        "placeholder",
        "gemini-3.5-flash-lite",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    )
    client._client.post = fake_post  # type: ignore[method-assign]
    data = asyncio.run(client._complete_json("sys", "usr", attempts=1))
    assert data == {"verdict": "PASS"}
    assert "response_format" not in captured[0]


def test_gemini_key_not_sent_to_openai_when_both_keys_present(monkeypatch):
    for key in (
        "GATEKEEPER_LLM_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "GATEKEEPER_LLM_BASE_URL",
        "GATEKEEPER_LLM_MODEL",
        "GATEKEEPER_LLM_PROVIDERS",
        "GATEKEEPER_LLM_API_KEYS",
        "GATEKEEPER_LLM_MODELS",
        "GATEKEEPER_LLM_BASE_URLS",
        "GATEKEEPER_LLM_FALLBACK_MODEL",
        "GATEKEEPER_LLM_FALLBACK_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("app.Models.config._load_dotenv", lambda _root: None)
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.setenv("OPENAI_API_KEY", "oai-key")
    env = load_env()
    assert env.llm_api_key == "gem-key"
    assert "generativelanguage.googleapis.com" in env.llm_base_url
    # quando ambas existem e são distintas, OpenAI entra como fallback (não como primário)
    assert len(env.llm_providers) == 2
    assert env.llm_providers[0].base_url == env.llm_base_url
    assert "api.openai.com" in env.llm_providers[1].base_url


def test_llm_does_not_retry_permanent_401():
    calls = 0

    async def fake_post(url: str, json: dict):
        nonlocal calls
        calls += 1
        return SimpleNamespace(status_code=401, headers={})

    client = LLMClient("bad-key", "gpt-4o-mini", "https://api.openai.com/v1")
    client._client.post = fake_post  # type: ignore[method-assign]
    data = asyncio.run(client._complete_json("sys", "usr", attempts=3))
    assert data is None
    assert calls == 1
    assert "401" in client.last_error


def test_llm_deduplicates_identical_ids_in_same_chunk():
    async def fake_post(url: str, json: dict):
        payload = (
            '{"cases": ['
            '{"id": "TC-1", "title": "A"},'
            '{"id": "TC-1", "title": "B"},'
            '{"id": "TC-1", "title": "C"}'
            ']}'
        )
        return SimpleNamespace(
            status_code=200,
            headers={},
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": payload}}]},
        )

    client = LLMClient("k", "gpt-4o-mini", "https://api.openai.com/v1")
    client._client.post = fake_post  # type: ignore[method-assign]
    cases = asyncio.run(client.extract_test_cases("doc"))
    assert cases is not None
    assert len({c.id for c in cases}) == 3


def test_llm_deduplicates_similar_cases_across_chunks():
    from app.Services.llm import _is_duplicate_case, _retry_delay
    from app.Models.domain import TestCase

    c1 = TestCase(id="TC-1", title="Consultar dívidas e valores vencidos", route_hint="/financeiro/dividas")
    c2 = TestCase(id="TC-2", title="Consultar dívidas e valores vencidos por educando", route_hint="/financeiro/dividas")
    c3 = TestCase(id="TC-3", title="Registar nova viatura", route_hint="/veiculos/lista")
    assert _is_duplicate_case(c2, [c1]) is True
    assert _is_duplicate_case(c3, [c1]) is False

    resp_429 = SimpleNamespace(status_code=429, headers={})
    assert _retry_delay(resp_429, 0) >= 5.0
    assert _retry_delay(SimpleNamespace(status_code=429, headers={"Retry-After": "18"}), 0) == 18.0


def test_gemini_rotates_model_automatically_on_429():
    tried: list[str] = []

    async def fake_post(url: str, json: dict):
        tried.append(json["model"])
        if json["model"] == "gemini-3.5-flash-lite":
            return SimpleNamespace(status_code=429, headers={})
        return SimpleNamespace(
            status_code=200,
            headers={},
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": '{"ok": true}'}}]},
        )

    client = LLMClient(
        "k",
        "gemini-3.5-flash-lite",
        "https://generativelanguage.googleapis.com/v1beta/openai",
    )
    client._client.post = fake_post  # type: ignore[method-assign]
    data = asyncio.run(client._complete_json("sys", "usr", attempts=4))
    assert data == {"ok": True}
    assert tried == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert client.model == "gemini-3.1-flash-lite"

    # Simulate cooldown expiry on gemini-3.5-flash-lite so rotation can recover after 1-min RPM limit
    client._cooldown_until["gemini-3.5-flash-lite"] = 0.0
    assert client._next_gemini_model(429) == "gemini-3.5-flash-lite"

def test_llm_falls_back_to_next_provider_on_quota():
    calls: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, base_url):
            self.base_url = base_url

        async def post(self, url: str, json: dict):
            calls.append((self.base_url, json["model"]))
            if "generativelanguage.googleapis.com" in self.base_url:
                return SimpleNamespace(status_code=429, headers={})
            return SimpleNamespace(
                status_code=200,
                headers={},
                raise_for_status=lambda: None,
                json=lambda: {"choices": [{"message": {"content": '{"ok": true}'}}]},
            )

        async def aclose(self):
            return None

    client = LLMClient(
        providers=[
            {"api_key": "gem", "model": "gemini-3.5-flash-lite", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai"},
            {"api_key": "oai", "model": "gpt-4o-mini", "base_url": "https://api.openai.com/v1"},
        ]
    )
    # swap real httpx clients for fakes
    for p in client._providers:
        p["client"] = FakeClient(p["base_url"])

    data = asyncio.run(client._complete_json("sys", "usr", attempts=4))
    assert data == {"ok": True}
    assert ("https://api.openai.com/v1", "gpt-4o-mini") in calls
    assert any("generativelanguage.googleapis.com" in b for b, _ in calls)
