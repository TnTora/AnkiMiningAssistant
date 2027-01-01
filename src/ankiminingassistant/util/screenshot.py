import threading
from collections import deque
from datetime import datetime, timedelta
from io import BytesIO
from queue import Empty, Queue
from time import sleep
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Signal

from util import database
from util.database import GeneralSettings, ImageSettings, imagedb, sessionsdb
from util.logging_setup import get_logger
from util.platform_util import capture_screenshot
from util.shared import RecordingContext, RecordingState

if TYPE_CHECKING:
    from collections.abc import Iterator
    from os import PathLike

    from util.platform_util import Window

logger = get_logger()

# win: "Window | None" = None

class ScreenshotSignals(QObject):
    """
    Signals to communicate with main window.

    Screenshot State: 0 - ERROR,
                      1 - TAKING SCREENSHOT,
                      2 - SUCCESS
    """

    screenshot_state = Signal(int)

signals = ScreenshotSignals()


class ImageStored:
    __slots__ = ["img_bytesIO", "time"]

    def __init__(self, img_bytesIO: BytesIO, time: datetime | None = None) -> None:
        self.img_bytesIO = img_bytesIO
        self.time = time or datetime.now()

    def __repr__(self) -> str:
        return f"ImageStored [{self.time.strftime(format="%Y-%m-%d_%H-%M-%S")}]"

    def size(self) -> int:
        return self.img_bytesIO.getbuffer().nbytes


class ImageTempStorage:

    def __init__(self) -> None:
        self.deque: deque[ImageStored] = deque()
        self.load_from_db()

    def load_from_db(self) -> None:
        for data, timestamp in imagedb.load_imgs():
            self.deque.append(ImageStored(img_bytesIO=BytesIO(data), time=datetime.fromtimestamp(timestamp)))

    def append(self, x: ImageStored) -> None:
        self.deque.append(x)
        if database.db_update_manager:
            database.db_update_manager.put(("imgs", x))
        self.trim_extra()

    def trim_extra(self) -> None:
        last_active_date = RecordingContext.last_active_date or datetime.now()
        threshold = last_active_date - RecordingContext.total_offset - GeneralSettings.storage_time_limit
        while self.deque:
            if self.deque[0].time < threshold:
                self.deque.popleft()
            else:
                break

    def __iter__(self) -> "Iterator[ImageStored]":
        return self.deque.__iter__()

    def __getitem__(self, index: int) -> ImageStored:
        return self.deque[index]

    def __len__(self) -> int:
        return self.deque.__len__()

    def __repr__(self) -> str:
        return self.deque.__repr__()


images_tmp = ImageTempStorage()
screenshot_manager: "ScreenshotManager | None" = None


def _take_screenshot(
    window: "Window | None" = None,
    screen_region: tuple[int, ...] | None = None,
    save_path: "PathLike | str | None" = None
) -> None:

    if screen_region and ImageSettings.pixel_ratio:
        # Adjust screen region based on calibration settings
        offsets = (
            ImageSettings.offsets["x"],
            ImageSettings.offsets["y"],
            ImageSettings.offsets["x"],
            ImageSettings.offsets["y"],
        )
        screen_region = tuple(int(ImageSettings.pixel_ratio*(a+b)) for a, b in zip(screen_region, offsets, strict=True))

    try:
        tmp_img = capture_screenshot(save_path, window, screen_region=screen_region, img_format=ImageSettings.format)
    except Exception as e:
        logger.exception("Screenshot failed")
        signals.screenshot_state.emit(0)
        return

    if isinstance(tmp_img, BytesIO):
        images_tmp.append(ImageStored(img_bytesIO=tmp_img))
        signals.screenshot_state.emit(2)


def take_screenshot(window: "Window | None" = None, screen_region: tuple[int, ...] | None = None) -> threading.Thread:
    screenshot_thread = threading.Thread(target=_take_screenshot, args=(window, screen_region), daemon=True)
    screenshot_thread.start()
    return screenshot_thread


class ScreenshotScheduler(threading.Thread):

    def __init__(self) -> None:
        super().__init__()
        self.tasks = Queue()
        self.timeout = ImageSettings.capture_interval+0.5
        self.stop_event = threading.Event()

    def stop_thread(self) -> None:
        self.stop_event.set()

    def schedule_screenshot(self, *args) -> None:
        self.tasks.put_nowait(args)

    def run(self) -> None:
        while True:
            try:
                args = self.tasks.get(timeout=self.timeout)
                if RecordingContext.state == RecordingState.RECORDING:
                    _take_screenshot(*args)
            except Empty:
                if self.stop_event.is_set():
                    break


class ScreenshotManager(threading.Thread):

    def __init__(self, interval: float = 1, window: "Window | None" = None, screen_region: tuple[int, ...] | None = None) -> None:
        super().__init__()
        self.stop_rec = threading.Event()
        self.interval = interval
        self.window = window
        self.screen_region = screen_region
        self.scheduler = ScreenshotScheduler()

    def stop_recording(self) -> None:
        self.stop_rec.set()
        self.scheduler.stop_thread()

    def run(self) -> None:
        self.scheduler.start()
        while True:
            signals.screenshot_state.emit(1)

            if self.stop_rec.is_set():
                break

            self.scheduler.schedule_screenshot(self.window, self.screen_region)
            sleep(self.interval)
