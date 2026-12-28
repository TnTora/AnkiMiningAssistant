from typing import TYPE_CHECKING, Literal, Protocol, TypedDict

if TYPE_CHECKING:
    from util.audio import AudioInterval, InactiveInterval
    from util.screenshot import ImageStored
    from util.sockets import LineStored


class AudioInputDevice(Protocol):
    name: str
    channels: int

class DBPendingUpdates(TypedDict):
    audio: list["AudioInterval"]
    inactive_intervals: list["InactiveInterval"]
    imgs: list["ImageStored"]
    lines: list["LineStored"]


class Session(TypedDict):
    AppName: str
    WindowTitle: str
    continuous_recording: bool
    auto_update: bool
    open_in_browser: bool
    preview_note: bool
    use_screen_region: bool
    monitor_last_note: bool
    screen_region: tuple[int, ...]

SessionKeys = Literal[
    "AppName",
    "WindowTitle",
    "continuous_recording",
    "auto_update",
    "open_in_browser",
    "preview_note",
    "monitor_last_note",
    "use_screen_region",
    "screen_region",
]

SessionKeysBool = Literal[
    "continuous_recording",
    "auto_update",
    "open_in_browser",
    "preview_note",
    "monitor_last_note",
    "use_screen_region",
]
