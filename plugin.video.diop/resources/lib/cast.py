"""Cast v2 client: TLS framing, request/reply slots, reader and heartbeat threads."""

import json
import socket
import ssl
import struct
import threading
import time

import const
import proto

FRAME_LENGTH = struct.Struct(">I")
MAX_FRAME_SIZE = 1 << 20

# Reply payload types a request() call expects for a given (namespace, request type).
EXPECTED_REPLIES = {
    (const.NS_MEDIA, "LOAD"): ("MEDIA_STATUS",),
    (const.NS_MEDIA, "STOP"): ("MEDIA_STATUS",),
    (const.NS_MEDIA, "PLAY"): ("MEDIA_STATUS",),
    (const.NS_MEDIA, "PAUSE"): ("MEDIA_STATUS",),
    (const.NS_MEDIA, "SEEK"): ("MEDIA_STATUS",),
    (const.NS_RECEIVER, "STOP"): ("RECEIVER_STATUS",),
}

STATUS_TYPES = ("RECEIVER_STATUS", "MEDIA_STATUS")


class CastError(Exception):
    """Raised for connection, protocol and receiver errors."""


def frame_message(source_id, destination_id, namespace, payload, envelope="full"):
    """Build a length-prefixed CastMessage frame; payload is a dict or a JSON string."""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    body = proto.encode(source_id, destination_id, namespace, text, envelope=envelope)
    return FRAME_LENGTH.pack(len(body)) + body


