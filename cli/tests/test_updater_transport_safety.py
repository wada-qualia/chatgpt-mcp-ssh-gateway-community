import hashlib
import io
from pathlib import Path
from typing import Self
from urllib.error import URLError
from urllib.request import Request

import pytest
from gateway_cli import updater


class TrackingResponse:
    def __init__(self, payload: bytes) -> None:
        self._buffer = io.BytesIO(payload)
        self.read_sizes: list[int] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        self._buffer.close()

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self._buffer.read(size)


class FakeOpener:
    def __init__(self, response: TrackingResponse | None = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls = 0

    def open(self, _request: object, *, timeout: float) -> TrackingResponse:
        self.calls += 1
        if self.error:
            raise self.error
        assert self.response is not None
        return self.response


def install_fake_transport(monkeypatch: pytest.MonkeyPatch, response: TrackingResponse | None = None, error: Exception | None = None) -> FakeOpener:
    fake = FakeOpener(response=response, error=error)
    monkeypatch.setattr(updater, "urlopen", lambda request, timeout: fake.open(request, timeout=timeout), raising=False)
    monkeypatch.setattr(updater, "build_opener", lambda *_handlers: fake, raising=False)
    return fake


def test_manifest_download_rejects_excess_response_without_unbounded_read(monkeypatch: pytest.MonkeyPatch) -> None:
    response = TrackingResponse(b"f" * 128)
    install_fake_transport(monkeypatch, response)

    with pytest.raises(updater.UpdateError, match="limit"):
        updater.fetch_bytes("https://releases.example.invalid/release-manifest.json", max_bytes=64)

    assert response.read_sizes
    assert all(0 < value <= 65536 for value in response.read_sizes)


def test_manifest_download_streams_a_bounded_valid_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"release-manifest-test"
    response = TrackingResponse(payload)
    install_fake_transport(monkeypatch, response)

    assert updater.fetch_bytes("https://releases.example.invalid/release-manifest.json", max_bytes=1024) == payload
    assert all(0 < value <= 65536 for value in response.read_sizes)


def test_transport_failure_does_not_leak_signed_url_query(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_transport(monkeypatch, error=URLError("request failed"))
    url = "https://releases.example.invalid/object?private_access_token=do-not-log"

    with pytest.raises(updater.UpdateError) as exc:
        updater.fetch_bytes(url)

    assert "do-not-log" not in str(exc.value)


def test_artifact_download_streams_and_checks_digest_before_atomic_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"release-archive" * 11000
    response = TrackingResponse(payload)
    install_fake_transport(monkeypatch, response)
    destination = tmp_path / "client.tar.gz"
    destination.write_bytes(b"old verified data")

    updater.download_artifact(
        {"url": "https://releases.example.invalid/client.tar.gz", "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()},
        destination,
    )

    assert destination.read_bytes() == payload
    assert len(response.read_sizes) > 1
    assert all(0 < value <= 65536 for value in response.read_sizes)
    assert {path.name for path in tmp_path.iterdir()} == {"client.tar.gz"}


def test_artifact_digest_failure_preserves_previous_data_and_cleans_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    response = TrackingResponse(b"downloaded-data")
    install_fake_transport(monkeypatch, response)
    destination = tmp_path / "client.zip"
    destination.write_bytes(b"previous verified bundle")

    with pytest.raises(updater.UpdateError, match="SHA-256"):
        updater.download_artifact(
            {"url": "https://releases.example.invalid/client.zip", "size": 15, "sha256": "0" * 64},
            destination,
        )

    assert destination.read_bytes() == b"previous verified bundle"
    assert {path.name for path in tmp_path.iterdir()} == {"client.zip"}


def test_artifact_rejects_excess_signed_size_before_network_or_disk_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = install_fake_transport(monkeypatch, TrackingResponse(b""))
    destination = tmp_path / "unsafe.tar.gz"
    max_size = getattr(updater, "MAX_ARTIFACT_BYTES", 512 * 1024 * 1024)

    with pytest.raises(updater.UpdateError, match="size limit"):
        updater.download_artifact(
            {"url": "https://releases.example.invalid/unsafe.tar.gz", "size": max_size + 1, "sha256": "a" * 64},
            destination,
        )

    assert fake.calls == 0
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("http://127.0.0.1:8888/internal", "HTTPS"),
        ("https://user:pass@cdn.example.invalid/archive", "userinfo"),
        ("https://cdn.example.invalid/archive#secret", "fragment"),
        ("https://cdn.example.invalid:notaport/archive", "invalid"),
    ],
)
def test_signed_release_redirect_policy_rejects_unsafe_targets(target: str, error: str) -> None:
    handler = updater.SafeReleaseRedirectHandler()
    request = Request("https://releases.example.invalid/release-manifest.json")

    with pytest.raises(updater.UpdateError, match=error):
        handler.redirect_request(request, None, 302, "Found", {}, target)


def test_signed_release_redirect_preserves_https_delivery() -> None:
    handler = updater.SafeReleaseRedirectHandler()
    request = Request("https://releases.example.invalid/release-manifest.json")

    redirected = handler.redirect_request(request, None, 302, "Found", {}, "https://cdn.example.invalid/archive.zip")

    assert redirected.full_url == "https://cdn.example.invalid/archive.zip"


@pytest.mark.parametrize(
    "target",
    [
        "https://127.0.0.1:8443/internal",
        "https://10.24.3.9/admin",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]:8443/internal",
        "https://localhost:8443/admin",
    ],
)
def test_public_signed_release_cannot_redirect_to_private_or_local_endpoints(target: str) -> None:
    handler = updater.SafeReleaseRedirectHandler()
    request = Request("https://releases.example.invalid/release-manifest.json")

    with pytest.raises(updater.UpdateError, match="private|local"):
        handler.redirect_request(request, None, 302, "Found", {}, target)


def test_release_fetch_applies_independent_manifest_and_signature_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[tuple[str, int]] = []

    def fake_fetch(url: str, *, max_bytes: int) -> bytes:
        limits.append((url, max_bytes))
        return b"{}" if url.endswith(".json") else b"signature"

    monkeypatch.setattr(updater, "fetch_bytes", fake_fetch)
    monkeypatch.setattr(updater, "verify_release_manifest", lambda *_args: None)
    monkeypatch.setattr(updater, "parse_release_manifest", lambda _bytes: {"version": "1.0.0"})

    release = updater.fetch_verified_release("https://releases.example.invalid/downloads")

    assert release["version"] == "1.0.0"
    assert limits == [
        ("https://releases.example.invalid/downloads/release-manifest.json", updater.MAX_MANIFEST_BYTES),
        ("https://releases.example.invalid/downloads/release-manifest.json.sig", updater.MAX_SIGNATURE_BYTES),
    ]
