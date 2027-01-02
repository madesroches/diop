"""The only lib module that touches xbmc*: settings, logging, notifications, add-on data."""

import json
import os
import sys
import threading

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

import const

# The art types Kodi's listitem can carry and the cast URL forwards as art.<key>.
ART_KEYS = ("thumb", "poster", "fanart", "banner", "clearlogo")

_LOG_LEVELS = {
    "debug": xbmc.LOGDEBUG,
    "info": xbmc.LOGINFO,
    "warning": xbmc.LOGWARNING,
    "error": xbmc.LOGERROR,
}


def log(message, level="info"):
    """Log a line to kodi.log at the given level."""
    xbmc.log(str(message), _LOG_LEVELS.get(level, xbmc.LOGINFO))


def notify(message, time=5000):
    """Show a Kodi notification from the Diop add-on."""
    xbmcgui.Dialog().notification(const.ADDON_NAME, str(message), time=time)


class BackgroundProgress:
    """A Kodi background progress dialog shown for one blocking request (best effort)."""

    def __init__(self, heading, message):
        self._heading = heading
        self._message = message
        self._dialog = None

    def __enter__(self):
        try:
            dialog = xbmcgui.DialogProgressBG()
            dialog.create(self._heading, self._message)
            self._dialog = dialog
        except Exception as error:
            self._dialog = None
            log("diop: background progress failed: %s" % error, "debug")
        return self

    def __exit__(self, exc_type, exc, traceback):
        dialog, self._dialog = self._dialog, None
        if dialog is None:
            return False
        try:
            dialog.close()
        except Exception as error:
            log("diop: background progress close failed: %s" % error, "debug")
        return False


def progress(message, heading=const.ADDON_NAME):
    """Return a background progress dialog that shows message until its with-block exits."""
    return BackgroundProgress(heading, message)


def settings():
    """Read the add-on settings, with the defaults applied to blank values."""
    addon = xbmcaddon.Addon(const.ADDON_ID)
    library_dir = addon.getSetting("library_dir")
    device_host = addon.getSetting("device_host") or const.DEFAULT_DEVICE_HOST
    device_name = addon.getSetting("device_name") or const.DEFAULT_DEVICE_NAME
    bind_host = addon.getSetting("bind_host")
    ffmpeg_path = addon.getSetting("ffmpeg_path")
    return {
        "library_dir": library_dir,
        "device_host": device_host,
        "device_name": device_name,
        "bind_host": bind_host,
        "ffmpeg_path": ffmpeg_path or const.DEFAULT_FFMPEG,
        "upnp_bridge": addon.getSettingBool("upnp_bridge"),
    }


def addon_data_dir():
    """Return the add-on data directory path."""
    path = xbmcvfs.translatePath("special://profile/addon_data/" + const.ADDON_ID)
    return path


def ensure_addon_data_dir():
    """Create the add-on data directory when missing."""
    path = addon_data_dir()
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
    return path


def control_json_path():
    """Return the path of the control.json file published by the service."""
    return os.path.join(addon_data_dir(), "control.json")


def _jsonrpc(method, params=None):
    """Call a Kodi JSON-RPC method and return its result, or None on an error or bad output."""
    request = {"jsonrpc": "2.0", "method": method, "id": 1}
    if params is not None:
        request["params"] = params
    try:
        reply = json.loads(xbmc.executeJSONRPC(json.dumps(request)))
    except Exception as error:
        log("diop: JSON-RPC %s failed: %s" % (method, error), "warning")
        return None
    if not isinstance(reply, dict):
        log("diop: JSON-RPC %s returned a non-object reply" % method, "warning")
        return None
    if reply.get("error"):
        log("diop: JSON-RPC %s error: %s" % (method, reply.get("error")), "warning")
        return None
    return reply.get("result")


def video_sources():
    """Return the local absolute directory paths of Kodi's video sources."""
    result = _jsonrpc("Files.GetSources", {"media": "video"})
    sources = result.get("sources") if isinstance(result, dict) else None
    if not isinstance(sources, list):
        return []
    paths = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        path = source.get("file")
        if not isinstance(path, str) or not path:
            continue
        if "://" in path or not os.path.isabs(path):
            continue
        paths.append(path)
    return paths


def cast_roots(library_dir):
    """Return the directories a cast path may live in: library_dir plus the video sources."""
    roots = []
    for root in ([library_dir] if library_dir else []) + video_sources():
        if root and root not in roots:
            roots.append(root)
    return roots


def _listitem_art(item):
    """Return the listitem's art for ART_KEYS as {key: path}, or None when it has none."""
    art = {}
    for key in ART_KEYS:
        try:
            # Kodi's getArt takes one key and returns one string.
            value = item.getArt(key)
        except Exception:
            continue
        if isinstance(value, str) and value:
            art[key] = value
    return art or None


def listitem_target():
    """Return {"path", "title", "art", "duration"} for the listitem the menu opened on, or None."""
    item = getattr(sys, "listitem", None)
    if item is None:
        return None
    try:
        path = item.getPath()
    except Exception:
        path = None
    title = None
    duration = None
    try:
        info_tag = item.getVideoInfoTag()
    except Exception:
        info_tag = None
    if info_tag is not None:
        try:
            title = info_tag.getTitle()
        except Exception:
            title = None
        try:
            value = info_tag.getDuration()
        except Exception:
            value = None
        if not isinstance(value, bool) and isinstance(value, (int, float)) and value > 0:
            duration = value
    if not title:
        try:
            title = item.getLabel()
        except Exception:
            title = None
    return {"path": path, "title": title or None, "art": _listitem_art(item),
            "duration": duration}