class CastClient:
    """One TLS connection to a Cast receiver."""

    def __init__(self, host, port=const.DEFAULT_CAST_PORT, envelope="full", on_status=None,
                 on_disconnect=None, log=None):
        if envelope not in proto.ENVELOPES:
            raise ValueError("unknown envelope: %r" % (envelope,))
        self.host = host
        self.port = port
        self.envelope = envelope
        self.on_status = on_status
        self.on_disconnect = on_disconnect
        self._log_fn = log

        self._sock = None
        self._send_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending = {}
        self._next_request_id = 0
        self._last_pong = None
        self._closed = False
        self._down = False
        self._stop_event = threading.Event()
        self._disconnect_lock = threading.Lock()
        self._reader = None
        self._heartbeat = None

    def _log(self, message, level="info"):
        if self._log_fn is not None:
            self._log_fn(message, level)

    def connect(self, sock=None):
        """Open the TLS connection and start the reader and heartbeat threads.

        A sock passed in is used as-is: no TCP open and no TLS wrap (the test seam).
        """
        if sock is None:
            raw = None
            try:
                raw = socket.create_connection((self.host, self.port), const.CONNECT_TIMEOUT)
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                sock = context.wrap_socket(raw, server_hostname=self.host)
            except (OSError, ssl.SSLError, ValueError) as error:
                if raw is not None:
                    try:
                        raw.close()
                    except OSError:
                        pass
                raise CastError("could not connect to %s:%d: %s" % (self.host, self.port, error))
            sock.settimeout(None)
        self._sock = sock
        self._closed = False
        self._down = False
        self._stop_event.clear()
        self._next_request_id = 0
        self._last_pong = time.monotonic()
        self._reader = threading.Thread(target=self._reader_loop, name="diop-reader", daemon=True)
        self._heartbeat = threading.Thread(target=self._heartbeat_loop, name="diop-heartbeat", daemon=True)
        self._reader.start()
        self._heartbeat.start()

    def send(self, destination_id, namespace, payload):
        """Frame and send one CastMessage under the send lock."""
        if self._sock is None or self._down or self._closed:
            raise CastError("connection is closed")
        packet = frame_message(const.SENDER_ID, destination_id, namespace, payload, envelope=self.envelope)
        with self._send_lock:
            if self._down or self._closed:
                raise CastError("connection is closed")
            try:
                self._sock.sendall(packet)
            except (OSError, ssl.SSLError) as error:
                raise CastError("send failed: %s" % error)

    def request(self, destination_id, namespace, payload_dict, timeout):
        """Send a payload with a fresh requestId and return the reply carrying it."""
        payload = dict(payload_dict)
        with self._pending_lock:
            self._next_request_id += 1
            request_id = self._next_request_id
            payload["requestId"] = request_id
            slot = {"event": threading.Event(), "payload": None, "error": None}
            self._pending[request_id] = slot
        try:
            self.send(destination_id, namespace, payload)
            if not slot["event"].wait(timeout):
                if slot["error"]:
                    raise CastError(slot["error"])
                raise CastError("timed out after %ss waiting for the %s reply"
                                % (timeout, payload.get("type")))
            if slot["error"]:
                raise CastError(slot["error"])
            reply = slot["payload"]
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
        expected = EXPECTED_REPLIES.get((namespace, payload.get("type")))
        if expected is not None and reply.get("type") not in expected:
            reason = reply.get("reason") or reply.get("type") or "unknown error"
            raise CastError("%s failed: %s" % (payload.get("type"), reason))
        return reply

    def close(self):
        """Stop the threads and close the socket; safe to call more than once."""
        self._closed = True
        self._stop_event.set()
        self._fail_pending("connection closed")
        self._shutdown_socket()
        current = threading.current_thread()
        for thread in (self._reader, self._heartbeat):
            if thread is not None and thread is not current and thread.is_alive():
                thread.join(timeout=2.0)

    def _shutdown_socket(self):
        sock = self._sock
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError):
            pass
        try:
            sock.close()
        except (OSError, AttributeError):
            pass

    def _fail_pending(self, message):
        with self._pending_lock:
            slots = list(self._pending.values())
        for slot in slots:
            if not slot["event"].is_set():
                slot["error"] = message
                slot["event"].set()

    def _handle_disconnect(self, reason):
        with self._disconnect_lock:
            if self._down or self._closed:
                return
            self._down = True
        self._log("diop: client disconnected: %s" % reason, "warning")
        self._stop_event.set()
        self._fail_pending("connection lost: %s" % reason)
        self._shutdown_socket()
        if self.on_disconnect is not None:
            try:
                self.on_disconnect(reason)
            except Exception as error:
                self._log("diop: on_disconnect failed: %s" % error, "warning")

    def _read_exact(self, size):
        chunks = []
        remaining = size
        while remaining > 0:
            data = self._sock.recv(remaining)
            if not data:
                return None
            chunks.append(data)
            remaining -= len(data)
        return b"".join(chunks)

    def _reader_loop(self):
        reason = "connection closed by receiver"
        try:
            while not self._closed and not self._down:
                header = self._read_exact(4)
                if header is None:
                    break
                length = FRAME_LENGTH.unpack(header)[0]
                if length > MAX_FRAME_SIZE:
                    reason = "frame too large: %d bytes" % length
                    break
                body = self._read_exact(length)
                if body is None:
                    break
                self._dispatch(body)
        except (OSError, ssl.SSLError) as error:
            reason = "socket error: %s" % error
        except Exception as error:
            reason = "reader error: %s" % error
        if not self._closed and not self._down:
            self._handle_disconnect(reason)

    def _dispatch(self, body):
        try:
            fields = proto.decode(body)
        except proto.ProtoError as error:
            self._log("diop: undecodable CastMessage: %s" % error, "warning")
            return
        namespace = fields.get(proto.FIELD_NAMESPACE)
        if isinstance(namespace, bytes):
            namespace = namespace.decode("utf-8", "replace")
        text = fields.get(proto.FIELD_PAYLOAD_UTF8)
        if not text:
            self._log("diop: frame without payload_utf8", "debug")
            return
        try:
            payload = json.loads(text)
        except ValueError as error:
            self._log("diop: payload is not valid JSON: %s" % error, "warning")
            return
        if not isinstance(payload, dict):
            self._log("diop: payload is not a JSON object", "debug")
            return
        kind = payload.get("type")
        if namespace == const.NS_HEARTBEAT and kind == "PONG":
            self._last_pong = time.monotonic()
            return
        handled = False
        if kind in STATUS_TYPES:
            handled = True
            if self.on_status is not None:
                try:
                    self.on_status(payload)
                except Exception as error:
                    self._log("diop: on_status failed: %s" % error, "warning")
        request_id = payload.get("requestId")
        if isinstance(request_id, int) and not isinstance(request_id, bool):
            with self._pending_lock:
                slot = self._pending.get(request_id)
            if slot is not None:
                handled = True
                slot["payload"] = payload
                slot["event"].set()
        if not handled:
            self._log("diop: unhandled message in %s: %s" % (namespace, text), "info")

    def _heartbeat_loop(self):
        while not self._stop_event.wait(const.HEARTBEAT_INTERVAL):
            if self._closed or self._down:
                return
            if time.monotonic() - self._last_pong >= const.HEARTBEAT_TIMEOUT:
                self._handle_disconnect("heartbeat timeout: no PONG for %.1fs" % const.HEARTBEAT_TIMEOUT)
                return
            try:
                self.send(const.RECEIVER_ID, const.NS_HEARTBEAT, {"type": "PING"})
            except CastError as error:
                self._log("diop: heartbeat send failed: %s" % error, "debug")
                return
