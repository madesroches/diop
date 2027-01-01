"""Diop plugin source: lists the library directory and casts the chosen file."""

import os
import sys
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resources", "lib"))

import xbmcgui
import xbmcplugin

import kodi
import library
from control import ControlError, cast_file, stop_cast


def _param(params, name, default=None):
    values = params.get(name)
    return values[0] if values else default


def _list(handle, base_url, library_dir):
    if not library.usable_dir(library_dir):
        kodi.notify("Set the library directory in Diop settings")
        xbmcplugin.endOfDirectory(handle)
        return
    stop_url = base_url + "?" + urllib.parse.urlencode({"mode": "stop"})
    xbmcplugin.addDirectoryItem(handle, stop_url, xbmcgui.ListItem("Stop casting"), isFolder=False)
    for name in library.list_videos(library_dir):
        play_url = base_url + "?" + urllib.parse.urlencode({"mode": "play", "file": name})
        xbmcplugin.addDirectoryItem(handle, play_url, xbmcgui.ListItem(name), isFolder=False)
    xbmcplugin.endOfDirectory(handle)


def _play(handle, name, device_name):
    control_json = kodi.control_json_path()
    try:
        if not name:
            raise ControlError("No file selected")
        cast_file(control_json, name)
        kodi.notify("Casting %s to %s" % (name, device_name))
    except ControlError as error:
        kodi.notify(str(error))
    xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())


def _stop(handle):
    control_json = kodi.control_json_path()
    try:
        stop_cast(control_json)
        kodi.notify("Stopped casting")
    except ControlError as error:
        kodi.notify(str(error))
    xbmcplugin.setResolvedUrl(handle, False, xbmcgui.ListItem())


def main():
    settings = kodi.settings()
    base_url = sys.argv[0]
    handle = int(sys.argv[1])
    raw = sys.argv[2] if len(sys.argv) > 2 else ""
    params = urllib.parse.parse_qs(raw.lstrip("?"))
    mode = _param(params, "mode", "list")
    if mode == "play":
        _play(handle, _param(params, "file"), settings["device_name"])
    elif mode == "stop":
        _stop(handle)
    else:
        _list(handle, base_url, settings["library_dir"])


if __name__ == "__main__":
    main()