def _time_seconds(time_info):
    """Return a Player.GetProperties time object as seconds."""
    if not isinstance(time_info, dict):
        return 0.0

    def number(key):
        value = time_info.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0
        return value

    return (number("hours") * 3600 + number("minutes") * 60 + number("seconds")
            + number("milliseconds") / 1000.0)


def playing_target():
    """Return {"player_id", "path", "title", "start_time", "duration"} of what Kodi plays, or None."""
    players = _jsonrpc("Player.GetActivePlayers")
    if not isinstance(players, list) or not players:
        return None
    first = players[0] if isinstance(players[0], dict) else {}
    player_id = first.get("playerid")
    if player_id is None:
        return None
    item = _jsonrpc("Player.GetItem", {"playerid": player_id, "properties": ["title"]})
    item = item.get("item") if isinstance(item, dict) else None
    if not isinstance(item, dict):
        item = {}
    properties = _jsonrpc("Player.GetProperties",
                          {"playerid": player_id, "properties": ["time", "totaltime"]})
    if not isinstance(properties, dict):
        properties = {}
    total = _time_seconds(properties.get("totaltime"))
    return {
        "player_id": player_id,
        "path": item.get("file"),
        "title": item.get("title") or item.get("label") or None,
        "start_time": _time_seconds(properties.get("time")),
        "duration": total if total > 0 else None,
    }


def stop_player(player_id):
    """Stop one of Kodi's players."""
    return _jsonrpc("Player.Stop", {"playerid": player_id})


def play_item(url, listitem):
    """Start playback of url with the given listitem (the paths Kodi gave no handle to)."""
    xbmc.Player().play(url, listitem)


def run_plugin(url):
    """Run a plugin:// URL through Kodi's builtin dispatcher."""
    xbmc.executebuiltin("RunPlugin(%s)" % url)


def _no_log(message, level="info"):
    pass


class KodiPlayerBridge(xbmc.Player):
    """Kodi's player callbacks as a bridge for the Cast session: pause/resume/stop the stub."""

    def __init__(self, log=None):
        # Kodi only delivers the player callbacks to an instance whose base __init__ ran.
        xbmc.Player.__init__(self)
        self._log_fn = log or _no_log
        self._handler = None
        self._file = None
        self._lock = threading.Lock()

    def _log(self, message, level="info"):
        self._log_fn(message, level)

    def set_handler(self, callback):
        """Set the callable(kind, url) that receives this player's events."""
        self._handler = callback

    def _active_player_id(self):
        players = _jsonrpc("Player.GetActivePlayers")
        if not isinstance(players, list) or not players:
            return None
        first = players[0] if isinstance(players[0], dict) else {}
        return first.get("playerid")

    def _active_file(self, player_id):
        result = _jsonrpc("Player.GetItem", {"playerid": player_id, "properties": ["file"]})
        item = result.get("item") if isinstance(result, dict) else None
        file = item.get("file") if isinstance(item, dict) else None
        return file if isinstance(file, str) and file else None

    def _stub_player_id(self, url):
        """Return the active player's id when it holds url, else None."""
        player_id = self._active_player_id()
        if player_id is None:
            self._log("diop: kodi has no active player for the stub", "debug")
            return None
        file = self._active_file(player_id)
        if file != url:
            self._log("diop: kodi player %s is not playing the stub: %r" % (player_id, file), "debug")
            return None
        return player_id

    def pause(self, url):
        """Pause Kodi's player when it is playing url."""
        self._play_pause(url, False)

    def resume(self, url):
        """Resume Kodi's player when it is playing url."""
        self._play_pause(url, True)

    def stop(self, url):
        """Stop Kodi's player when it is playing url."""
        player_id = self._stub_player_id(url)
        if player_id is None:
            return
        _jsonrpc("Player.Stop", {"playerid": player_id})

    def _play_pause(self, url, play):
        player_id = self._stub_player_id(url)
        if player_id is None:
            return
        _jsonrpc("Player.PlayPause", {"playerid": player_id, "play": play})

    def onPlayBackStarted(self):
        file = None
        player_id = self._active_player_id()
        if player_id is not None:
            file = self._active_file(player_id)
        with self._lock:
            self._file = file

    def onAVStarted(self):
        self._deliver("started")

    def onPlayBackPaused(self):
        self._deliver("paused")

    def onPlayBackResumed(self):
        self._deliver("resumed")

    def onPlayBackStopped(self):
        self._deliver("stopped", clear=True)

    def onPlayBackEnded(self):
        self._deliver("ended", clear=True)

    def _deliver(self, kind, clear=False):
        with self._lock:
            file = self._file
            if clear:
                self._file = None
        handler = self._handler
        if handler is None or not file:
            return
        try:
            handler(kind, file)
        except Exception as error:
            self._log("diop: kodi player %s handler failed: %s" % (kind, error), "warning")
