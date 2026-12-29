import asyncio
import http.client
import ipaddress
import json
import logging
import socket
import ssl
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import unquote_plus, urljoin, urlsplit, urlunsplit
from xml.etree.ElementTree import TreeBuilder  # nosec B405  # Expat rejects DTDs and entities.
from xml.parsers import expat

from app.clients.rss_dns import MAX_ADDRESSES

TIMEOUT = 5
DNS_TIMEOUT = 2
MAX_BYTES = 1024 * 1024
MAX_ITEMS = 50
logger = logging.getLogger(__name__)
SocketAddress = tuple[str, int] | tuple[str, int, int, int]


@dataclass(frozen=True)
class Feed:
    code: str
    name: str
    host: str
    path: str
    category: str
    article_hosts: frozenset[str]


FEEDS = (
    Feed("nasa", "NASA", "www.nasa.gov", "/technology/feed/", "technology",
         frozenset({"www.nasa.gov", "science.nasa.gov", "nasa.gov"})),
    Feed("cern", "CERN", "home.cern", "/feed/", "science",
         frozenset({"home.cern", "home.web.cern"})),
    Feed("esa", "ESA", "www.esa.int", "/rss/latest-news-homepage.rss", "space",
         frozenset({"www.esa.int", "esa.int"})),
)
CATEGORIES = tuple(feed.category for feed in FEEDS)


class FeedUnavailable(Exception):
    pass


@dataclass(frozen=True)
class FeedArticle:
    title: str
    url: str
    canonical_url: str
    published_at: datetime


def public_address(answers: object) -> tuple[int, SocketAddress]:
    if not isinstance(answers, list) or not 0 < len(answers) <= MAX_ADDRESSES:
        raise FeedUnavailable
    addresses = []
    for answer in answers:
        if not isinstance(answer, list) or len(answer) != 2:
            raise FeedUnavailable
        family, value = answer
        if family not in (socket.AF_INET, socket.AF_INET6) or not isinstance(value, str):
            raise FeedUnavailable
        address = ipaddress.ip_address(value)
        if (family == socket.AF_INET) != (address.version == 4):
            raise FeedUnavailable
        checked = getattr(address, "ipv4_mapped", None) or address
        if (
            not checked.is_global or checked.is_multicast or checked.is_reserved
            or getattr(checked, "is_site_local", False) or getattr(address, "scope_id", None)
        ):
            raise FeedUnavailable
        numeric = (str(address), 443) if family == socket.AF_INET else (str(address), 443, 0, 0)
        addresses.append((family, numeric))
    if not addresses:
        raise FeedUnavailable
    return min(addresses, key=lambda candidate: candidate[0] != socket.AF_INET)


def interrupt(connection: socket.socket) -> None:
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        # The request may have already closed the socket.
        pass


class FetchOperation:
    def __init__(self) -> None:
        self.resolver: asyncio.subprocess.Process | None = None
        self.socket: socket.socket | None = None
        self.lock = threading.Lock()
        self.stopping = False

    def attach(self, connection: socket.socket) -> None:
        with self.lock:
            if self.stopping:
                connection.close()
                raise FeedUnavailable
            self.socket = connection

    def stop_resolver(self) -> None:
        if self.resolver is not None and self.resolver.returncode is None:
            try:
                self.resolver.kill()
            except ProcessLookupError:
                # The child may exit between the status check and kill.
                pass

    def stop(self) -> None:
        with self.lock:
            self.stopping = True
            if self.socket is not None:
                interrupt(self.socket)
        self.stop_resolver()


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(
        self, host: str, deadline: float, target: tuple[int, SocketAddress], operation: FetchOperation
    ) -> None:
        self.tls_context = ssl.create_default_context()
        super().__init__(host, timeout=TIMEOUT, context=self.tls_context)
        self.deadline = deadline
        self.target = target
        self.operation = operation
        self.connection_timer: threading.Timer | None = None

    def remaining(self) -> float:
        seconds = self.deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    def connect(self) -> None:
        family, address = self.target
        with socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP) as connection:
            self.operation.attach(connection)
            connection.settimeout(self.remaining())
            # Connect to the validated numeric address without another DNS lookup.
            connection.connect(address)
            secure = self.tls_context.wrap_socket(
                connection, server_hostname=self.host, do_handshake_on_connect=False
            )
        self.sock = secure
        self.operation.attach(secure)
        secure.settimeout(self.remaining())
        self.connection_timer = threading.Timer(self.remaining(), interrupt, args=(secure,))
        self.connection_timer.daemon = True
        self.connection_timer.start()
        secure.do_handshake()

def download(
    feed: Feed, deadline: float, target: tuple[int, SocketAddress], operation: FetchOperation
) -> bytes:
    connection = PinnedHTTPS(feed.host, deadline, target, operation)
    try:
        connection.request(
            "GET", feed.path,
            headers={"Accept": "application/rss+xml, application/xml, text/xml",
                     "Accept-Encoding": "identity", "User-Agent": "PersonalDashboard/1.0"},
        )
        with connection.getresponse() as response:
            encoding = response.getheader("Content-Encoding", "identity").lower()
            if response.status != 200 or encoding != "identity":
                raise FeedUnavailable
            size = response.getheader("Content-Length")
            if size is not None and (not size.isdecimal() or int(size) > MAX_BYTES):
                raise FeedUnavailable
            payload = bytearray()
            while chunk := response.read1(min(65536, MAX_BYTES + 1 - len(payload))):
                payload.extend(chunk)
                if len(payload) > MAX_BYTES:
                    raise FeedUnavailable
            connection.remaining()
            return bytes(payload)
    finally:
        connection.close()
        if connection.connection_timer is not None:
            connection.connection_timer.cancel()


