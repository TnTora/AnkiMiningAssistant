import sys
from os import getenv
from pathlib import Path

from util.logging_setup import add_file_handler_to_logger

platform = sys.platform
is_wayland = False

config_base = getenv("APPDATA") or getenv("XDG_CONFIG_HOME") or "~/.config"
config_path = Path(config_base).expanduser() / "AnkiMiningAssistant"
config_path.mkdir(parents=True, exist_ok=True)

add_file_handler_to_logger(config_path)

if platform == "linux":

    is_wayland = (
        "wayland" in getenv("WAYLAND_DISPLAY", "").lower()
        or "wayland" in getenv("XDG_SESSION_TYPE", "").lower()
    )

    if is_wayland:
        from .wayland import *
    else:
        from .x11 import *

elif platform == "darwin":

    from .mac import *

elif platform == "win32":

    from .win import *

else:
    msg = f"AnkiMiningAssistant does not support {platform}"
    raise NotImplementedError(msg)
