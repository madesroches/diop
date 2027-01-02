"""The fake xbmc* modules shared by the entry-point and kodi tests.

Tests reach a JSON-RPC reply by putting it in `xbmc.replies` under the method name; any other
method gets a null-result reply.
"""

import json
import sys
import types

NULL_REPLY = '{"jsonrpc": "2.0", "result": null, "id": 1}'


def install():
    """Install the fake xbmc* modules and reset what they record; return the fake xbmc."""
    xbmc = sys.modules.setdefault("xbmc", types.ModuleType("xbmc"))
    xbmc.LOGDEBUG, xbmc.LOGINFO, xbmc.LOGWARNING, xbmc.LOGERROR = 0, 1, 2, 3
    xbmc.logs = []
    xbmc.builtins = []
    xbmc.jsonrpc_requests = []
    xbmc.replies = {}
    xbmc.played = []
    xbmc.players = []

    def log(message, level=1):
        xbmc.logs.append((message, level))

    def executebuiltin(command):
        xbmc.builtins.append(command)

    def executeJSONRPC(request):
        payload = json.loads(request)
        xbmc.jsonrpc_requests.append(payload)
        return xbmc.replies.get(payload.get("method"), NULL_REPLY)

    xbmc.log = log
    xbmc.executebuiltin = executebuiltin
    xbmc.executeJSONRPC = executeJSONRPC

    class Player:
        def __init__(self):
            self.base_initialized = True
            xbmc.players.append(self)

        def play(self, url, listitem=None, **kwargs):
            xbmc.played.append((url, listitem))

    xbmc.Player = Player

    xbmcaddon = sys.modules.setdefault("xbmcaddon", types.ModuleType("xbmcaddon"))
    xbmcaddon.settings = {}

    class Addon:
        def __init__(self, addon_id):
            self.addon_id = addon_id

        def getSetting(self, name):
            return xbmcaddon.settings.get(name, "")

        def getSettingBool(self, name):
            value = xbmcaddon.settings.get(name, False)
            if isinstance(value, str):
                return value.strip().lower() in ("true", "1", "yes")
            return bool(value)

    xbmcaddon.Addon = Addon

    xbmcgui = sys.modules.setdefault("xbmcgui", types.ModuleType("xbmcgui"))
    xbmcgui.notifications = []
    xbmcgui.progress_dialogs = []
    # Every dialog and notification in the order it happened.
    xbmcgui.events = []

    class Dialog:
        def notification(self, heading, message, time=5000, **kwargs):
            xbmcgui.notifications.append((heading, message))
            xbmcgui.events.append(("notification", heading, message))

    class DialogProgressBG:
        def __init__(self):
            self.creates = []
            self.closes = 0
            self.finished = False
            xbmcgui.progress_dialogs.append(self)

        def create(self, heading, message):
            self.creates.append((heading, message))
            xbmcgui.events.append(("progress-create", heading, message))

        def close(self):
            self.closes += 1
            xbmcgui.events.append(("progress-close",))

        def isFinished(self):
            return self.finished

    class InfoTag:
        def __init__(self):
            self.title = None
            self.duration = None

        def setTitle(self, title):
            self.title = title

        def setDuration(self, duration):
            self.duration = duration

        def getTitle(self):
            return self.title

        def getDuration(self):
            return self.duration

    class ListItem:
        def __init__(self, label="", **kwargs):
            self.label = label
            self.path = None
            self.mime = None
            self.art = {}
            self.art_calls = []
            self.info_tag = InfoTag()

        def setPath(self, path):
            self.path = path

        def setMimeType(self, mime):
            self.mime = mime

        def getVideoInfoTag(self):
            return self.info_tag

        def setArt(self, art):
            self.art_calls.append(dict(art))
            self.art = dict(art)

        def getArt(self, key):
            # Kodi's getArt takes one key and returns one string; a no-arg call raises.
            return self.art.get(key, "")

    xbmcgui.Dialog = Dialog
    xbmcgui.DialogProgressBG = DialogProgressBG
    xbmcgui.ListItem = ListItem

    xbmcplugin = sys.modules.setdefault("xbmcplugin", types.ModuleType("xbmcplugin"))
    xbmcplugin.directory_items = []
    xbmcplugin.resolved = []
    xbmcplugin.resolved_items = []
    xbmcplugin.ended = []

    class Plugin:
        def addDirectoryItem(self, handle, url, listitem, isFolder=False):
            xbmcplugin.directory_items.append((handle, url, listitem.label, isFolder))

        def endOfDirectory(self, handle, **kwargs):
            xbmcplugin.ended.append(handle)

        def setResolvedUrl(self, handle, succeeded, listitem):
            xbmcplugin.resolved.append((handle, succeeded))
            xbmcplugin.resolved_items.append(listitem)

    plugin = Plugin()
    xbmcplugin.addDirectoryItem = plugin.addDirectoryItem
    xbmcplugin.endOfDirectory = plugin.endOfDirectory
    xbmcplugin.setResolvedUrl = plugin.setResolvedUrl

    xbmcvfs = sys.modules.setdefault("xbmcvfs", types.ModuleType("xbmcvfs"))
    xbmcvfs.translatePath = lambda path: path
    return xbmc
