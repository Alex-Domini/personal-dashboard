import asyncio
import socket
import sys
import threading
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.clients import rss
from app.core.config import Settings
from app.main import create_app
from app.services.news import load_feed

TARGET = (socket.AF_INET, ("93.184.216.34", 443))


def feed_payload(items: str) -> bytes:
    return f"<rss><channel>{items}</channel></rss>".encode()


def test_rss_validates_links_and_deduplicates() -> None:
    def item(url: str, title: str = "A &lt;b&gt;real&lt;/b&gt; headline") -> str:
        return (
            f"<item><title>{title}</title><link>{url}</link>"
            "<pubDate>Thu, 12 Nov 2026 08:12:01 GMT</pubDate></item>"
        )

    result = rss.parse_feed(
        rss.FEEDS[0],
        feed_payload(
            item("https://www.nasa.gov/story?utm_source=feed#part")
            + item("/story")
            + item("https://www.nasa.gov@localhost/story")
            + item("https://example.com/story")
            + item("javascript:alert(1)")
        ),
    )
    assert len(result) == 1
    assert result[0].title == "A real headline"
    assert result[0].url.endswith("?utm_source=feed#part")
    assert result[0].canonical_url == "https://www.nasa.gov/story"


def test_canonical_link_preserves_functional_query_and_strips_tracking() -> None:
    original, canonical = rss.article_link(
        rss.FEEDS[0], "/story?view&query=x%20y&%75tm_source=rss#part"
    )
    assert original.endswith("?view&query=x%20y&%75tm_source=rss#part")
    assert canonical == "https://www.nasa.gov/story?view&query=x%20y"


@pytest.mark.parametrize("payload", [
    b'<?xml version="1.0" encoding="unknown-test-encoding"?><rss><channel /></rss>',
    b'<!DOCTYPE rss [<!ENTITY x "text">]><rss><channel>&x;</channel></rss>',
    b'<rss><channel>' + b'<x>' * 40 + b'</x>' * 40 + b'</channel></rss>',
    b'<html>not RSS</html>',
    b' ' * (rss.MAX_BYTES + 1),
])
def test_unsafe_or_oversized_xml_is_rejected(payload: bytes) -> None:
    with pytest.raises(rss.FeedUnavailable):
        rss.parse_feed(rss.FEEDS[0], payload)


@pytest.mark.parametrize("family,address", [
    (socket.AF_INET, "127.0.0.1"),
    (socket.AF_INET, "10.0.0.1"),
    (socket.AF_INET, "169.254.169.254"),
    (socket.AF_INET, "224.0.0.1"),
    (socket.AF_INET6, "::ffff:127.0.0.1"),
    (socket.AF_INET6, "fec0::12"),
    (socket.AF_INET6, "64:ff9b::7f00:1"),
])
def test_non_public_dns_answers_are_rejected(
    family: int, address: str
) -> None:
    with pytest.raises(rss.FeedUnavailable):
        rss.public_address([[socket.AF_INET, "93.184.216.34"], [family, address]])


