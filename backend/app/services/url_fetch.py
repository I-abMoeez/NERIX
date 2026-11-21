"""Download a video from a link, safely.

Only DIRECT links to video files on hosts you have authorised (ALLOWED_URL_HOSTS) are fetched.
Pages from video platforms are deliberately not scraped.

Protections, in the order they are applied:
  1. URL shape      http(s) only (https by default), no user:password@, standard port only
  2. Allow-list     host must match ALLOWED_URL_HOSTS (checked again on every redirect)
  3. Public IPs     the host is resolved ONCE; every address must be public (blocks localhost, 10.x, 169.254.x ...)
  4. Pinned connect we connect to that exact IP (Host header + TLS name set to the real host), so DNS can't
                    change between "check" and "connect" (DNS rebinding)
  5. Redirects      followed manually, max N, each hop re-validated from step 1
  6. Content        Content-Type must be video/* (or octet-stream), size capped by header AND while streaming,
                    total time capped. The saved file then goes through the normal validation pipeline.
"""
import ipaddress
import socket
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from app.config import get_settings
from app.services.media_validation import EXTENSION_FAMILY, ValidationError

CHUNK_SIZE = 1024 * 1024
MAX_URL_LENGTH = 2048
REDIRECT_CODES = {301, 302, 303, 307, 308}
CONTENT_TYPE_EXTENSIONS = {
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/x-m4v": "m4v",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/x-msvideo": "avi",
    "video/avi": "avi",
}
GENERIC_TYPES = {"application/octet-stream", "binary/octet-stream"}


@dataclass
class Target:
    scheme: str
    host: str
    port: int
    ips: list[str]
    path_query: str

    @property
    def host_header(self) -> str:
        default = 443 if self.scheme == "https" else 80
        return self.host if self.port == default else f"{self.host}:{self.port}"

    def pinned_url(self, ip: str) -> str:
        shown = f"[{ip}]" if ":" in ip else ip
        return f"{self.scheme}://{shown}:{self.port}{self.path_query}"


@dataclass
class Downloaded:
    extension: str
    size_bytes: int
    original_filename: str
    safe_url: str


# --------------------------------------------------------------------------- checks
def host_allowed(host: str, allowed: set[str]) -> bool:
    host = host.lower().rstrip(".")
    for pattern in allowed:
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and host != pattern[2:]:  # "*.a.com" -> b.a.com yes, a.com no, evila.com no
                return True
        elif host == pattern:
            return True
    return False


