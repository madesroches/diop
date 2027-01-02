"""Diop service: owns the media HTTP server and the Cast session, driven over loopback HTTP."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resources", "lib"))

import xbmc

import kodi
from control import ControlServer
from session import SessionManager


def _write_control_json(path, port):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"port": port}, handle)


def _remove_control_json(path):
    try:
        os.remove(path)
    except OSError:
        pass


def main():
    kodi.ensure_addon_data_dir()
    settings = kodi.settings()
    bridge = kodi.KodiPlayerBridge(kodi.log)
    manager = SessionManager(settings["library_dir"], settings["device_host"],
                             bind_host=settings["bind_host"], log=kodi.log,
                             ffmpeg=settings["ffmpeg_path"],
                             roots=lambda: kodi.cast_roots(settings["library_dir"]),
                             kodi_player=bridge)
    bridge.set_handler(manager.kodi_event)
    server = ControlServer(manager, log=kodi.log)
    control_json = kodi.control_json_path()
    server.start()
    _write_control_json(control_json, server.port)
    kodi.log("diop: service started, control port %d" % server.port)
    try:
        xbmc.Monitor().waitForAbort()
    finally:
        kodi.log("diop: service stopping")
        try:
            manager.stop()
        except Exception as error:
            kodi.log("diop: stopping the active cast failed: %s" % error, "error")
        try:
            server.stop()
        except Exception as error:
            kodi.log("diop: stopping the control server failed: %s" % error, "error")
        _remove_control_json(control_json)


if __name__ == "__main__":
    main()
