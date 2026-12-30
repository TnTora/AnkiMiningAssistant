import asyncio
import json
import threading
from collections import deque
from collections.abc import Iterator
from datetime import datetime, timedelta

import shiboken6
import websockets
from PySide6.QtCore import QObject, Signal

from util import audio, database, screenshot
from util.database import GeneralSettings, linedb
from util.logging_setup import get_logger
from util.platform_util import Window
from util.shared import RecordingContext

logger = get_logger()

ws_server: "WebsocketManagerThread | None" = None
selected_idxs: tuple[int, ...] = ()


class SocketsSignals(QObject):
    """
    Signals to communicate with main window.

    State: 0 - stopped,
           1 - started but not connected,
           2 - connected
    """

    ws_state = Signal(int)
    listener_state = Signal(str, int)
    line_received = Signal(object)
    line_deleted = Signal(int)


socket_signals = SocketsSignals()


class LineStored:
    __slots__ = ["text", "time"]

    def __init__(self, text: str, time: datetime | None = None) -> None:
        self.text: str = text
        self.time: datetime = time or datetime.now()

    def __repr__(self) -> str:
        return f"LineStored [{self.time.strftime(format="%Y-%m-%d_%H-%M-%S")}| {self.text}]"


class LinesTempStorage:

    def __init__(self) -> None:
        self.deque: deque[LineStored] = deque()
        self.load_from_db()

    def load_from_db(self) -> None:
        for data in linedb.load_lines():
            self.deque.append(LineStored(text=data[0], time=datetime.fromtimestamp(data[1])))

    def append(self, x: LineStored) -> None:
        self.deque.append(x)
        if database.db_update_manager:
            database.db_update_manager.put(("lines", x))
        # self.trim_extra()
        socket_signals.line_received.emit(x)

    def trim_extra(self) -> None:
        last_active_date = RecordingContext.last_active_date or datetime.now()
        # print(f"{last_active_date = }")
        threshold = last_active_date - RecordingContext.total_offset - GeneralSettings.storage_time_limit
        while self.deque:
            if self.deque[0].time < threshold:
                socket_signals.line_deleted.emit(0)
                self.deque.popleft()
            else:
                break

    def __iter__(self) -> Iterator[LineStored]:
        return self.deque.__iter__()

    def __repr__(self) -> str:
        return self.deque.__repr__()


text_stored = LinesTempStorage()


