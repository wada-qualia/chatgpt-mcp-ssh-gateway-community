import pytest
from gateway_cli.updater import UpdateError, release_base_url, validate_artifact_entry


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://operator@releases.example.invalid/downloads", "userinfo"),
        ("https://releases.example.invalid/downloads#ignored", "fragment"),
        ("https://[invalid", "invalid"),
        ("https://releases.example.invalid:not-a-port/downloads", "invalid"),
    ],
)
def test_release_base_url_rejects_unsafe_or_malformed_urls(url: str, reason: str) -> None:
    with pytest.raises(UpdateError, match=reason):
        release_base_url(url)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://operator@releases.example.invalid/client.zip", "userinfo"),
        ("https://releases.example.invalid/client.zip#ignored", "fragment"),
        ("https://[invalid", "invalid"),
        ("https://releases.example.invalid:not-a-port/client.zip", "invalid"),
    ],
)
def test_release_artifact_rejects_unsafe_or_malformed_urls(url: str, reason: str) -> None:
    with pytest.raises(UpdateError, match=reason):
        validate_artifact_entry(
            {"url": url, "size": 128, "sha256": "a" * 64},
            name="zip",
        )


def test_release_url_validation_preserves_supported_public_and_local_endpoints() -> None:
    public_url = "https://releases.example.invalid/downloads"
    local_url = "http://127.0.0.1:8480/downloads"

    assert release_base_url(public_url) == public_url
    assert release_base_url(local_url) == local_url
    assert validate_artifact_entry(
        {
            "url": f"{public_url}/client.zip",
            "size": 128,
            "sha256": "a" * 64,
        },
        name="zip",
    )["url"] == f"{public_url}/client.zip"
