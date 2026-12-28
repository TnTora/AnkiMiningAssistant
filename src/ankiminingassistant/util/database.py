import inspect
import json
import queue
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta
from io import BytesIO
from os import getenv
from pathlib import Path
from typing import TYPE_CHECKING, Any

import soundfile as sf

from util.logging_setup import get_logger
from util.shared import RecordingContext

if TYPE_CHECKING:
    from collections.abc import Iterable

    from util import audio
    from util.custom_typings import DBPendingUpdates, Session, SessionKeys
    from util.screenshot import ImageStored
    from util.sockets import LinesTempStorage, LineStored


logger = get_logger()

config_base = getenv("APPDATA") or getenv("XDG_CONFIG_HOME") or "~/.config"
config_path = Path(config_base).expanduser() / "AnkiMiningAssistant"
config_path.mkdir(parents=True, exist_ok=True)


class GeneralSettings:

    last_session: str = "Manual"
    storage_time_limit: timedelta = timedelta(minutes=5, seconds=0)
    ws_port: int = 6678
    listen_urls: list[str] = ["localhost:6677", "localhost:2333"]


class AnkiSettings:

    port: int = 8765
    media_dir: str | None = None
    auto_update_last_note: bool = True
    open_note_in_gui: bool = True
    deck: str = "*"
    registered_note_types = {}
    note_types_fields = {}


class AudioSettings:

    samplerate: int = 44100
    interval_duration: float = 512/16000
    inactivity_pause_timer: int = 10
    audio_input: str | None = None
    resume_on_detected_voice = False
    continuous_recording = False
    vad_threshold: float = 0.5
    pause_threshold: int = 10
    padding: int = 320


class ImageSettings:

    format: str = "WEBP"
    webp_quality: int = 80
    max_resolution: str = "1080p"
    capture_interval: float = 1.0
    pixel_ratio: float | None = None
    offsets = {
        "x": 0,
        "y": 0,
    }


def get_attributes(class_):
    for a in vars(class_).items():
        if inspect.isroutine(a[1]):
            continue
        if a[0].startswith("__") and a[0].endswith("__"):
            continue
        yield a


