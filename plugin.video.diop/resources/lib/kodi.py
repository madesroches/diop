"""The only lib module that touches xbmc*: settings, logging, notifications, add-on data."""

import os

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
