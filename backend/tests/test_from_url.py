import shutil
import socket
import ssl
import subprocess

import pytest

from app.config import get_settings
from app.services.url_fetch import host_allowed
from tests.conftest import needs_ffmpeg
from tests.servers import LocalServer, send, send_chunked

API = "/api/videos/from-url"


def post(client, url):
    return client.post(API, json={"url": url})


# --------------------------------------------------------------------------- local-server tests
@pytest.fixture
def local_cfg(monkeypatch):
    """Dev/test settings: plain http to 127.0.0.1 is allowed. (Never used in production.)"""
    s = get_settings()
    monkeypatch.setattr(s, "allowed_url_hosts", "127.0.0.1")
    monkeypatch.setattr(s, "url_import_allow_http", True)
    monkeypatch.setattr(s, "allow_private_url_hosts", True)
    return s


@pytest.fixture
def server(sample_mp4, sample_mkv, audio_only_mp4):
    mp4, mkv, audio = sample_mp4.read_bytes(), sample_mkv.read_bytes(), audio_only_mp4.read_bytes()
    routes = {
        "/sample.mp4": lambda h: send(h, mp4),
        "/sample.mkv": lambda h: send(h, mkv, "video/x-matroska"),
        "/noext": lambda h: send(h, mp4, "video/mp4"),  # extension must come from Content-Type
        "/octet.mp4": lambda h: send(h, mp4, "application/octet-stream"),
        "/fake.mp4": lambda h: send(h, b"this is plain text, not a video " * 30, "video/mp4"),
        "/page.html": lambda h: send(h, b"<html>hi</html>", "text/html"),
        "/audio.mp4": lambda h: send(h, audio),
        "/empty.mp4": lambda h: send(h, b""),
        "/redirect": lambda h: send(h, b"", "text/plain", 302, {"Location": "/sample.mp4"}),
        "/redirect-evil": lambda h: send(h, b"", "text/plain", 302, {"Location": "http://evil.example/x.mp4"}),
        "/loop": lambda h: send(h, b"", "text/plain", 302, {"Location": "/loop"}),
        "/boom": lambda h: send(h, b"oops", "text/plain", 500),
        "/huge-header.mp4": lambda h: send(h, b"x", headers={"Content-Length": "99999999999"}, length=False),
        "/stream-big.mp4": lambda h: send_chunked(h, [b"\x00" * 500_000] * 6),  # 3 MB, no Content-Length
        "/slow.mp4": lambda h: send_chunked(h, [b"\x00" * 1000] * 20, delay=0.4),
    }
    with LocalServer(routes) as srv:
        yield srv


def url(server, path):
    return f"http://127.0.0.1:{server.port}{path}"


@needs_ffmpeg
def test_valid_link_is_downloaded_and_processed_like_an_upload(client, local_cfg, server, temp_dir):
    r = post(client, url(server, "/sample.mp4"))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "uploaded" and body["source_type"] == "url"
    assert body["source_url"] == url(server, "/sample.mp4")
    assert (body["width"], body["height"], body["has_audio"]) == (320, 180, True)
    assert (temp_dir / f"{body['video_id']}.mp4").is_file()
    assert not list(temp_dir.glob("*.download"))
    assert client.get(f"/api/videos/{body['video_id']}").json() == body  # can be fetched later


@needs_ffmpeg
def test_link_and_upload_produce_the_same_kind_of_record(client, local_cfg, server, sample_mp4):
    up = client.post("/api/videos/upload", files={"file": ("a.mp4", sample_mp4.read_bytes(), "video/mp4")}).json()
    ln = post(client, url(server, "/sample.mp4")).json()
    assert set(up) == set(ln)
    assert up["source_type"] == "upload" and up["source_url"] is None


@needs_ffmpeg
def test_same_validation_rules_apply_to_links(client, local_cfg, server, temp_dir):
    before = set(temp_dir.glob("*"))
    assert post(client, url(server, "/fake.mp4")).status_code == 415  # not really a video
    r = post(client, url(server, "/audio.mp4"))
    assert r.status_code == 422 and "No video stream" in r.json()["detail"]
    assert post(client, url(server, "/page.html")).status_code == 415  # HTML page, not a video file
    assert post(client, url(server, "/empty.mp4")).status_code == 400
    assert set(temp_dir.glob("*")) == before  # nothing left behind


