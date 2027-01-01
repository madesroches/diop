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

    xbmcaddon = sys.modules.setdefault("xbmcaddon", types.ModuleType("xbmcaddon"))
    xbmcaddon.settings = {}

    class Addon:
        def __init__(self, addon_id):
            self.addon_id = addon_id

        def getSetting(self, name):
            return xbmcaddon.settings.get(name, "")

    xbmcaddon.Addon = Addon

    xbmcgui = sys.modules.setdefault("xbmcgui", types.ModuleType("xbmcgui"))
    xbmcgui.notifications = []

    class Dialog:
        def notification(self, heading, message, time=5000, **kwargs):
            xbmcgui.notifications.append((heading, message))

    class ListItem:
        def __init__(self, label="", **kwargs):
            self.label = label

    xbmcgui.Dialog = Dialog
    xbmcgui.ListItem = ListItem

    xbmcplugin = sys.modules.setdefault("xbmcplugin", types.ModuleType("xbmcplugin"))
    xbmcplugin.directory_items = []
    xbmcplugin.resolved = []
    xbmcplugin.ended = []

    class Plugin:
        def addDirectoryItem(self, handle, url, listitem, isFolder=False):
            xbmcplugin.directory_items.append((handle, url, listitem.label, isFolder))

        def endOfDirectory(self, handle, **kwargs):
            xbmcplugin.ended.append(handle)

        def setResolvedUrl(self, handle, succeeded, listitem):
            xbmcplugin.resolved.append((handle, succeeded))

    plugin = Plugin()
    xbmcplugin.addDirectoryItem = plugin.addDirectoryItem
    xbmcplugin.endOfDirectory = plugin.endOfDirectory
    xbmcplugin.setResolvedUrl = plugin.setResolvedUrl

    xbmcvfs = sys.modules.setdefault("xbmcvfs", types.ModuleType("xbmcvfs"))
    xbmcvfs.translatePath = lambda path: path
    return xbmc
