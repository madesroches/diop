"""SSDP: the renderer's multicast announcements and its unicast M-SEARCH answers."""

import platform
import socket
import threading
import time

import const

SSDP_ADDRESS = "239.255.255.250"
SSDP_PORT = 1900
SSDP_HOST = "%s:%d" % (SSDP_ADDRESS, SSDP_PORT)
_RECV_SIZE = 4096


def _silent(message, level="info"):
    pass


def notification_types(uuid):
    """Return the six NTs the renderer announces: rootdevice, uuid, device and the services."""
    return (["upnp:rootdevice", "uuid:%s" % uuid, const.RENDERER_DEVICE_TYPE]
            + [const.RENDERER_SERVICE_TYPES[name] for name in const.RENDERER_SERVICE_TYPES])


def usn_for(uuid, nt):
    """Return the USN of nt: the uuid alone for the uuid NT, else uuid::nt."""
    uuid_nt = "uuid:%s" % uuid
    return uuid_nt if nt == uuid_nt else "%s::%s" % (uuid_nt, nt)


def _server_string():
    """Return the SERVER value: <os>/<release> UPnP/1.0 <diop's own agent>."""
    return "%s/%s UPnP/1.0 %s" % (platform.system(), platform.release(), const.USER_AGENT)


def _message(lines):
    return "\r\n".join(lines) + "\r\n\r\n"


def alive_messages(uuid, location, max_age=const.RENDERER_SUBSCRIPTION_TIMEOUT):
    """Return the ssdp:alive NOTIFY messages, one per NT."""
    server = _server_string()
    messages = []
    for nt in notification_types(uuid):
        messages.append(_message([
            "NOTIFY * HTTP/1.1",
            "HOST: " + SSDP_HOST,
            "CACHE-CONTROL: max-age=%d" % int(max_age),
            "LOCATION: " + location,
            "NT: " + nt,
            "NTS: ssdp:alive",
            "SERVER: " + server,
            "USN: " + usn_for(uuid, nt),
        ]))
    return messages


def byebye_messages(uuid):
    """Return the ssdp:byebye NOTIFY messages, one per NT, without LOCATION or CACHE-CONTROL."""
    server = _server_string()
    messages = []
    for nt in notification_types(uuid):
        messages.append(_message([
            "NOTIFY * HTTP/1.1",
            "HOST: " + SSDP_HOST,
            "NT: " + nt,
            "NTS: ssdp:byebye",
            "SERVER: " + server,
            "USN: " + usn_for(uuid, nt),
        ]))
    return messages


def search_replies(uuid, location, st, max_age=const.RENDERER_SUBSCRIPTION_TIMEOUT):
    """Return the unicast HTTP/1.1 200 OK replies for one M-SEARCH with this ST.

    One reply for a matching NT, one per NT for ssdp:all, and none for anything else.
    """
    if not isinstance(st, str) or not st:
        return []
    types = notification_types(uuid)
    if st == "ssdp:all":
        matched = types
    elif st in types:
        matched = [st]
    else:
        return []
    server = _server_string()
    replies = []
    for nt in matched:
        replies.append(_message([
            "HTTP/1.1 200 OK",
            "CACHE-CONTROL: max-age=%d" % int(max_age),
            "EXT:",
            "LOCATION: " + location,
            "SERVER: " + server,
            "ST: " + nt,
            "USN: " + usn_for(uuid, nt),
        ]))
    return replies


def _headers(text):
    """Return the header lines of an SSDP message as {lower-cased name: value}."""
    headers = {}
    for line in text.splitlines()[1:]:
        if ":" not in line:
            continue
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return headers