class WebsocketManagerThread(threading.Thread):
    def __init__(self,
        ws_port: int,
        listen_urls: list[str] | None = None,
        window: Window | None = None,
        screen_region: tuple[int, ...] | None = None
    ) -> None:

        super().__init__(daemon=True)
        self.window = window
        self.screen_region = screen_region
        self._loop = None
        self.clients = set()
        self._event = threading.Event()
        self.main_task: asyncio.Task | None = None
        self.tasks: list[asyncio.Task] = []
        self.ss_tasks: deque[asyncio.Task] = deque(maxlen=10)
        self.ws_port = ws_port
        self.unsent_text = []
        self.listen_urls: list[str] = listen_urls if listen_urls is not None else []
        self.text_received = asyncio.Queue()

        self.take_screenshot = self._take_screenshot if window or screen_region else self.do_nothing

    @property
    def loop(self):
        self._event.wait()
        return self._loop

    def stop_server(self) -> None:
        logger.info("Stopping WebSocket Server")
        for task in self.tasks:
            task.cancel()
        if self.main_task:
            self.main_task.cancel()
        socket_signals.ws_state.emit(0)
        socket_signals.listener_state.emit("all", 0)


    def _take_screenshot(self, line_time: datetime) -> None:
        ss_task = asyncio.create_task(
            asyncio.to_thread(screenshot._take_screenshot,window=self.window, screen_region=self.screen_region, curr_time=line_time, wait_sec=0.2)  # noqa: SLF001
        )
        self.ss_tasks.append(ss_task)

    def do_nothing(*args) -> None:
        pass

    async def send_to_texthooker(self) -> None:
        while True:
            try:
                msg = await self.text_received.get()
                if not self.clients:
                    self.unsent_text.append(msg)
                    continue
                for client in self.clients:
                    await client.send(msg)
            except asyncio.CancelledError:
                logger.debug("asyncio.CancelledError: send_to_texthooker")
                break
            except Exception as e:
                # TODO: Specificy exceptions
                logger.warning(e)

    async def msg_handler(self, websocket) -> None:
        self.clients.add(websocket)
        socket_signals.ws_state.emit(2)
        try:
            if self.unsent_text:
                for message in self.unsent_text:
                    await websocket.send(message)
                self.unsent_text.clear()
            async for message in websocket:
                print(message)
        except websockets.exceptions.ConnectionClosedError:
            pass
        finally:
            self.clients.remove(websocket)
            if len(self.clients) == 0 and shiboken6.isValid(socket_signals):
                socket_signals.ws_state.emit(1)

    def run(self) -> None:
        async def start_server():
            while True:
                try:
                    async with websockets.serve(self.msg_handler,
                                                "127.0.0.1",
                                                self.ws_port):
                        socket_signals.ws_state.emit(1)
                        self.main_task = asyncio.create_task(self.send_to_texthooker())
                        await self.main_task
                except asyncio.CancelledError:
                    logger.info("WebSocket Server: Cancelled")
                    break
                except Exception as e:
                    socket_signals.ws_state.emit(1)
                    logger.exception("Failed to start websocket server")
                    await asyncio.sleep(1)
                else:
                    socket_signals.ws_state.emit(0)
                    logger.info("WebSocket Server: stopped")
                    break


        async def main() -> None:
            self._loop = asyncio.get_running_loop()
            # self._loop.set_debug(True)
            # self.text_received = asyncio.Queue()
            self._event.set()
            self.tasks = [asyncio.create_task(self.new_listener(url)) for url in self.listen_urls]
            self.tasks.append(asyncio.create_task(start_server()))
            await asyncio.gather(*self.tasks, return_exceptions=True)

        asyncio.run(main())

    async def add_listener(self, url: str) -> None:
        task = asyncio.create_task(self.new_listener(url))
        self.tasks.append(task)

    async def listener_loop(self, websocket) -> None:
        while True:
            msg = await websocket.recv()
            if not msg:
                continue
            line_time = datetime.now()
            self.text_received.put_nowait(msg)
            try:
                data = json.loads(msg)
                if "sentence" in data:
                    sentence = data["sentence"]
            except json.JSONDecodeError:
                sentence = msg
            finally:
                if isinstance(sentence, str):
                    text_stored.append(LineStored(text=sentence, time=line_time))
                    if audio.record_audio_buffer:
                        audio.record_audio_buffer.resume_recording()
                    self.take_screenshot(line_time)

    async def new_listener(self, url: str) -> None:
        is_Luna = False
        socket_signals.listener_state.emit(url, 1)
        while True:
            try:
                ws_url = f"ws://{url}"
                if is_Luna:
                    ws_url = f"ws://{url}/api/ws/text/origin"
                async with websockets.connect(ws_url, ping_interval=None) as websocket:
                    socket_signals.listener_state.emit(url, 2)
                    logger.info("Listener %s: connected", url)
                    await self.listener_loop(websocket)
            except asyncio.CancelledError:
                logger.info("Listener %s: Cancelled", url)
                break
            except (OSError, ConnectionRefusedError, websockets.exceptions.ConnectionClosedError) as e:
                socket_signals.listener_state.emit(url, 1)
                logger.debug("Listener %s: %s", url, e)
            except websockets.exceptions.InvalidStatus as e:
                socket_signals.listener_state.emit(url, 1)
                is_Luna = not is_Luna
                logger.debug("Listener %s: %s", url, e)
            except Exception as e:
                logger.exception("listener %s", ws_url)
            else:
                socket_signals.listener_state.emit(url, 0)
                logger.info("Listener %s: stopped", url)
                break
            finally:
                await asyncio.sleep(1)
