"""Loopback control plane: the service's HTTP server and the plugin's client helpers."""

import json
import math
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import const

SERVICE_NOT_RUNNING = "Diop service is not running"


class ControlError(Exception):
    """Raised by the client helpers when the service cannot be reached or reports an error."""


def _silent(message, level="info"):
    pass


class ControlHandler(BaseHTTPRequestHandler):
    """Serves /cast, /stop and /status on the service side."""

    protocol_version = "HTTP/1.1"
    server_version = "diop-control/0.1"
    manager = None
    log = staticmethod(_silent)

    def do_GET(self):
        if self.path != "/status":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        try:
            result = self.manager.status()
        except Exception as error:
            self.log("diop: control /status failed: %s" % error, "error")
            result = {"ok": False, "error": str(error)}
        self._send_json(200, result)

    def do_POST(self):
        if self.path == "/cast":
            self._handle_cast()
        elif self.path == "/stop":
            self._discard_body()
            try:
                result = self.manager.stop()
            except Exception as error:
                self.log("diop: control /stop failed: %s" % error, "error")
                result = {"ok": False, "error": str(error)}
            self._send_json(200, result)
        else:
            self._discard_body()
            self._send_json(404, {"ok": False, "error": "not found"})

    def do_PUT(self):
        self._method_not_allowed()

    def do_DELETE(self):
        self._method_not_allowed()

    def log_message(self, format, *args):
        self.log("diop: control %s" % (format % args), "debug")

    def _method_not_allowed(self):
        self._discard_body()
        self._send_json(405, {"ok": False, "error": "method not allowed"})

    def _handle_cast(self):
        try:
            body = self._read_json()
            path = body.get("path")
            if not isinstance(path, str) or not path:
                self._send_json(400, {"ok": False, "error": "missing path"})
                return
            title = body.get("title")
            if title is not None and not isinstance(title, str):
                self._send_json(400, {"ok": False, "error": "invalid title"})
                return
            start_time = body.get("start_time", 0.0)
            if (isinstance(start_time, bool) or not isinstance(start_time, (int, float))
                    or not math.isfinite(start_time) or start_time < 0):
                self._send_json(400, {"ok": False, "error": "invalid start_time"})
                return
            duration = body.get("duration")
            if duration is not None:
                if (isinstance(duration, bool) or not isinstance(duration, (int, float))
                        or not math.isfinite(duration) or duration <= 0):
                    self._send_json(400, {"ok": False, "error": "invalid duration"})
                    return
                duration = float(duration)
            result = self.manager.cast(path, title=title, start_time=float(start_time),
                                       duration=duration)
        except Exception as error:
            self.log("diop: control /cast failed: %s" % error, "error")
            result = {"ok": False, "error": str(error)}
        self._send_json(200, result)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("request body is not a JSON object")
        return data

    def _discard_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > 0:
            self.rfile.read(length)

    def _send_json(self, code, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ControlServer:
    """The service-side ThreadingHTTPServer bound to 127.0.0.1:0."""

    def __init__(self, manager, log=None, host="127.0.0.1"):
        self.manager = manager
        self._log = log or _silent
        handler = type("BoundControlHandler", (ControlHandler,), {
            "manager": manager,
            "log": staticmethod(self._log),
        })
        self._httpd = ThreadingHTTPServer((host, 0), handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        self._thread = None
        self._stopped = False

    def start(self):
        if self._thread is not None or self._stopped:
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="diop-control", daemon=True)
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


def _network_message(reason):
    if isinstance(reason, ConnectionRefusedError) or "refused" in str(reason).lower():
        return SERVICE_NOT_RUNNING
    return "Diop service request failed: %s" % (reason,)


def _control_port(control_json_path):
    try:
        with open(control_json_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        raise ControlError(SERVICE_NOT_RUNNING)
    port = data.get("port") if isinstance(data, dict) else None
    if not isinstance(port, int) or isinstance(port, bool) or port <= 0:
        raise ControlError(SERVICE_NOT_RUNNING)
    return port


def _request(control_json_path, method, path, payload, timeout):
    port = _control_port(control_json_path)
    url = "http://127.0.0.1:%d%s" % (port, path)
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        body = error.read()
        raise ControlError(_error_text(body) or "Diop service error: HTTP %d" % error.code)
    except urllib.error.URLError as error:
        raise ControlError(_network_message(error.reason))
    except OSError as error:
        raise ControlError(_network_message(error))
    try:
        result = json.loads(body.decode("utf-8"))
    except ValueError:
        raise ControlError("Diop service returned an invalid response")
    if not isinstance(result, dict):
        raise ControlError("Diop service returned an invalid response")
    return result


def _error_text(body):
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:
        return None
    if isinstance(data, dict):
        return data.get("error")
    return None


def cast_url(path, title=None, start_time=None, duration=None, art=None):
    """Return the plugin:// URL that casts path, with its optional metadata parameters."""
    params = {"mode": "cast", "path": path}
    if title:
        params["title"] = title
    if start_time:
        params["start_time"] = "%.3f" % start_time
    if duration:
        params["duration"] = "%.3f" % duration
    for key in sorted(art or {}):
        value = (art or {}).get(key)
        if isinstance(value, str) and value:
            params["art." + key] = value
    return const.PLUGIN_URL + "?" + urllib.parse.urlencode(params)


def cast_path(control_json_path, path, title=None, start_time=0.0, duration=None):
    """Ask the service to cast path at start_time; return the reply or raise ControlError."""
    payload = {"path": path, "title": title, "start_time": start_time, "duration": duration}
    result = _request(control_json_path, "POST", "/cast", payload, const.CAST_REQUEST_TIMEOUT)
    if not result.get("ok"):
        raise ControlError(result.get("error") or "Diop could not start the cast")
    return result


def stop_cast(control_json_path):
    """Ask the service to stop the active cast; return the reply or raise ControlError."""
    result = _request(control_json_path, "POST", "/stop", None, const.STOP_REQUEST_TIMEOUT)
    if not result.get("ok"):
        raise ControlError(result.get("error") or "Diop could not stop the cast")
    return result