def parse_search(data):
    """Return the ST of an M-SEARCH datagram, or None when it is not an SSDP discovery search."""
    if isinstance(data, (bytes, bytearray)):
        text = bytes(data).decode("utf-8", "replace")
    else:
        text = str(data or "")
    lines = text.splitlines()
    if not lines or not lines[0].strip().upper().startswith("M-SEARCH "):
        return None
    headers = _headers(text)
    man = headers.get("man", "").strip().strip('"')
    if man.lower() != "ssdp:discover":
        return None
    st = headers.get("st")
    return st or None


class SsdpResponder:
    """Answers M-SEARCH requests and announces ssdp:alive every RENDERER_ALIVE_INTERVAL."""

    def __init__(self, uuid, location, lan_ip, log=None, monotonic=time.monotonic):
        self.uuid = uuid
        self.location = location
        self.lan_ip = lan_ip
        self.max_age = const.RENDERER_SUBSCRIPTION_TIMEOUT
        self._log_fn = log or _silent
        self._monotonic = monotonic or time.monotonic
        self._socket = None
        self._thread = None
        self._stopped = False
        self._stop_event = threading.Event()

    def _log(self, message, level="info"):
        self._log_fn(message, level)

    def start(self):
        """Bind UDP :1900, join the multicast group, send alive and start the responder thread."""
        if self._thread is not None or self._stopped:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.bind(("", SSDP_PORT))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.lan_ip))
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                            socket.inet_aton(SSDP_ADDRESS) + socket.inet_aton(self.lan_ip))
            sock.settimeout(0.5)
        except OSError:
            try:
                sock.close()
            except OSError:
                pass
            raise
        self._socket = sock
        self._thread = threading.Thread(target=self._loop, name="diop-ssdp", daemon=True)
        self._thread.start()
        self._send_alive()

    def stop(self):
        """Send ssdp:byebye, close the socket and join the responder thread."""
        if self._stopped:
            return
        self._stopped = True
        self._stop_event.set()
        if self._socket is not None:
            self._send_byebye()
        sock, self._socket = self._socket, None
        if sock is not None:
            try:
                sock.close()
            except OSError as error:
                self._log("diop: ssdp socket close failed: %s" % error, "debug")
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def handle_datagram(self, data, sender, send=None):
        """Answer one datagram: reply unicast to sender for an M-SEARCH; return the replies."""
        st = parse_search(data)
        if st is None:
            return []
        replies = search_replies(self.uuid, self.location, st, self.max_age)
        deliver = send or self._send_unicast
        for reply in replies:
            try:
                deliver(sender, reply)
            except Exception as error:
                self._log("diop: ssdp reply to %s failed: %s" % (sender, error), "warning")
        return replies

    def _send_multicast(self, messages):
        sock = self._socket
        if sock is None:
            return
        for message in messages:
            try:
                sock.sendto(message.encode("utf-8"), (SSDP_ADDRESS, SSDP_PORT))
            except OSError as error:
                self._log("diop: ssdp send failed: %s" % error, "warning")

    def _send_unicast(self, sender, message):
        sock = self._socket
        if sock is None:
            return
        sock.sendto(message.encode("utf-8"), sender)

    def _send_alive(self):
        self._send_multicast(alive_messages(self.uuid, self.location, self.max_age))

    def _send_byebye(self):
        self._send_multicast(byebye_messages(self.uuid))

    def _loop(self):
        next_alive = self._monotonic() + const.RENDERER_ALIVE_INTERVAL
        while not self._stop_event.is_set():
            sock = self._socket
            if sock is None:
                return
            remaining = next_alive - self._monotonic()
            try:
                sock.settimeout(min(0.5, max(0.05, remaining)))
                data, sender = sock.recvfrom(_RECV_SIZE)
            except socket.timeout:
                data = None
            except OSError:
                return
            if data is not None:
                try:
                    self.handle_datagram(data, sender)
                except Exception as error:
                    self._log("diop: ssdp request failed: %s" % error, "warning")
            if self._monotonic() >= next_alive:
                self._send_alive()
                next_alive = self._monotonic() + const.RENDERER_ALIVE_INTERVAL
