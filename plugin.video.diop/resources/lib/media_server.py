"""A Range-capable HTTP server that serves exactly one source for exactly one cast."""

import binascii
import os
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import const

CHUNK_SIZE = 64 * 1024

# Sentinel returned by parse_range for a syntactically valid but unsatisfiable range.
UNSATISFIABLE = object()


def _silent(message, level="info"):
    pass


def parse_range(header, size):
    """Parse a single byte Range header.

    Returns None (serve the full file: missing, malformed or multi-range header),
    (start, end) inclusive, or UNSATISFIABLE.
    """
    if not header:
        return None
    value = header.strip()
    if not value.lower().startswith("bytes="):
        return None
    spec = value[len("bytes="):].strip()
    if not spec or "," in spec or "-" not in spec:
        return None
    first, _, last = spec.partition("-")
    first = first.strip()
    last = last.strip()
    if not first and not last:
        return None
    if not first:
        if not last.isdigit():
            return None
        suffix = int(last)
        if suffix <= 0 or size <= 0:
            return UNSATISFIABLE
        return (max(0, size - suffix), size - 1)
    if not first.isdigit():
        return None
    start = int(first)
    if not last:
        end = size - 1
    else:
        if not last.isdigit():
            return None
        end = int(last)
        if end < start:
            return None
    if size <= 0 or start >= size:
        return UNSATISFIABLE
    if end >= size:
        end = size - 1
    return (start, end)


class FileSource:
    """One file on disk: a fixed size and Range reads that seek and stream it in chunks."""

    def __init__(self, path, content_type=None):
        self.path = path
        self.size = os.path.getsize(path)
        self.name = os.path.basename(path)
        self.content_type = content_type or const.content_type_for(self.name)

    def iter_range(self, start, length):
        """Yield the bytes of the file from start for length bytes, at most CHUNK_SIZE at a time."""
        with open(self.path, "rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    break
                yield chunk
                remaining -= len(chunk)


class MediaHandler(BaseHTTPRequestHandler):
    """Serves the single source described by the class attributes of a per-cast subclass."""

    protocol_version = "HTTP/1.1"
    server_version = "diop/0.1"

    source = None
    size = 0
    content_type = const.DEFAULT_CONTENT_TYPE
    url_path = "/"
    log = staticmethod(_silent)

    def do_GET(self):
        self._serve(send_body=True)

    def do_HEAD(self):
        self._serve(send_body=False)

    def __getattr__(self, name):
        if name.startswith("do_"):
            return self._method_not_allowed
        raise AttributeError(name)

    def log_message(self, format, *args):
        self.log("diop: media %s - %s" % (self.address_string(), format % args), "debug")

    def _method_not_allowed(self):
        self._empty_response(405, {"Allow": "GET, HEAD"})

    def _empty_response(self, code, extra_headers=None):
        self.send_response(code)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _serve(self, send_body):
        if self.path != self.url_path:
            self._empty_response(404)
            return
        parsed = parse_range(self.headers.get("Range"), self.size)
        if parsed is UNSATISFIABLE:
            self.send_response(416)
            self.send_header("Content-Range", "bytes */%d" % self.size)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parsed is None:
            status = 200
            start = 0
            length = self.size
            content_range = None
        else:
            start, end = parsed
            status = 206
            length = end - start + 1
            content_range = "bytes %d-%d/%d" % (start, end, self.size)
        self.send_response(status)
        self.send_header("Content-Type", self.content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if content_range is not None:
            self.send_header("Content-Range", content_range)
        self.end_headers()
        if send_body:
            self._stream(start, length)

    def _stream(self, start, length):
        try:
            for chunk in self.source.iter_range(start, length):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError) as error:
            self.log("diop: media client disconnected: %s" % error, "debug")


def _handler_class(source, content_type, url_path, log):
    return type("BoundMediaHandler", (MediaHandler,), {
        "source": source,
        "size": source.size,
        "content_type": content_type,
        "url_path": url_path,
        "log": staticmethod(log or _silent),
    })


class MediaServer:
    """Owns one ThreadingHTTPServer bound to (bind_host, 0) and its range handler."""

    def __init__(self, source, bind_host, content_type=None, log=None):
        if isinstance(source, (str, os.PathLike)):
            source = FileSource(source, content_type)
        self.source = source
        self.size = source.size
        self.content_type = content_type or source.content_type
        self._log = log or _silent
        token = binascii.hexlify(os.urandom(16)).decode("ascii")
        self.url_path = "/%s/%s" % (token, urllib.parse.quote(source.name))
        handler = _handler_class(source, self.content_type, self.url_path, self._log)
        self._httpd = ThreadingHTTPServer((bind_host, 0), handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = None
        self._stopped = False

    def start(self):
        if self._thread is not None or self._stopped:
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="diop-media", daemon=True)
        self._thread.start()

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        if self._thread is not None:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
        try:
            self._httpd.server_close()
        except Exception:
            pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)


def detect_lan_ip(device_host, port=const.DEFAULT_CAST_PORT):
    """Return the LAN address the kernel would use to reach device_host (no packet sent)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect((device_host, port))
        return sock.getsockname()[0]
    finally:
        sock.close()


def resolve_lan_ip(bind_host, device_host):
    """Use the configured bind host, or detect the route-derived LAN address."""
    if bind_host:
        return bind_host
    return detect_lan_ip(device_host)
