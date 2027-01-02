"""Diop service: owns the media HTTP server and the Cast session, driven over loopback HTTP."""

import json
import os
import socket
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "resources", "lib"))

import xbmc

import const
import kodi
import media_server
from control import ControlServer
from renderer import MediaRenderer, RendererServer
from session import SessionManager
from ssdp import SsdpResponder


def _write_control_json(path, port):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"port": port}, handle)


def _remove_control_json(path):
    try:
        os.remove(path)
    except OSError:
        pass


def renderer_udn():
    """Return the renderer's UDN: one stable uuid per machine and add-on."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, socket.gethostname() + ":" + const.ADDON_ID))


def _stop_piece(piece, label):
    if piece is None:
        return
    try:
        piece.stop()
    except Exception as error:
        kodi.log("diop: stopping the %s failed: %s" % (label, error), "error")


def _start_bridge(manager, settings):
    """Start the renderer, its HTTP server and the SSDP responder; return the three."""
    lan_ip = media_server.resolve_lan_ip(settings["bind_host"], settings["device_host"])
    udn = renderer_udn()
    renderer = MediaRenderer(manager, settings["library_dir"],
                             roots=lambda: kodi.cast_roots(settings["library_dir"]),
                             ffmpeg=settings["ffmpeg_path"], notify=kodi.notify, log=kodi.log)
    server = RendererServer(renderer, lan_ip, udn=udn, log=kodi.log)
    responder = None
    try:
        renderer.start()
        server.start()
        location = "http://%s:%d/dd.xml" % (lan_ip, server.port)
        responder = SsdpResponder(udn, location, lan_ip, log=kodi.log)
        responder.start()
    except Exception:
        _stop_piece(responder, "SSDP responder")
        _stop_piece(server, "renderer server")
        _stop_piece(renderer, "renderer")
        raise
    kodi.log('diop: UPnP renderer bridge on, "%s" at %s' % (const.RENDERER_FRIENDLY_NAME, location))
    return renderer, server, responder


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

    renderer = None
    renderer_server = None
    ssdp = None
    if settings.get("upnp_bridge"):
        try:
            renderer, renderer_server, ssdp = _start_bridge(manager, settings)
        except Exception as error:
            kodi.log("diop: UPnP renderer bridge failed to start: %s" % error, "error")
            kodi.notify("Diop UPnP renderer bridge failed: %s" % error)
            renderer = renderer_server = ssdp = None

    try:
        xbmc.Monitor().waitForAbort()
    finally:
        kodi.log("diop: service stopping")
        try:
            manager.stop()
        except Exception as error:
            kodi.log("diop: stopping the active cast failed: %s" % error, "error")
        _stop_piece(ssdp, "SSDP responder")
        _stop_piece(renderer_server, "renderer server")
        _stop_piece(renderer, "renderer")
        try:
            server.stop()
        except Exception as error:
            kodi.log("diop: stopping the control server failed: %s" % error, "error")
        _remove_control_json(control_json)


if __name__ == "__main__":
    main()