@needs_ffmpeg
def test_query_string_is_not_stored(client, local_cfg, server):
    r = post(client, url(server, "/sample.mp4") + "?token=SECRET123")
    assert r.status_code == 201 and "SECRET" not in r.text


@needs_ffmpeg
def test_extension_from_content_type_and_octet_stream(client, local_cfg, server):
    assert post(client, url(server, "/noext")).json()["extension"] == "mp4"
    assert post(client, url(server, "/octet.mp4")).status_code == 201


@needs_ffmpeg
def test_mkv_link(client, local_cfg, server):
    assert post(client, url(server, "/sample.mkv")).json()["extension"] == "mkv"


@needs_ffmpeg
def test_redirects(client, local_cfg, server):
    assert post(client, url(server, "/redirect")).status_code == 201  # followed
    r = post(client, url(server, "/redirect-evil"))  # redirect to a host that isn't authorised
    assert r.status_code == 403
    assert post(client, url(server, "/loop")).status_code == 502  # gives up after a few hops


def test_remote_errors(client, local_cfg, server):
    assert post(client, url(server, "/missing.mp4")).status_code == 422  # remote 404
    assert post(client, url(server, "/boom")).status_code == 502  # remote 500


def test_size_limit_declared_and_streamed(client, local_cfg, server, monkeypatch, temp_dir):
    monkeypatch.setattr(local_cfg, "max_upload_mb", 1)
    before = set(temp_dir.glob("*"))
    assert post(client, url(server, "/huge-header.mp4")).status_code == 413  # Content-Length says too big
    assert post(client, url(server, "/stream-big.mp4")).status_code == 413  # no header: caught while streaming
    assert set(temp_dir.glob("*")) == before


@needs_ffmpeg
def test_duration_limit(client, local_cfg, server, monkeypatch):
    monkeypatch.setattr(local_cfg, "max_duration_sec", 1)
    r = post(client, url(server, "/sample.mp4"))
    assert r.status_code == 422 and "limit" in r.json()["detail"]


def test_download_time_limit(client, local_cfg, server, monkeypatch, temp_dir):
    monkeypatch.setattr(local_cfg, "url_download_timeout_sec", 1)
    before = set(temp_dir.glob("*"))
    assert post(client, url(server, "/slow.mp4")).status_code == 504
    assert set(temp_dir.glob("*")) == before


# --------------------------------------------------------------------------- policy (no network involved)
@pytest.fixture
def strict(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "allowed_url_hosts", "example.com,*.cdn.example.net")
    monkeypatch.setattr(s, "url_import_allow_http", False)
    monkeypatch.setattr(s, "allow_private_url_hosts", False)
    return s


def test_feature_is_off_until_hosts_are_configured(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "allowed_url_hosts", "")
    r = post(client, "https://example.com/a.mp4")
    assert r.status_code == 403 and "not enabled" in r.json()["detail"]


@pytest.mark.parametrize(
    "bad,code",
    [
        ("http://example.com/a.mp4", 400),  # https only
        ("ftp://example.com/a.mp4", 400),
        ("file:///etc/passwd", 400),
        ("javascript:alert(1)", 400),
        ("https://user:pass@example.com/a.mp4", 400),  # credentials in URL
        ("https://example.com:8080/a.mp4", 400),  # non-standard port
        ("https://evil.com/a.mp4", 403),  # not authorised
        ("https://example.com.evil.com/a.mp4", 403),  # look-alike
        ("https://notexample.com/a.mp4", 403),
        ("https://cdn.example.net/a.mp4", 403),  # "*.cdn.example.net" does not cover the bare domain
        ("https://evilcdn.example.net/a.mp4", 403),
    ],
)
def test_bad_urls_are_rejected(client, strict, bad, code):
    assert post(client, bad).status_code == code, bad


def test_malformed_body_is_rejected(client, strict):
    assert client.post(API, json={"url": "x"}).status_code == 422
    assert client.post(API, json={}).status_code == 422
    assert client.post(API, json={"url": "https://example.com/" + "a" * 2100}).status_code == 422  # over-long