def test_https_uses_validated_ip_and_original_tls_name(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve_again = MagicMock(side_effect=AssertionError("Unexpected DNS lookup during connect"))
    monkeypatch.setattr(socket, "getaddrinfo", resolve_again)
    raw = MagicMock()
    raw.__enter__.return_value = raw
    monkeypatch.setattr(socket, "socket", MagicMock(return_value=raw))
    target = rss.public_address([[socket.AF_INET, "93.184.216.34"]])
    transport = rss.PinnedHTTPS("www.nasa.gov", time.monotonic() + 5, target, rss.FetchOperation())
    assert transport.tls_context.check_hostname
    assert transport.tls_context.verify_mode == rss.ssl.CERT_REQUIRED
    secure = MagicMock()
    wrap = MagicMock(return_value=secure)
    monkeypatch.setattr(transport.tls_context, "wrap_socket", wrap)
    try:
        transport.connect()
        resolve_again.assert_not_called()
        raw.connect.assert_called_once_with(("93.184.216.34", 443))
        wrap.assert_called_once_with(raw, server_hostname="www.nasa.gov", do_handshake_on_connect=False)
        secure.do_handshake.assert_called_once()
    finally:
        transport.close()
        if transport.connection_timer:
            transport.connection_timer.cancel()


@pytest.mark.parametrize("status, encoding, length", [
    (302, "identity", None),
    (200, "gzip", None),
    (200, "identity", str(rss.MAX_BYTES + 1)),
])
def test_download_rejects_redirects_and_unsupported_sizes(
    monkeypatch: pytest.MonkeyPatch, status: int, encoding: str, length: str | None
) -> None:
    client = MagicMock()
    response = client.getresponse.return_value.__enter__.return_value
    response.status = status
    response.getheader.side_effect = (
        lambda key, default=None: encoding if key == "Content-Encoding" else length
    )
    monkeypatch.setattr(rss, "PinnedHTTPS", MagicMock(return_value=client))
    with pytest.raises(rss.FeedUnavailable):
        rss.download(rss.FEEDS[0], time.monotonic() + 5, TARGET, rss.FetchOperation())
    response.read1.assert_not_called()


def test_download_rejects_oversized_stream_without_length(monkeypatch: pytest.MonkeyPatch) -> None:
    client = MagicMock()
    response = client.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.getheader.side_effect = lambda _key, default=None: default
    response.read1.side_effect = lambda size: b"x" * size
    monkeypatch.setattr(rss, "PinnedHTTPS", MagicMock(return_value=client))
    with pytest.raises(rss.FeedUnavailable):
        rss.download(rss.FEEDS[0], time.monotonic() + 5, TARGET, rss.FetchOperation())


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_unexpected_source_error_is_isolated_without_logging_input(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = AsyncMock(spec=rss.RSSClient)
    client.fetch.side_effect = RuntimeError("synthetic publisher value")
    assert await load_feed(client, rss.FEEDS[0]) == ("unavailable", [])
    assert "nasa (RuntimeError)" in caplog.text
    assert "synthetic publisher value" not in caplog.text


@pytest.fixture
def stalled_dns(monkeypatch: pytest.MonkeyPatch) -> asyncio.Queue[asyncio.subprocess.Process]:
    started: asyncio.Queue[asyncio.subprocess.Process] = asyncio.Queue()
    spawn = asyncio.create_subprocess_exec

    async def launch(*_args: str, **kwargs: int) -> asyncio.subprocess.Process:
        child = await spawn(sys.executable, "-c", "import time; time.sleep(60)", **kwargs)
        started.put_nowait(child)
        return child

    monkeypatch.setattr(rss.asyncio, "create_subprocess_exec", launch)
    return started


@pytest.mark.anyio
async def test_dns_timeout_reaps_child(
    monkeypatch: pytest.MonkeyPatch, stalled_dns: asyncio.Queue[asyncio.subprocess.Process]
) -> None:
    monkeypatch.setattr(rss, "DNS_TIMEOUT", 0.3)
    client = rss.RSSClient()
    try:
        fetch = asyncio.create_task(client.fetch(rss.FEEDS[0]))
        child = await asyncio.wait_for(stalled_dns.get(), 3)
        with pytest.raises(rss.FeedUnavailable):
            await asyncio.wait_for(fetch, 3)
        assert child.returncode is not None
        assert not client.jobs
    finally:
        await client.close()


@pytest.mark.anyio
async def test_lifespan_stops_reaps_and_recreates_rss(
    stalled_dns: asyncio.Queue[asyncio.subprocess.Process],
) -> None:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    async with app.router.lifespan_context(app):
        first = app.state.rss_client
        fetch = asyncio.create_task(first.fetch(rss.FEEDS[0]))
        child = await asyncio.wait_for(stalled_dns.get(), 3)
        assert child.returncode is None
    assert child.returncode is not None
    assert not first.jobs
    assert app.state.rss_client is None
    with pytest.raises(rss.FeedUnavailable):
        await fetch
    with pytest.raises(rss.FeedUnavailable):
        await first.fetch(rss.FEEDS[0])
    async with app.router.lifespan_context(app):
        assert app.state.rss_client is not first


@pytest.mark.anyio
async def test_dns_and_download_share_one_request_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    assert rss.TIMEOUT == 5
    deadline_seen = []
    worker = []
    release = threading.Event()
    socket_control = MagicMock()
    socket_control.shutdown.side_effect = lambda _how: release.set()

    async def resolve(_client, _host, deadline, _operation):
        deadline_seen.append(deadline)
        await asyncio.sleep(0.08)
        return TARGET

    def load(_feed, deadline, _target, operation):
        worker.append(threading.current_thread())
        deadline_seen.append(deadline)
        operation.attach(socket_control)
        assert release.wait(6)
        raise rss.FeedUnavailable

    monkeypatch.setattr(rss.RSSClient, "resolve", resolve)
    monkeypatch.setattr(rss, "load_feed", load)
    client = rss.RSSClient()
    started = time.monotonic()
    try:
        with pytest.raises(rss.FeedUnavailable):
            await client.fetch(rss.FEEDS[0])
        assert 4.9 <= time.monotonic() - started < 5.8
        assert len(deadline_seen) == 2
        assert deadline_seen[0] == deadline_seen[1]
        assert deadline_seen[0] == pytest.approx(started + 5, abs=0.01)
        assert release.is_set()
    finally:
        await client.close()
    assert not client.jobs and not worker[0].is_alive()
