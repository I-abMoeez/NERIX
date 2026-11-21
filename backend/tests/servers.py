"""Tiny local web servers used to test video-link imports with real HTTP(S) traffic."""
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def send(h, body: bytes, ctype="video/mp4", status=200, headers=None, length=True):
    h.send_response(status)
    h.send_header("Content-Type", ctype)
    if length:
        h.send_header("Content-Length", str(len(body)))
    for k, v in (headers or {}).items():
        h.send_header(k, v)
    h.end_headers()
    h.wfile.write(body)


def send_chunked(h, pieces, delay=0.0):
    h.send_response(200)
    h.send_header("Content-Type", "video/mp4")
    h.send_header("Transfer-Encoding", "chunked")
    h.end_headers()
    for piece in pieces:
        h.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
        h.wfile.flush()
        if delay:
            time.sleep(delay)
    h.wfile.write(b"0\r\n\r\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    def do_GET(self):
        self.server.seen_hosts.append(self.headers.get("Host"))
        route = self.server.routes.get(self.path.split("?")[0])
        try:
            if route is None:
                send(self, b"", "text/plain", 404)
            else:
                route(self)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client hung up early (that's what the size/time limits do)


class LocalServer:
    def __init__(self, routes, ssl_context=None):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.routes = routes
        self.httpd.seen_hosts = []
        self.httpd.daemon_threads = True
        if ssl_context:
            self.httpd.socket = ssl_context.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def seen_hosts(self):
        return self.httpd.seen_hosts
