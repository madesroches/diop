"""Diop plugin source: lists the library directory and casts the chosen file."""

import math
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resources", "lib"))

import xbmcgui
import xbmcplugin

import control
import kodi
import library


def _param(params, name, default=None):
    values = params.get(name)
    return values[0] if values else default


def _parse_start_time(value):
    """Return the non-negative offset in seconds, or None when the value is not one."""
    if value is None:
        return 0.0
    try:
        start_time = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(start_time) or start_time < 0:
        return None
    return start_time


def _finish(handle):
    """Tell Kodi the plugin entry point is done; RunPlugin and Player.Open pass no handle."""
    if handle >= 0:
        xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())


def _list(handle, base_url, library_dir):
    if not library.usable_dir(library_dir):
        kodi.notify("Set the library directory in Diop settings")
        xbmcplugin.endOfDirectory(handle)
        return
    stop_url = base_url + "?" + urllib.parse.urlencode({"mode": "stop"})
    xbmcplugin.addDirectoryItem(handle, stop_url, xbmcgui.ListItem("Stop casting"), isFolder=False)
    for name in library.list_videos(library_dir):
        try:
            path = library.resolve_file(library_dir, name)
        except ValueError as error:
            kodi.log("diop: skipping %r: %s" % (name, error), "debug")
            continue
        xbmcplugin.addDirectoryItem(handle, control.cast_url(path), xbmcgui.ListItem(name),
                                    isFolder=False)
    xbmcplugin.endOfDirectory(handle)


def _cast(handle, settings, path, title, start_time):
    """Ask the service to cast path; notify the outcome and return whether it started."""
    name = title or (os.path.basename(path) if isinstance(path, str) and path else path)
    try:
        control.cast_path(kodi.control_json_path(), path, title=title, start_time=start_time)
        kodi.notify("Casting %s to %s" % (name, settings["device_name"]))
        started = True
    except control.ControlError as error:
        kodi.notify(str(error))
        started = False
    _finish(handle)
    return started


def _cast_current(handle, settings):
    target = kodi.playing_target()
    if not target or not target.get("path"):
        kodi.notify("Nothing is playing")
        _finish(handle)
        return
    if _cast(handle, settings, target["path"], target.get("title"), target.get("start_time") or 0.0):
        kodi.stop_player(target.get("player_id"))


def _stop(handle):
    control_json = kodi.control_json_path()
    try:
        control.stop_cast(control_json)
        kodi.notify("Stopped casting")
    except control.ControlError as error:
        kodi.notify(str(error))
    _finish(handle)


def main():
    settings = kodi.settings()
    base_url = sys.argv[0]
    handle = int(sys.argv[1])
    raw = sys.argv[2] if len(sys.argv) > 2 else ""
    params = urllib.parse.parse_qs(raw.lstrip("?"))
    mode = _param(params, "mode", "list")
    if mode == "cast":
        start_time = _parse_start_time(_param(params, "start_time"))
        if start_time is None:
            kodi.notify("Invalid start time")
            _finish(handle)
            return
        _cast(handle, settings, _param(params, "path"), _param(params, "title"), start_time)
    elif mode == "cast-current":
        _cast_current(handle, settings)
    elif mode == "stop":
        _stop(handle)
    else:
        _list(handle, base_url, settings["library_dir"])


if __name__ == "__main__":
    main()
