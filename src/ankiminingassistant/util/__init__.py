import sys

__all__ = ["anki", "audio", "database", "platform_util", "screenshot", "sockets"]

from . import anki, audio, database, platform_util, screenshot, sockets

if sys.platform == "linux":
    pass
elif sys.platform == "darwin":
    __all__ += ["AggregateDevice"]
    from . import AggregateDevice
elif sys.platform == "win32":
    pass
else:
    msg = f"No support for {sys.platform} yet"
    raise NotImplementedError(msg)
