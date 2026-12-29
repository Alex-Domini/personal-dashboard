from email.message import Message
from io import BytesIO
from urllib.request import BaseHandler, OpenerDirector, Request, build_opener
from urllib.response import addinfourl

import pytest

from scripts import build_frontend

RELEASE_URL = "https://github.com/tailwindlabs/tailwindcss/releases/download/v4.1.18/asset"
CDN_URL = "https://release-assets.githubusercontent.com:443/asset?download=1"
BLOCKED_URLS = (
    "http://github.com/asset",
    "ftp://github.com/asset",
    "https://github.com.example.invalid/asset",
    "https://other.githubusercontent.com/asset",
    "https://github.com:8443/asset",
    "https://user@github.com/asset",
)


def stub_download(
    monkeypatch: pytest.MonkeyPatch, redirects: dict[str, str]
) -> list[str]:
    requested: list[str] = []

    class StubTransport(BaseHandler):
        def default_open(self, request: Request) -> addinfourl:
            requested.append(request.full_url)
            headers = Message()
            if request.full_url in redirects:
                headers["Location"] = redirects[request.full_url]
                response = addinfourl(BytesIO(), headers, request.full_url, 302)
                response.msg = "Found"
            else:
                response = addinfourl(BytesIO(b"asset"), headers, request.full_url, 200)
                response.msg = "OK"
            return response

    def offline_opener(*handlers: BaseHandler) -> OpenerDirector:
        return build_opener(*handlers, StubTransport())

    monkeypatch.setattr(build_frontend, "build_opener", offline_opener)
    return requested


def test_follows_relative_redirect_and_github_release_cdn(monkeypatch: pytest.MonkeyPatch) -> None:
    next_path = "/next"
    next_url = f"https://github.com{next_path}"
    requested = stub_download(monkeypatch, {RELEASE_URL: next_path, next_url: CDN_URL})

    with build_frontend.open_release(RELEASE_URL) as response:
        assert response.read() == b"asset"

    assert requested == [RELEASE_URL, next_url, CDN_URL]


@pytest.mark.parametrize("url", BLOCKED_URLS)
def test_rejects_initial_url_before_transport(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    requested = stub_download(monkeypatch, {})

    with pytest.raises(ValueError, match="Tailwind download URL is not allowed"):
        build_frontend.open_release(url)

    assert requested == []


@pytest.mark.parametrize("url", BLOCKED_URLS)
def test_rejects_later_redirect_before_transport(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    requested = stub_download(monkeypatch, {RELEASE_URL: CDN_URL, CDN_URL: url})

    with pytest.raises(ValueError, match="Tailwind download URL is not allowed"):
        build_frontend.open_release(RELEASE_URL)

    assert requested == [RELEASE_URL, CDN_URL]