def _is_public(ip_text: str) -> bool:
    ip = ipaddress.ip_address(ip_text.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped  # ::ffff:127.0.0.1 is really 127.0.0.1
    return ip.is_global


def check_url(url: str) -> Target:
    """Steps 1-3. Raises ValidationError if the URL must not be fetched."""
    settings = get_settings()
    if len(url) > MAX_URL_LENGTH:
        raise ValidationError(400, "That link is too long.")
    try:
        parts = urlsplit(url.strip())
        port_value = parts.port
    except ValueError:
        raise ValidationError(400, "That doesn't look like a valid link.") from None

    schemes = {"https", "http"} if settings.url_import_allow_http else {"https"}
    if parts.scheme not in schemes:
        raise ValidationError(400, "Only secure https:// links are accepted." if not settings.url_import_allow_http else "Only http(s) links are accepted.")
    if parts.username or parts.password:
        raise ValidationError(400, "Links containing a username or password are not accepted.")
    if not parts.hostname:
        raise ValidationError(400, "That doesn't look like a valid link.")
    try:
        host = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise ValidationError(400, "That doesn't look like a valid link.") from None

    default_port = 443 if parts.scheme == "https" else 80
    port = port_value or default_port
    if port != default_port and not settings.allow_private_url_hosts:
        raise ValidationError(400, "Only the standard web port is allowed in links.")

    if not host_allowed(host, settings.allowed_url_host_set):
        raise ValidationError(403, "Downloads from this website are not allowed.")

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValidationError(400, "Could not find that website.") from None
    ips = list(dict.fromkeys(info[4][0] for info in infos))
    if not ips:
        raise ValidationError(400, "Could not find that website.")
    if not settings.allow_private_url_hosts and not all(_is_public(ip) for ip in ips):
        raise ValidationError(403, "That link points to a private or internal address, which is not allowed.")

    path_query = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return Target(parts.scheme, host, port, ips, path_query)


def _safe_url(url: str) -> str:
    """For storing/showing: no query string (it may contain signed tokens), no fragment, no credentials."""
    p = urlsplit(url)
    return f"{p.scheme}://{p.hostname}{':' + str(p.port) if p.port else ''}{p.path}"[:500]


def _extension_for(url: str, content_type: str) -> str:
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower().lstrip(".")
    if suffix in get_settings().allowed_extension_set and suffix in EXTENSION_FAMILY:
        return suffix
    if content_type in CONTENT_TYPE_EXTENSIONS and CONTENT_TYPE_EXTENSIONS[content_type] in get_settings().allowed_extension_set:
        return CONTENT_TYPE_EXTENSIONS[content_type]
    raise ValidationError(415, "Couldn't tell what kind of video this link is. Use a direct link ending in .mp4, .mov, .webm, .mkv or .avi.")


# --------------------------------------------------------------------------- download
def _open(client: httpx.Client, stack: ExitStack, target: Target) -> httpx.Response:
    headers = {
        "Host": target.host_header,
        "User-Agent": "NERIX-importer/1.0",
        "Accept": "video/*,application/octet-stream;q=0.8",
        "Accept-Encoding": "identity",
    }
    extensions = {"sni_hostname": target.host} if target.scheme == "https" else {}
    for ip in target.ips[:4]:
        try:
            return stack.enter_context(client.stream("GET", target.pinned_url(ip), headers=headers, extensions=extensions))
        except httpx.ConnectError:  # also raised for TLS certificate / hostname mismatches
            continue
    raise ValidationError(502, "Could not connect securely to that video's server.")


def download_video(url: str, dest: Path) -> Downloaded:
    """Fetch `url` into `dest`. The caller deletes `dest` if anything raises."""
    settings = get_settings()
    if not settings.url_import_enabled:
        raise ValidationError(403, "Importing from links is not enabled on this server.")

    deadline = time.monotonic() + settings.url_download_timeout_sec
    current = url.strip()
    verify = settings.url_import_ca_bundle or True
    try:
        with httpx.Client(follow_redirects=False, trust_env=False, verify=verify, timeout=httpx.Timeout(10.0, read=30.0)) as client:
            for _ in range(settings.url_import_max_redirects + 1):
                target = check_url(current)
                with ExitStack() as stack:
                    resp = _open(client, stack, target)

                    if resp.status_code in REDIRECT_CODES:
                        location = resp.headers.get("location")
                        if not location:
                            raise ValidationError(502, "The link redirected to nowhere.")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code != 200:
                        code = 422 if 400 <= resp.status_code < 500 else 502
                        raise ValidationError(code, f"The link couldn't be fetched (the website answered HTTP {resp.status_code}).")

                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if not (ctype.startswith("video/") or ctype in GENERIC_TYPES):
                        raise ValidationError(415, "That link is not a direct video file. Paste a link to the video file itself.")
                    declared = resp.headers.get("content-length", "")
                    if declared.isdigit() and int(declared) > settings.max_upload_bytes:
                        raise ValidationError(413, f"The video is larger than the {settings.max_upload_mb} MB limit.")
                    extension = _extension_for(current, ctype)

                    size = 0
                    with dest.open("wb") as out:
                        for chunk in resp.iter_bytes(CHUNK_SIZE):
                            size += len(chunk)
                            if size > settings.max_upload_bytes:
                                raise ValidationError(413, f"The video is larger than the {settings.max_upload_mb} MB limit.")
                            if time.monotonic() > deadline:
                                raise ValidationError(504, "The download took too long and was cancelled.")
                            out.write(chunk)
                    if size == 0:
                        raise ValidationError(400, "The link returned an empty file.")

                    name = Path(unquote(urlsplit(current).path)).name or "video"
                    return Downloaded(extension=extension, size_bytes=size, original_filename=name, safe_url=_safe_url(current))
            raise ValidationError(502, "The link redirected too many times.")
    except httpx.TimeoutException:
        raise ValidationError(504, "The video's server took too long to respond.") from None
    except httpx.HTTPError:
        raise ValidationError(502, "Could not download from that link.") from None
