#!/usr/bin/env python3
"""Cast a local file to a Cast receiver without Kodi.

Answers the PoC's experiment about which CastMessage envelope fields the Streamer insists on
(the device plays local containers, including MKV, as-is; see `docs/cast-notes.md`).
"""

import argparse
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import media_server
from cast import CastClient, CastError


def log(message, level="info"):
    print(message, flush=True)


class Probe:
    """Runs its own session steps over CastClient and MediaServer."""

    def __init__(self, host, path, content_type=None, connect_payload="full", envelope="full",
                 start_time=0.0):
        self.host = host
        self.path = path
        self.name = os.path.basename(path)
        self.content_type = content_type or const.content_type_for(path)
        self.connect_payload = dict(const.BARE_CONNECT_PAYLOAD if connect_payload == "bare"
                                    else const.CONNECT_PAYLOAD)
        self.envelope = envelope
        self.start_time = start_time
        self.transport_id = None
        self.session_id = None
        self.media_session_id = None
        self.t_load_sent = None
        self.t_playing = None
        self.t_progress = None
        self.timing_logged = False
        self.receiver_status = threading.Event()
        self.idle = threading.Event()
        self.disconnected = threading.Event()
        self.server = None
        self.client = None
        self.torn_down = False

    def timing_message(self):
        base = self.t_load_sent

        def fmt(stamp):
            if stamp is None or base is None:
                return "none"
            return "%dms" % int((stamp - base) * 1000)

        return "diop: timing load->playing=%s currentTime>0=%s" % (fmt(self.t_playing), fmt(self.t_progress))

    def log_timing_once(self):
        if self.timing_logged:
            return
        self.timing_logged = True
        log(self.timing_message())

    def maybe_log_timing(self):
        if self.timing_logged or self.t_playing is None or self.t_progress is None or self.t_load_sent is None:
            return
        self.log_timing_once()

    def on_status(self, payload):
        kind = payload.get("type")
        if kind == "RECEIVER_STATUS":
            applications = (payload.get("status") or {}).get("applications") or []
            for app in applications:
                if app.get("appId") == const.DEFAULT_MEDIA_RECEIVER:
                    self.transport_id = app.get("transportId")
                    self.session_id = app.get("sessionId")
                    log("receiver app sessionId=%s transportId=%s" % (self.session_id, self.transport_id))
                    self.receiver_status.set()
                    return
            log("RECEIVER_STATUS without %s: %s" % (const.DEFAULT_MEDIA_RECEIVER, json.dumps(payload)))
            return
        if kind == "MEDIA_STATUS":
            elapsed = ""
            if self.t_load_sent is not None:
                elapsed = " +%dms" % int((time.monotonic() - self.t_load_sent) * 1000)
            log("MEDIA_STATUS%s %s" % (elapsed, json.dumps(payload)))
            for status in (payload.get("status") or []):
                if status.get("mediaSessionId") is not None and self.media_session_id is None:
                    self.media_session_id = status["mediaSessionId"]
                player_state = const.effective_player_state(status)
                current_time = status.get("currentTime") or 0
                if player_state != status.get("playerState"):
                    log("ignoring media IDLE: extendedStatus playerState=%s" % player_state)
                if player_state == "PLAYING" and self.t_playing is None:
                    self.t_playing = time.monotonic()
                if current_time > 0 and self.t_progress is None:
                    self.t_progress = time.monotonic()
                self.maybe_log_timing()
                if player_state == "IDLE":
                    log("media idle reason=%s" % status.get("idleReason"))
                    self.idle.set()

    def on_disconnect(self, reason):
        log("connection lost: %s" % reason)
        self.disconnected.set()

    def run(self):
        lan_ip = media_server.resolve_lan_ip("", self.host)
        self.server = media_server.MediaServer(self.path, lan_ip, content_type=self.content_type, log=log)
        self.server.start()
        content_id = "http://%s:%d%s" % (lan_ip, self.server.port, self.server.url_path)
        log("serving %s as %s" % (self.path, content_id))
        self.client = CastClient(self.host, envelope=self.envelope, on_status=self.on_status,
                                 on_disconnect=self.on_disconnect, log=log)
        self.client.connect()
        log("connected to %s:%d (envelope=%s, connect-payload=%s)"
            % (self.host, const.DEFAULT_CAST_PORT, self.envelope, "bare" if "senderInfo" not in self.connect_payload else "full"))
        self.client.send(const.RECEIVER_ID, const.NS_CONNECTION, self.connect_payload)
        launch_deadline = time.monotonic() + const.RECEIVER_STATUS_TIMEOUT
        reply = self.client.request(const.RECEIVER_ID, const.NS_RECEIVER,
                                    {"type": "LAUNCH", "appId": const.DEFAULT_MEDIA_RECEIVER},
                                    const.RECEIVER_STATUS_TIMEOUT)
        if reply.get("type") == "LAUNCH_ERROR":
            raise CastError("LAUNCH failed: %s" % (reply.get("reason") or "unknown error"))
        remaining = max(0.0, launch_deadline - time.monotonic())
        if not self.receiver_status.is_set() and remaining > 0:
            self.receiver_status.wait(remaining)
        if not self.receiver_status.is_set():
            raise CastError("no RECEIVER_STATUS for %s within %.0fs"
                            % (const.DEFAULT_MEDIA_RECEIVER, const.RECEIVER_STATUS_TIMEOUT))
        self.client.send(self.transport_id, const.NS_CONNECTION, self.connect_payload)
        self.t_load_sent = time.monotonic()
        reply = self.client.request(self.transport_id, const.NS_MEDIA, {
            "type": "LOAD",
            "media": {
                "contentId": content_id,
                "contentType": self.content_type,
                "streamType": "BUFFERED",
                "metadata": {"metadataType": 0, "title": self.name},
            },
            "autoplay": True,
            "currentTime": self.start_time,
        }, const.MEDIA_STATUS_TIMEOUT)
        log("LOAD acknowledged: %s" % json.dumps(reply))
        log("playing; press Ctrl-C to stop")
        try:
            while not self.idle.is_set() and not self.disconnected.is_set():
                time.sleep(0.2)
        except KeyboardInterrupt:
            log("interrupted")
        self.teardown()

    def teardown(self):
        if self.torn_down:
            return
        self.torn_down = True
        try:
            if self.client is not None:
                if self.media_session_id is not None:
                    try:
                        self.client.request(self.transport_id, const.NS_MEDIA,
                                            {"type": "STOP", "mediaSessionId": self.media_session_id},
                                            const.STOP_TIMEOUT)
                    except Exception as error:
                        log("media STOP failed: %s" % error)
                if self.session_id:
                    try:
                        self.client.request(const.RECEIVER_ID, const.NS_RECEIVER,
                                            {"type": "STOP", "sessionId": self.session_id},
                                            const.RECEIVER_STOP_TIMEOUT)
                    except Exception as error:
                        log("receiver STOP failed: %s" % error)
        finally:
            self.log_timing_once()
            if self.server is not None:
                self.server.stop()
            if self.client is not None:
                self.client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Cast one local file to a Cast receiver.")
    parser.add_argument("host", help="receiver address, for example 192.168.2.157")
    parser.add_argument("file", help="path of the file to cast")
    parser.add_argument("--content-type", default=None,
                        help="contentType to advertise (the Streamer ignores it; defaults to the "
                             "file extension's type)")
    parser.add_argument("--connect-payload", choices=("full", "bare"), default="full",
                        help="CONNECT payload: full senderInfo or bare type only")
    parser.add_argument("--envelope", choices=("full", "minimal"), default="full",
                        help="CastMessage envelope: minimal omits protocol_version and payload_type")
    parser.add_argument("--start-time", type=float, default=0.0, metavar="SECONDS",
                        help="send LOAD currentTime at this offset, to measure resuming mid-file")
    args = parser.parse_args(argv)
    probe = Probe(args.host, args.file, content_type=args.content_type,
                  connect_payload=args.connect_payload, envelope=args.envelope,
                  start_time=args.start_time)
    try:
        probe.run()
    except CastError as error:
        log("cast failed: %s" % error)
        probe.teardown()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
