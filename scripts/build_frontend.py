"""Build or verify the checked-in CSS with the pinned standalone Tailwind CLI."""

import argparse
import hashlib
import platform
import subprocess  # nosec B404  # Runs the SHA-256-verified Tailwind CLI without a shell.
from email.message import Message
from http.client import HTTPResponse
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
VERSION = "4.1.18"
RELEASE_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com"})
BUILDS = {
    ("Windows", "x86_64"): (
        "tailwindcss-windows-x64.exe",
        "55bc5a2e294520a74fe3523eaa11915ef50047e7228a545aa181ec413cf52612",
    ),
    ("Linux", "x86_64"): (
        "tailwindcss-linux-x64",
        "737becf8d4ad1115ea98df69fa94026d402ca8feb91306a035b5b004167da8dd",
    ),
}
ASSET = ROOT / "app/static/css/dashboard.css"
HTMX_ASSET = ROOT / "app/static/vendor/htmx-2.0.10.min.js"
# Published by bigskysoftware/htmx at tag v2.0.10 and as htmx.org@2.0.10.
HTMX_SHA256 = "71ea67185bfa8c98c39d31717c6fce5d852370fcdfd129db4543774d3145c0de"


def validate_release_url(url: str) -> None:
    parts = urlsplit(url)
    # Check the entire authority to reject credentials and nonstandard ports.
    if parts.scheme != "https" or parts.netloc.lower().removesuffix(":443") not in RELEASE_HOSTS:
        raise ValueError("Tailwind download URL is not allowed.")


class ReleaseRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: HTTPResponse, code: int, msg: str, headers: Message, newurl: str
    ) -> Request | None:
        try:
            validate_release_url(newurl)
        except ValueError:
            fp.close()
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_release(url: str) -> HTTPResponse:
    validate_release_url(url)
    return build_opener(ReleaseRedirectHandler()).open(url, timeout=30)


def verify_htmx(path: Path) -> None:
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != HTMX_SHA256:
            raise SystemExit("Local HTMX failed SHA-256 verification.")


def cli(cache: Path) -> Path:
    machine = platform.machine().lower()
    if machine == "amd64":
        machine = "x86_64"
    try:
        name, digest = BUILDS[platform.system(), machine]
    except KeyError:
        raise SystemExit("Tailwind build is configured for Windows and Linux x86-64.") from None
    path = cache / name
    if not path.exists():
        base = "https://github.com/tailwindlabs/tailwindcss/releases/download"
        with TemporaryDirectory(dir=cache) as directory:
            candidate = Path(directory) / name
            with (
                open_release(f"{base}/v{VERSION}/{name}") as response,
                candidate.open("wb") as file,
            ):
                received = 0
                while chunk := response.read(1024 * 1024):
                    received += len(chunk)
                    if received > 160 * 1024 * 1024:
                        raise SystemExit("Tailwind executable exceeds the download limit.")
                    file.write(chunk)
            with candidate.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != digest:
                    raise SystemExit("Downloaded Tailwind executable failed SHA-256 verification.")
            candidate.replace(path)
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != digest:
            raise SystemExit("Cached Tailwind executable failed SHA-256 verification.")
    if platform.system() != "Windows":
        path.chmod(0o755)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare the build with dashboard.css.")
    options = parser.parse_args()
    verify_htmx(HTMX_ASSET)
    cache = ROOT / ".frontend-build"
    cache.mkdir(exist_ok=True)
    output = cache / "dashboard.css" if options.check else ASSET
    output.parent.mkdir(parents=True, exist_ok=True)
    # Fixed arguments and a hash-verified executable require a trusted build cache.
    subprocess.run(  # nosec B603
        [str(cli(cache)), "-i", "app/assets/dashboard.css", "-o", str(output), "--minify"],
        cwd=ROOT,
        check=True,
        timeout=60,
    )
    if options.check and output.read_bytes() != ASSET.read_bytes():
        raise SystemExit("dashboard.css differs from the reproducible build.")


if __name__ == "__main__":
    main()