def test_wildcard_matching():
    allowed = {"example.com", "*.cdn.example.net"}
    assert host_allowed("example.com", allowed) and host_allowed("EXAMPLE.com.", allowed)
    assert host_allowed("a.cdn.example.net", allowed) and host_allowed("x.y.cdn.example.net", allowed)
    assert not host_allowed("cdn.example.net", allowed)
    assert not host_allowed("evilcdn.example.net", allowed)
    assert not host_allowed("example.com.evil.com", allowed)
    assert not host_allowed("sub.example.com", allowed)


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "10.0.0.5", "192.168.1.1", "172.16.0.9", "169.254.169.254", "0.0.0.0", "100.64.0.1", "::1", "::ffff:127.0.0.1", "fc00::1", "fe80::1"],
)
def test_allowed_host_that_resolves_to_internal_address_is_blocked(client, strict, monkeypatch, ip):
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kw: [(fam, socket.SOCK_STREAM, 6, "", (ip, port))])
    r = post(client, "https://example.com/a.mp4")
    assert r.status_code == 403 and "private or internal" in r.json()["detail"]


def test_one_private_address_among_public_ones_blocks_the_host(client, strict, monkeypatch):
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("93.184.216.34", "10.0.0.5")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, **kw: infos)
    assert post(client, "https://example.com/a.mp4").status_code == 403


def test_unresolvable_host(client, strict, monkeypatch):
    def boom(*a, **k):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", boom)
    assert post(client, "https://example.com/a.mp4").status_code == 400


# --------------------------------------------------------------------------- HTTPS: pinned IP + real certificate checks
def make_certs(tmp_path, names):
    """A private CA plus one server certificate per DNS name in `names`."""
    run = lambda *a: subprocess.run(a, cwd=tmp_path, check=True, capture_output=True)  # noqa: E731
    run(
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", "ca.key", "-out", "ca.pem", "-subj", "/CN=Test CA",
        "-days", "2", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-addext", "subjectKeyIdentifier=hash",
    )
    certs = {}
    for name in names:
        run("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", f"/CN={name}")
        (tmp_path / f"{name}.cnf").write_text(f"subjectAltName=DNS:{name}\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
        run("openssl", "x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", f"{name}.pem", "-days", "2", "-extfile", f"{name}.cnf")
        certs[name] = (str(tmp_path / f"{name}.pem"), str(tmp_path / f"{name}.key"))
    return str(tmp_path / "ca.pem"), certs


@pytest.fixture
def tls_cfg(monkeypatch, tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("openssl not installed")
    ca, certs = make_certs(tmp_path, ["video.example.test", "other.example.test"])
    s = get_settings()
    monkeypatch.setattr(s, "allowed_url_hosts", "video.example.test")
    monkeypatch.setattr(s, "url_import_allow_http", False)
    monkeypatch.setattr(s, "allow_private_url_hosts", True)  # the test server is on 127.0.0.1
    monkeypatch.setattr(s, "url_import_ca_bundle", ca)
    return certs


def tls_server(cert_key, body, sni_log):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*cert_key)
    ctx.sni_callback = lambda sock, name, c: sni_log.append(name)
    return LocalServer({"/clip.mp4": lambda h: send(h, body)}, ssl_context=ctx)


@needs_ffmpeg
def test_https_connects_to_pinned_ip_but_verifies_the_real_hostname(client, tls_cfg, sample_mp4, monkeypatch):
    sni = []
    with tls_server(tls_cfg["video.example.test"], sample_mp4.read_bytes(), sni) as srv:
        real = socket.getaddrinfo
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))] if host == "video.example.test" else real(host, port, *a, **kw))
        r = post(client, f"https://video.example.test:{srv.port}/clip.mp4")
        assert r.status_code == 201, r.text
        assert "video.example.test" in sni  # TLS name sent = the real host, not the IP
        assert srv.seen_hosts == [f"video.example.test:{srv.port}"]  # Host header = the real host


def test_https_certificate_for_the_wrong_host_is_refused(client, tls_cfg, sample_mp4, monkeypatch, temp_dir):
    """Even though the IP is 'right', a certificate for another name must fail: that is what stops a hijacked address."""
    before = set(temp_dir.glob("*"))
    with tls_server(tls_cfg["other.example.test"], sample_mp4.read_bytes(), []) as srv:
        real = socket.getaddrinfo
        monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))] if host == "video.example.test" else real(host, port, *a, **kw))
        r = post(client, f"https://video.example.test:{srv.port}/clip.mp4")
        assert r.status_code == 502 and "securely" in r.json()["detail"]
    assert set(temp_dir.glob("*")) == before


def test_health_shows_whether_links_are_enabled(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "allowed_url_hosts", "")
    assert client.get("/api/health").json()["url_import_enabled"] is False
    monkeypatch.setattr(get_settings(), "allowed_url_hosts", "example.com")
    assert client.get("/api/health").json()["url_import_enabled"] is True