class Settings:

    def __init__(self, path: Path) -> None:
        self.path = path
        self.general = GeneralSettings
        self.anki = AnkiSettings
        self.audio = AudioSettings
        self.image = ImageSettings
        self.create_table()
        self.load_settings()
        self.store_settings()

    def create_table(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS settings (
                                section      TEXT,
                                option       TEXT,
                                type         TEXT,
                                value
                );""")

    def store_settings(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("DELETE FROM settings;")
                for section, class_ in get_attributes(self):
                    if not inspect.isclass(class_):
                        continue
                    for option, _value in get_attributes(class_):
                        value_type = type(_value).__name__
                        value = _value
                        if value_type == "timedelta":
                            value = value.total_seconds()
                        elif value_type in ["list", "dict"]:
                            value = json.dumps(value)
                        conn.execute("""
                            INSERT INTO settings (section, option, type, value)
                            VALUES (?, ?, ?, ?)
                        """, (section, option, value_type, value))

    def update_option(self, section: str, option: str, new_value: Any) -> None:

        value_type = type(new_value).__name__

        section_class = getattr(self, section)
        old_value = getattr(section_class, option)
        if isinstance(old_value, timedelta) and isinstance(new_value, (int, float)):
            setattr(section_class, option, timedelta(seconds=new_value))
        elif (old_value is not None) and (type(old_value) is not type(new_value)):
            # Consider raising an error
            logger.debug("new_value: %s does not matches type: %s", new_value, type(old_value))
            return
        else:
            setattr(section_class, option, new_value)

        if value_type == "timedelta":
            new_value = new_value.total_seconds()
        if value_type in ["list", "dict"]:
            new_value = json.dumps(new_value)

        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    UPDATE settings
                    SET value = :value
                    WHERE section = :section AND option = :option;
                """, {"value": new_value, "section": section, "option": option})

    def load_settings(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                fetch = conn.execute("SELECT section, option, type, value FROM settings")
                for section, option, value_type, _value in fetch:
                    section_class = getattr(self, section)
                    value = _value
                    if value_type == "bool":
                        value = bool(_value)
                    if value_type == "timedelta":
                        value = timedelta(seconds=_value)
                    if value_type in ["list", "dict"]:
                        value = json.loads(_value)
                    setattr(section_class, option, value)
                    # print(f"section: {section_class}, option: {option}, value_type: {value_type}, value: {value}")


class ImageDB:
    last_loaded_timestamp = 0

    def __init__(self, path: Path) -> None:
        self.path = path
        # self.last_loaded_timestamp = 0
        self.create_table()

    def create_table(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS images (
                            time      REAL PRIMARY KEY,
                            data      BLOB
                );""")

    def store_imgs(self, img_buffer):
        if len(img_buffer) == 0:
                return

        def insert_img_gen(img_buffer):
            for img in img_buffer:
                if img.time.timestamp() <= self.last_loaded_timestamp:
                    continue
                yield (img.time.timestamp(), img.img_bytesIO.getbuffer())

        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    DELETE FROM images
                    WHERE time < ?;
                """, (img_buffer[0].time.timestamp(),))

                conn.executemany("""
                    INSERT INTO images (time, data)
                    VALUES (?, ?);
                """, insert_img_gen(img_buffer))

    def load_imgs(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                for data, timestamp in conn.execute("SELECT data, time FROM images ORDER BY time ASC;"):
                    ImageDB.last_loaded_timestamp = timestamp
                    yield data, timestamp


class AudioDB:
    last_loaded_timestamp = 0
    audio_format = "MP3" if "MP3" in sf.available_formats() else "WAV"

    def __init__(self, path: Path) -> None:
        self.path = path
        # self.last_loaded_timestamp = 0
        self.create_tables()

    def create_tables(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS audio (
                            type      TEXT,
                            data      BLOB,
                            vad       REAL,
                            timestamp REAL PRIMARY KEY
                );""")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS inactive_intervals (
                            start     REAL,
                            end
                );""")

    def clear(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    DELETE FROM audio
                    WHERE type = 'interval'
                """)
                conn.execute("DELETE FROM inactive_intervals;")
        RecordingContext.last_active_date = None
        RecordingContext.total_offset = timedelta(seconds=0)

    @classmethod
    def insert_audio_gen(cls, audio_buffer: "Iterable[audio.AudioInterval]", channels: int):
        for interval in audio_buffer:
            if interval.time.timestamp() <= cls.last_loaded_timestamp:
                continue
            # print(f"self.last_loaded_timestamp: {self.last_loaded_timestamp}; interval.timestamp: {interval.timestamp}")

            temp_audio = BytesIO()

            with sf.SoundFile(temp_audio, mode="w", format=cls.audio_format, channels=channels, samplerate=AudioSettings.samplerate) as f:
                f.write(interval.data)

            yield ("interval", temp_audio.getbuffer(), interval.vad, interval.time.timestamp())


    def store_buffer_intervals(self, buffer: "audio.AudioBuffer") -> None:
        if buffer is None or len(buffer) == 0:
            return

        with closing(sqlite3.connect(self.path)) as conn:
            with conn:

                conn.execute("""
                    DELETE FROM audio
                    WHERE type = 'interval'
                    AND timestamp < ?
                """, (buffer[0].time.timestamp(), ))

                conn.executemany("""
                    INSERT INTO audio (type, data, vad, timestamp)
                    VALUES (?, ?, ?, ?);
                """, self.insert_audio_gen(buffer, buffer.channels))

    @staticmethod
    def insert_inactive_gen(intervals: "Iterable[audio.InactiveInterval]"):
        for interval in intervals:
            start = interval.start_time.timestamp()
            end = interval.end_time.timestamp() if interval.end_time else None
            yield (start, end)

    def store_inactive_intervals(self, buffer: "audio.AudioBuffer") -> None:
        if buffer is None or len(buffer) == 0:
            return

        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("DELETE FROM inactive_intervals;")

                conn.executemany("""
                    INSERT INTO inactive_intervals (start, end)
                    VALUES (?, ?);
                """, self.insert_inactive_gen(buffer.inactive_intervals))


    def add_inactive_interval(self, interval: "audio.InactiveInterval") -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                start = interval.start_time.timestamp()
                end = interval.end_time.timestamp() if interval.end_time else None
                conn.execute("""
                    INSERT INTO inactive_intervals (start, end)
                    VALUES (?, ?);
                """, (start, end))

    def update_inactive_interval(self, interval: "audio.InactiveInterval") -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                start = interval.start_time.timestamp()
                end = interval.end_time.timestamp() if interval.end_time else None
                conn.execute("""
                    UPDATE inactive_intervals
                    SET end = :end
                    WHERE start = :start;
                """, {"start": start, "end": end})

    def load_buffer_intervals(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                for data, vad, timestamp in conn.execute("""
                    SELECT data, vad, timestamp FROM audio
                    WHERE type = 'interval'
                    ORDER BY timestamp ASC;
                """):
                    AudioDB.last_loaded_timestamp = timestamp
                    interval_data, _ = sf.read(BytesIO(data))
                    if len(interval_data.shape) == 1:
                        interval_data = interval_data.reshape((-1, 1))
                    yield interval_data, vad, timestamp

    def load_inactive_intervals(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                yield from conn.execute("SELECT start, end FROM inactive_intervals;")


class LineDB:

    def __init__(self, path: Path) -> None:
        self.path = path
        self.create_table()

    def create_table(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS lines (
                            time      REAL PRIMARY KEY,
                            text      TEXT
                );""")

    def store_lines(self, line_storage: "LinesTempStorage") -> None:
        # line_storage.trim_extra()

        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("DELETE FROM lines;")

                conn.executemany("""
                    INSERT INTO lines (time, text)
                    VALUES (?, ?);
                """, ((line.time.timestamp(), line.text) for line in line_storage))

    def load_lines(self):
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                yield from conn.execute("SELECT text, time FROM lines ORDER BY time ASC")


class SessionDB:
    manual_default: "Session" = {
        "AppName": "",
        "WindowTitle": "",
        "continuous_recording": True,
        "auto_update": False,
        "open_in_browser": True,
        "preview_note": False,
        "monitor_last_note": True,
        "use_screen_region": False,
        "screen_region": (0, 0, 0, 0),
    }

    def __init__(self, path: Path) -> None:
        self.path = path
        self.sessions_dict: dict[str, Session] = {}
        self.current_session: Session = self.manual_default
        self.create_table()
        self.load_sessions()
        if "Manual" not in self.sessions_dict:
            self.new_session("Manual", self.manual_default)
        try:
            self.current_session = self.sessions_dict[GeneralSettings.last_session]
        except KeyError:
            self.current_session = self.sessions_dict["Manual"]

    def create_table(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS sessions (
                            name            TEXT PRIMARY KEY,
                            AppName         TEXT,
                            WindowTitle     TEXT,
                            continuous_recording BOOLEAN,
                            auto_update     BOOLEAN,
                            open_in_browser BOOLEAN,
                            preview_note    BOOLEAN,
                            monitor_last_note    BOOLEAN,
                            use_screen_region BOOLEAN,
                            screen_region
                );""")

    def store_sessions(self) -> None:
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("DELETE FROM sessions;")
                for name, session in self.sessions_dict.items():
                    # session["screen_region"] = json.dumps(session["screen_region"])
                    screen_region = json.dumps(session["screen_region"])
                    conn.execute("""
                        INSERT INTO sessions (name, AppName, WindowTitle, continuous_recording, auto_update, open_in_browser, preview_note, monitor_last_note, use_screen_region, screen_region)
                        VALUES (:name, :AppName, :WindowTitle, :continuous_recording, :auto_update, :open_in_browser, :preview_note, :monitor_last_note, :use_screen_region, :screen_region);
                    """, {"name": name} | session | {"screen_region": screen_region})

    def load_sessions(self) -> None:

        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                for name, a_name, w_title, c_rec, a_up, open_gui, preview_note, monitor_last_note, use_screen_region, screen_region in conn.execute("""
                    SELECT name, AppName, WindowTitle, continuous_recording, auto_update, open_in_browser, preview_note, monitor_last_note, use_screen_region, screen_region FROM sessions
                """):
                    self.sessions_dict[name] = {
                        "AppName": a_name,
                        "WindowTitle": w_title,
                        "continuous_recording": c_rec,
                        "auto_update": a_up,
                        "open_in_browser": open_gui,
                        "preview_note": preview_note,
                        "monitor_last_note": monitor_last_note,
                        "use_screen_region": use_screen_region,
                        "screen_region": tuple(json.loads(screen_region))
                    }

    def new_session(self, name: str, session: "Session") -> None:
        if name in self.sessions_dict:
            # TODO: inform user
            logger.error("new_session: name '%s' already in use")
            return
        self.sessions_dict[name] = session
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                screen_region = json.dumps(session["screen_region"])
                conn.execute("""
                    INSERT INTO sessions (name, AppName, WindowTitle, continuous_recording, auto_update, open_in_browser, preview_note, monitor_last_note, use_screen_region, screen_region)
                    VALUES (:name, :AppName, :WindowTitle, :continuous_recording, :auto_update, :open_in_browser, :preview_note, :monitor_last_note, :use_screen_region, :screen_region);
                """, {"name": name} | session | {"screen_region": screen_region})

    def delete_session(self, name: str) -> None:
        self.sessions_dict.pop(name)
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                DELETE FROM sessions
                WHERE name = ?;
                """, (name, ))

    def rename_session(self, old_name: str , new_name: str) -> None:
        if old_name not in self.sessions_dict:
            return
        if new_name in self.sessions_dict:
            msg = f"Failed to rename session: '{new_name}' is already in use"
            logger.error(msg)
            raise ValueError(msg)
        self.sessions_dict[new_name] = self.sessions_dict.pop(old_name)
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                conn.execute("""
                    UPDATE sessions
                    SET name = :new_name
                    WHERE name = :old_name;
                """, {"old_name": old_name, "new_name": new_name})

    def update_session(self, session_name: str , key: "SessionKeys", value: Any) -> None:
        session = self.sessions_dict[session_name]

        # if key not in session:
        #     logger.error("key '%s' is not a valid SessionKey")
        #     return
        # print(f"update_session: {session_name} {key} {value}")
        if session[key] == value:
            return

        session[key] = value
        value = json.dumps(session["screen_region"]) if key == "screen_region" else value
        with closing(sqlite3.connect(self.path)) as conn:
            with conn:
                # screen_region = json.dumps(session["screen_region"])
                conn.execute(f"""
                    UPDATE sessions
                    SET {key} = :value
                    WHERE name = :name;
                """, {"name": session_name, "value": value})  # noqa: S608



class DBUpdateManager(threading.Thread):
    STOP = object()

    def __init__(self, db_path: Path, audio_buffer: "audio.AudioBuffer", text_buffer: "LinesTempStorage") -> None:
        super().__init__()
        self.db_path = db_path
        self.audio_buffer = audio_buffer
        self.text_buffer = text_buffer
        self.update_threshold = 100 # number of audio intervals that trigger the update each interval last 32ms
        self.msgs = queue.Queue()
        self.to_add: DBPendingUpdates = {
            "audio": [],
            "inactive_intervals": [],
            "imgs": [],
            "lines": []
        }
        self._stop_flag = threading.Event()

    def stop(self) -> None:
        self.msgs.put(self.STOP)

    def clear(self):
        self.to_add: DBPendingUpdates = {
            "audio": [],
            "inactive_intervals": [],
            "imgs": [],
            "lines": []
        }

    def put(self, value: Any) -> None:
        self.msgs.put(value)

    def update_dbs(self) -> None:
        last_active_date = RecordingContext.last_active_date or datetime.now()
        start_time = last_active_date - RecordingContext.total_offset - GeneralSettings.storage_time_limit
        logger.debug("Updating DB: threshold=%s, total_offset = %s, last_active_date = %s", start_time, RecordingContext.total_offset, last_active_date)
        self.audio_buffer.trim_inactive_intervals(start_time)
        self.text_buffer.trim_extra()
        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                # ----- DELETE ---------

                conn.execute("""
                    DELETE FROM audio
                    WHERE type = 'interval'
                    AND timestamp < ?
                """, (start_time.timestamp(), ))

                conn.execute("""
                    DELETE FROM inactive_intervals
                    WHERE end < ?
                """, (start_time.timestamp(), ))

                conn.execute("""
                    DELETE FROM lines
                    WHERE time < ?
                """, (start_time.timestamp(), ))

                conn.execute("""
                    DELETE FROM images
                    WHERE time < ?;
                """, (start_time.timestamp(),))

                # ----- INSERT ---------

                conn.executemany("""
                    INSERT INTO images (time, data)
                    VALUES (?, ?);
                """,(
                    (img.time.timestamp(), img.img_bytesIO.getbuffer())
                    for img in self.to_add["imgs"]
                ))

                conn.executemany("""
                    INSERT INTO audio (type, data, vad, timestamp)
                    VALUES (?, ?, ?, ?);
                """, AudioDB.insert_audio_gen(
                    self.to_add["audio"],
                    self.audio_buffer.channels
                ))

                conn.executemany("""
                    INSERT INTO lines (time, text)
                    VALUES (?, ?);
                """, (
                    (line.time.timestamp(), line.text)
                    for line in self.to_add["lines"]
                ))

                # conn.executemany("""
                #     INSERT INTO inactive_intervals (start, end)
                #     VALUES (?, ?);
                # """, AudioDB.insert_inactive_gen(
                #     self.to_add["inactive_intervals"]
                # ))

        self.clear()

    def run(self) -> None:
        while True:
            try:
                msg = self.msgs.get(timeout=10)
            except queue.Empty:
                if len(self.to_add["audio"]) > 0:
                    self.update_dbs()
            else:
                if msg is self.STOP:
                    if len(self.to_add["audio"]) > 0:
                        self.update_dbs()
                    break

                # msg = (key, value)
                self.to_add[msg[0]].append(msg[1])

                if len(self.to_add["audio"]) > self.update_threshold:
                    self.update_dbs()


database_path = config_path / "database.db"

settings = Settings(database_path)
imagedb = ImageDB(database_path)
audiodb = AudioDB(database_path)
linedb = LineDB(database_path)
sessionsdb = SessionDB(database_path)

db_update_manager: DBUpdateManager | None = None
