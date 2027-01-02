import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "lib"))

import control
import kodi


def main():
    target = kodi.listitem_target()
    if not target or not target.get("path"):
        kodi.notify("No file to cast")
        return
    kodi.run_plugin(control.cast_url(target["path"], target.get("title"),
                                     duration=target.get("duration"), art=target.get("art")))


if __name__ == "__main__":
    main()
