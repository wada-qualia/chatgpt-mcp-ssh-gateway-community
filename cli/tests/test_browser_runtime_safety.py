import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from gateway_cli.browser import BrowserError, BrowserSession, ThinClientBrowserRuntime


@pytest.mark.parametrize(
    "url",
    [
        "http://operator:password@127.0.0.1:8000",
        "http://localhost:99999",
        "http://[invalid",
        "http://localhost:8000/path#fragment",
        "https://localhost:8000/../#fragment",
    ],
)
def test_browser_url_policy_rejects_ambiguous_addresses_without_parser_errors(tmp_path: Path, url: str) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)

    assert runtime._url_allowed(url) is False


def test_browser_url_policy_accepts_bracketed_ipv6_loopback(tmp_path: Path) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)

    assert runtime._url_allowed("http://[::1]:8000/health")
    assert runtime._url_allowed("http://[::1]/health")


def test_browser_disallowed_url_does_not_echo_url_credentials(tmp_path: Path) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)
    url = "https://example.invalid/?password=not-for-logs"

    with pytest.raises(BrowserError) as exc:
        runtime._require_allowed_url(url)

    assert "not-for-logs" not in str(exc.value)


def test_browser_session_setup_failure_releases_launched_resources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)
    events: list[str] = []
    page = SimpleNamespace(on=Mock(), is_closed=Mock(return_value=False), title=AsyncMock(return_value=""), url="about:blank")
    context = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock(side_effect=lambda: events.append("context")))
    browser = SimpleNamespace(new_context=AsyncMock(return_value=context), close=AsyncMock(side_effect=lambda: events.append("browser")))
    playwright = SimpleNamespace(
        chromium=SimpleNamespace(launch=AsyncMock(return_value=browser)),
        stop=AsyncMock(side_effect=lambda: events.append("playwright")),
    )
    factory = Mock(return_value=SimpleNamespace(start=AsyncMock(return_value=playwright)))
    monkeypatch.setattr(runtime, "_import_playwright", AsyncMock(return_value=factory))

    def fail_file_directory(_session_id: str) -> Path:
        raise BrowserError("Unable to create session directory")

    monkeypatch.setattr(runtime, "_safe_file_dir", fail_file_directory)

    with pytest.raises(BrowserError, match="session directory"):
        asyncio.run(runtime._open_session({"session_id": "failure-session"}))

    assert events == ["context", "browser", "playwright"]
    assert runtime.sessions == {}


def test_browser_session_context_failure_closes_browser_and_playwright(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)
    events: list[str] = []
    browser = SimpleNamespace(
        new_context=AsyncMock(side_effect=RuntimeError("Context creation failed")),
        close=AsyncMock(side_effect=lambda: events.append("browser")),
    )
    playwright = SimpleNamespace(
        chromium=SimpleNamespace(launch=AsyncMock(return_value=browser)),
        stop=AsyncMock(side_effect=lambda: events.append("playwright")),
    )
    factory = Mock(return_value=SimpleNamespace(start=AsyncMock(return_value=playwright)))
    monkeypatch.setattr(runtime, "_import_playwright", AsyncMock(return_value=factory))

    with pytest.raises(RuntimeError, match="Context creation failed"):
        asyncio.run(runtime._open_session({"session_id": "context-failure-session"}))

    assert events == ["browser", "playwright"]
    assert runtime.sessions == {}


def test_browser_close_all_releases_other_sessions_when_one_context_fails(tmp_path: Path) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)
    events: list[str] = []

    def make_session(session_id: str, *, fail_context: bool = False) -> BrowserSession:
        async def close_context() -> None:
            events.append(f"{session_id}:context")
            if fail_context:
                raise RuntimeError("context unavailable")

        async def close_browser() -> None:
            events.append(f"{session_id}:browser")

        async def stop_playwright() -> None:
            events.append(f"{session_id}:playwright")

        return BrowserSession(
            session_id=session_id,
            playwright=SimpleNamespace(stop=stop_playwright),
            browser=SimpleNamespace(close=close_browser),
            context=SimpleNamespace(close=close_context),
            page=SimpleNamespace(),
            file_dir=tmp_path,
            browser_name="chromium",
            viewport={"width": 1440, "height": 900},
        )

    runtime.sessions["one"] = make_session("one", fail_context=True)
    runtime.sessions["two"] = make_session("two")

    with pytest.raises(BrowserError, match="cleanup"):
        asyncio.run(runtime.close_all())

    assert events == [
        "one:context",
        "one:browser",
        "one:playwright",
        "two:context",
        "two:browser",
        "two:playwright",
    ]
    assert runtime.sessions == {}


def test_browser_request_diagnostics_redact_url_credentials_and_query_secrets(tmp_path: Path) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)
    session = BrowserSession(
        session_id="network-logs",
        playwright=SimpleNamespace(),
        browser=SimpleNamespace(),
        context=SimpleNamespace(),
        page=SimpleNamespace(),
        file_dir=tmp_path,
        browser_name="chromium",
        viewport={"width": 1440, "height": 900},
    )
    url = "https://operator:private-password@api.example.invalid:8443/v1/items?access_token=private-token#private-fragment"
    runtime._record_request_failed(session, SimpleNamespace(url=url, method="GET", failure={"errorText": "connection reset"}))
    runtime._record_response(session, SimpleNamespace(url=url, status=403, status_text="Forbidden"))

    assert len(session.network) == 2
    assert [entry["url"] for entry in session.network] == [
        "https://api.example.invalid:8443/v1/items",
        "https://api.example.invalid:8443/v1/items",
    ]
    serialized = str(session.network)
    for secret in ("private-password", "private-token", "private-fragment"):
        assert secret not in serialized


def test_browser_request_diagnostics_fail_closed_for_malformed_url(tmp_path: Path) -> None:
    runtime = ThinClientBrowserRuntime(tmp_path)
    session = BrowserSession(
        session_id="network-logs",
        playwright=SimpleNamespace(),
        browser=SimpleNamespace(),
        context=SimpleNamespace(),
        page=SimpleNamespace(),
        file_dir=tmp_path,
        browser_name="chromium",
        viewport={"width": 1440, "height": 900},
    )
    runtime._record_response(session, SimpleNamespace(url="https://[invalid?access_token=secret", status=500, status_text="Failure"))

    assert session.network[0]["url"] == "<invalid URL>"
