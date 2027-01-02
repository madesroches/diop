"""Constants shared by the diop add-on modules."""

import os

ADDON_ID = "plugin.video.diop"
ADDON_NAME = "Diop"
USER_AGENT = "diop/0.1"
# The add-on's one cast action lives under this URL prefix: mode=cast&path=...
PLUGIN_URL = "plugin://" + ADDON_ID + "/"

# Cast v2 identifiers and namespaces.
SENDER_ID = "sender-0"
RECEIVER_ID = "receiver-0"
NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"

DEFAULT_MEDIA_RECEIVER = "CC1AD845"
DEFAULT_CAST_PORT = 8009

# Timings, in seconds.
HEARTBEAT_INTERVAL = 5.0
HEARTBEAT_TIMEOUT = 15.0
CONNECT_TIMEOUT = 5.0
RECEIVER_STATUS_TIMEOUT = 10.0
MEDIA_STATUS_TIMEOUT = 15.0
STOP_TIMEOUT = 5.0
RECEIVER_STOP_TIMEOUT = 3.0
# One media transport request (PLAY/PAUSE) mirrored onto the receiver.
MEDIA_COMMAND_TIMEOUT = 5.0
# /cast blocks while ffprobe classifies the file and the receiver launches and loads it:
# ffprobe 15 s + connect 5-10 s + the previous cast stopping 8 s + launch 10 s + LOAD 15 s,
# plus a failed start's receiver STOP 3 s.
CAST_REQUEST_TIMEOUT = 75.0
STOP_REQUEST_TIMEOUT = 10.0
FFPROBE_TIMEOUT = 15.0

# Settings defaults.
DEFAULT_DEVICE_HOST = "192.168.2.157"
DEFAULT_DEVICE_NAME = "Salle de séjour"
DEFAULT_FFMPEG = "ffmpeg"

# The receiver-documented container types plus .mov (an MP4-family guess) and .mkv, which is
# undocumented but was measured playing on the Streamer.
MIME_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".ts": "video/mp2t",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
}
DEFAULT_CONTENT_TYPE = "application/octet-stream"

# The silent stub stream Kodi plays while a cast runs: 8-bit unsigned mono PCM WAV at 8000 Hz,
# so one second of duration is 8000 bytes of 0x80 fill after the 44-byte header.
STUB_SAMPLE_RATE = 8000
STUB_CONTENT_TYPE = "audio/wav"
STUB_NAME = "stub.wav"
# Every extension the add-on lists and classifies: what it can cast as-is.
LIBRARY_EXTENSIONS = frozenset(MIME_TYPES)

# Session states.
STATE_IDLE = "idle"
STATE_CONNECTING = "connecting"
STATE_LAUNCHING = "launching"
STATE_LOADING = "loading"
STATE_PLAYING = "playing"
STATE_BUFFERING = "buffering"
STATE_PAUSED = "paused"
STATE_STOPPING = "stopping"
STATE_FAILED = "failed"

# The UPnP MediaRenderer bridge: a fixed friendly name because the user writes it into
# playercorefactory.xml, and the device and service identities Kodi's UPnP controller discovers.
RENDERER_FRIENDLY_NAME = "Diop (living-room TV)"
RENDERER_DEVICE_TYPE = "urn:schemas-upnp-org:device:MediaRenderer:1"
RENDERER_SERVICE_TYPES = {
    "AVTransport": "urn:schemas-upnp-org:service:AVTransport:1",
    "ConnectionManager": "urn:schemas-upnp-org:service:ConnectionManager:1",
    "RenderingControl": "urn:schemas-upnp-org:service:RenderingControl:1",
}
RENDERER_SERVICE_IDS = {
    "AVTransport": "urn:upnp-org:serviceId:AVTransport",
    "ConnectionManager": "urn:upnp-org:serviceId:ConnectionManager",
    "RenderingControl": "urn:upnp-org:serviceId:RenderingControl",
}
# GENA subscription lifetime in seconds; also the CACHE-CONTROL max-age of ssdp:alive.
RENDERER_SUBSCRIPTION_TIMEOUT = 1800
RENDERER_ALIVE_INTERVAL = 20.0
RENDERER_POLL_INTERVAL = 0.5
# What the renderer's ConnectionManager advertises as SinkProtocolInfo: the wildcard entry (the
# 4th field * is what Platinum's ProtocolInfo match needs to match Kodi's DLNA.ORG_PN resource)
# plus one entry per media type the add-on serves and the audio types the receiver documents.
RENDERER_SINK_PROTOCOL_INFO = ",".join(
    ["http-get:*:*:*"]
    + ["http-get:*:%s:*" % content_type
       for content_type in sorted(set(MIME_TYPES.values()) | {"audio/mpeg", "audio/wav"})]
)

# CONNECT payloads sent to receiver-0 and to the app transport.
CONNECT_PAYLOAD = {
    "type": "CONNECT",
    "origin": {},
    "userAgent": USER_AGENT,
    "senderInfo": {
        "sdkType": 2,
        "version": "15.605.1",
        "browserVersion": "44.0.2403.130",
        "platform": 4,
        "connectionType": 1,
    },
}
BARE_CONNECT_PAYLOAD = {"type": "CONNECT"}


def content_type_for(name):
    """Return the MIME type for a file name, or the octet-stream default."""
    extension = os.path.splitext(name)[1].lower()
    return MIME_TYPES.get(extension, DEFAULT_CONTENT_TYPE)


def effective_player_state(status):
    """Return the player state to act on for one MEDIA_STATUS entry.

    The Streamer's Default Media Receiver answers LOAD with a top-level playerState of
    IDLE while extendedStatus.playerState is LOADING (no idleReason). Trust the
    extendedStatus state in that contradiction, and only when no idleReason was given.
    """
    player_state = status.get("playerState")
    if player_state != "IDLE" or status.get("idleReason") is not None:
        return player_state
    extended = (status.get("extendedStatus") or {}).get("playerState")
    if extended and extended != "IDLE":
        return extended
    return player_state