class PlainText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def article_link(feed: Feed, raw: str) -> tuple[str, str]:
    if not raw or not raw.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in raw):
        raise ValueError
    if "\\" in raw or len(raw) > 2048:
        raise ValueError
    url = urljoin(f"https://{feed.host}/", raw)
    parts = urlsplit(url)
    if (
        len(url) > 2048 or parts.scheme != "https" or parts.hostname not in feed.article_hosts
        or parts.username is not None or parts.password is not None or parts.port not in (None, 443)
    ):
        raise ValueError
    # Preserve the encoding and ordering of functional parameters.
    parameters = []
    for pair in parts.query.split("&"):
        key = unquote_plus(pair.partition("=")[0]).lower()
        if not key.startswith("utm_") and key not in {"fbclid", "gclid"}:
            parameters.append(pair)
    query = "&".join(parameters)
    canonical_url = urlunsplit(("https", parts.hostname, parts.path or "/", query, ""))
    if len(canonical_url) > 2048:
        raise ValueError
    return url, canonical_url


def parse_feed(feed: Feed, payload: bytes) -> list[FeedArticle]:
    if len(payload) > MAX_BYTES:
        raise FeedUnavailable
    builder = TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    depth = count = 0

    def start(tag: str, attributes: dict[str, str]) -> None:
        nonlocal depth, count
        depth += 1
        count += 1
        if depth > 32 or count > 10_000:
            raise FeedUnavailable
        builder.start(tag, attributes)

    def end(tag: str) -> None:
        nonlocal depth
        builder.end(tag)
        depth -= 1

    def reject_declaration(*_args: object) -> None:
        raise FeedUnavailable

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = reject_declaration
    parser.ExternalEntityRefHandler = reject_declaration
    try:
        parser.Parse(payload, True)
        root = builder.close()
    except (expat.ExpatError, LookupError, ValueError):
        raise FeedUnavailable from None
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise FeedUnavailable

    articles: dict[str, FeedArticle] = {}
    for item in channel.iterfind("item"):
        try:
            link, canonical = article_link(feed, item.findtext("link", "").strip())
            published = parsedate_to_datetime(item.findtext("pubDate", ""))
            title_node = item.find("title")
            if title_node is None or published.tzinfo is None:
                continue
            text_parser = PlainText()
            text_parser.feed(" ".join(title_node.itertext()))
            text_parser.close()
            title = " ".join(" ".join(text_parser.parts).split())
            if not title or len(title) > 500:
                continue
            articles.setdefault(
                canonical, FeedArticle(title, link, canonical, published.astimezone(UTC))
            )
        except (ValueError, OverflowError):
            continue
        if len(articles) == MAX_ITEMS:
            break
    return list(articles.values())


class RSSClient:
    def __init__(self) -> None:
        self.workers = ThreadPoolExecutor(max_workers=len(FEEDS), thread_name_prefix="rss")
        self.jobs: dict[asyncio.Task[list[FeedArticle]], FetchOperation] = {}
        self.closed = False

    async def fetch(self, feed: Feed) -> list[FeedArticle]:
        if self.closed or feed not in FEEDS or len(self.jobs) >= len(FEEDS):
            raise FeedUnavailable
        deadline = time.monotonic() + TIMEOUT
        operation = FetchOperation()
        job = asyncio.create_task(self.load(feed, deadline, operation))
        self.jobs[job] = operation
        job.add_done_callback(self.finished)
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                return await asyncio.shield(job)
        except (OSError, http.client.HTTPException, ValueError):
            raise FeedUnavailable from None
        finally:
            operation.stop()

    def finished(self, job: asyncio.Task[list[FeedArticle]]) -> None:
        self.jobs.pop(job)
        if not job.cancelled():
            job.exception()

    async def resolve(
        self, host: str, deadline: float, operation: FetchOperation
    ) -> tuple[int, SocketAddress]:
        dns_deadline = min(deadline, time.monotonic() + DNS_TIMEOUT)
        # Retain the process handle even if the caller times out during spawn.
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.clients.rss_dns", host,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        operation.resolver = child
        try:
            if operation.stopping:
                raise FeedUnavailable
            async with asyncio.timeout(max(0, dns_deadline - time.monotonic())):
                output, _ = await child.communicate()
            if child.returncode != 0 or len(output) > MAX_ADDRESSES * 64:
                raise FeedUnavailable
            return public_address(json.loads(output))
        finally:
            operation.stop_resolver()
            await child.wait()
            operation.resolver = None

    async def load(
        self, feed: Feed, deadline: float, operation: FetchOperation
    ) -> list[FeedArticle]:
        target = await self.resolve(feed.host, deadline, operation)
        if operation.stopping or self.closed or time.monotonic() >= deadline:
            raise FeedUnavailable
        return await asyncio.get_running_loop().run_in_executor(
            self.workers, load_feed, feed, deadline, target, operation
        )

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for operation in self.jobs.values():
            operation.stop()
        pending = set()
        if self.jobs:
            _, pending = await asyncio.wait(tuple(self.jobs), timeout=TIMEOUT + 1)
        if pending:
            logger.warning("RSS work did not finish within the shutdown budget")
            self.workers.shutdown(wait=False, cancel_futures=True)
        else:
            await asyncio.to_thread(self.workers.shutdown, cancel_futures=True)


def load_feed(
    feed: Feed, deadline: float, target: tuple[int, SocketAddress], operation: FetchOperation
) -> list[FeedArticle]:
    return parse_feed(feed, download(feed, deadline, target, operation))
