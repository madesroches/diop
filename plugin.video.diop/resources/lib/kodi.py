"""The only lib module that touches xbmc*: settings, logging, notifications, add-on data."""

import json
import os
import sys

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

import const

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


def listitem_target():
    """Return {"path", "title"} for the listitem the context menu was opened on, or None."""
    item = getattr(sys, "listitem", None)
    if item is None:
        return None
    try:
        path = item.getPath()
    except Exception:
        path = None
    title = None
    try:
        info_tag = item.getVideoInfoTag()
        if info_tag is not None:
            title = info_tag.getTitle()
    except Exception:
        title = None
    if not title:
        try:
            title = item.getLabel()
        except Exception:
            title = None
    return {"path": path, "title": title or None}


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
    """Return {"player_id", "path", "title", "start_time"} of what Kodi is playing, or None."""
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
    properties = _jsonrpc("Player.GetProperties", {"playerid": player_id, "properties": ["time"]})
    time_info = properties.get("time") if isinstance(properties, dict) else None
    return {
        "player_id": player_id,
        "path": item.get("file"),
        "title": item.get("title") or item.get("label") or None,
        "start_time": _time_seconds(time_info),
    }


def stop_player(player_id):
    """Stop one of Kodi's players."""
    return _jsonrpc("Player.Stop", {"playerid": player_id})


def run_plugin(url):
    """Run a plugin:// URL through Kodi's builtin dispatcher."""
    xbmc.executebuiltin("RunPlugin(%s)" % url)
