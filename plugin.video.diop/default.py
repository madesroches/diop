"""Diop plugin source: lists the library directory and casts the chosen file."""

import math
import os
import sys
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resources", "lib"))

import xbmcgui
import xbmcplugin

import const
import control
import kodi
import library

ART_PREFIX = "art."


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


def _parse_duration(value):
    """Return the duration in seconds, or None when the value is not a positive number."""
    if value is None:
        return None
    try:
        duration = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(duration) or duration <= 0:
        return None
    return duration


def _parse_art(params):
    """Return the art.<key> query parameters as a {key: url} dict."""
    art = {}
    for name, values in params.items():
        if not name.startswith(ART_PREFIX):
            continue
        key = name[len(ART_PREFIX):]
        value = values[0] if values else None
        if key and isinstance(value, str) and value:
            art[key] = value
    return art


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


def _cast(handle, settings, path, title, start_time, duration=None):
    """Ask the service to cast path; notify the outcome and return the reply or None."""
    name = title or library.display_name(path)
    try:
        with kodi.progress("Preparing %s…" % name):
            reply = control.cast_path(kodi.control_json_path(), path, title=title,
                                      start_time=start_time, duration=duration)
    except control.ControlError as error:
        kodi.notify(str(error))
        _finish(handle)
        return None
    kodi.notify("Casting %s to %s" % (name, settings["device_name"]))
    return reply


def _stub_art(art):
    """Return the art to give the stub listitem: the URL's art, else Kodi's listitem art."""
    values = _clean_art(art)
    if values:
        return values
    target = kodi.listitem_target()
    if not isinstance(target, dict):
        return None
    return _clean_art(target.get("art")) or None


def _clean_art(art):
    if not isinstance(art, dict):
        return {}
    return {key: value for key, value in art.items() if isinstance(value, str) and value}


def _start_stub(handle, reply, path, title, duration=None, art=None):
    """Give Kodi a player for the cast: resolve (or play) a listitem pointing at the stub."""
    stub_url = reply.get("stub_url") if isinstance(reply, dict) else None
    if not stub_url:
        _finish(handle)
        return
    resolved_title = title or library.display_name(path)
    item = xbmcgui.ListItem(resolved_title)
    item.setPath(stub_url)
    item.setMimeType(const.STUB_CONTENT_TYPE)
    info_tag = item.getVideoInfoTag()
    if info_tag is not None:
        info_tag.setTitle(resolved_title)
        stub_duration = reply.get("duration")
        if stub_duration is None:
            stub_duration = duration
        if stub_duration:
            info_tag.setDuration(int(round(stub_duration)))
    resolved_art = _stub_art(art)
    if resolved_art:
        item.setArt(resolved_art)
    if handle >= 0:
        xbmcplugin.setResolvedUrl(handle, True, item)
    else:
        kodi.play_item(stub_url, item)


def _cast_current(handle, settings):
    target = kodi.playing_target()
    if not target or not target.get("path"):
        kodi.notify("Nothing is playing")
        _finish(handle)
        return
    path = target["path"]
    title = target.get("title")
    duration = target.get("duration")
    reply = _cast(handle, settings, path, title, target.get("start_time") or 0.0,
                  duration=duration)
    if reply is None:
        return
    kodi.stop_player(target.get("player_id"))
    _start_stub(handle, reply, path, title, duration)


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
        raw_duration = _param(params, "duration")
        duration = _parse_duration(raw_duration)
        if raw_duration is not None and duration is None:
            kodi.notify("Invalid duration")
            _finish(handle)
            return
        path = _param(params, "path")
        title = _param(params, "title")
        reply = _cast(handle, settings, path, title, start_time, duration=duration)
        if reply is not None:
            _start_stub(handle, reply, path, title, duration, _parse_art(params))
    elif mode == "cast-current":
        _cast_current(handle, settings)
    elif mode == "stop":
        _stop(handle)
    else:
        _list(handle, base_url, settings["library_dir"])


if __name__ == "__main__":
    main()
