import json
import re
import threading
import urllib.error
import urllib.request
from copy import copy
from datetime import datetime
from enum import Enum
from itertools import islice
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, Any

# import traceback
import soundfile as sf
from PySide6.QtCore import QObject, Signal

from util import audio, screenshot
from util.database import AnkiSettings, sessionsdb, settings
from util.logging_setup import get_logger
from util.platform_util import Window

from . import sockets as util_sockets

if TYPE_CHECKING:
    from collections import deque
    from collections.abc import Iterable, Sequence


logger = get_logger()


class AnkiError(Exception):

    def __init__(self, msg: str = "") -> None:
        super().__init__()
        self.msg = msg

    def __repr__(self):
        return f"AnkiConnect: {self.msg}"


class MissingAnkiFields(Exception):

    def __init__(self, missing_fields: "Iterable[str]") -> None:
        super().__init__()
        self.missing_fields = missing_fields

    def __repr__(self):
        return f"MissingAnkiFields: {", ".join(self.missing_fields)}"


class AnkiStatus(Enum):
    STOPPED = 0
    STARTED = 1
    CONNECTED = 2


CLEANER = re.compile("<.*?>")


def cleanhtml(raw_html: str) -> str:
    cleantext = re.sub(CLEANER, "", raw_html)
    return cleantext


class AnkiNote:

    def __init__(self, nid: int, info: dict[str, str], registered_fields: dict[str, str]) -> None:
        self.nid: int = nid
        self.noteType: str = info["noteType"]
        self.Expression: str = info["Expression"]
        self.Sentence: str = info.get("Sentence", "")
        self.Picture: str = info.get("Picture", "")
        self.SentenceAudio: str = info.get("Sentence Audio", "")
        self.registered_fields = registered_fields

        self.SentenceClean: str = cleanhtml(self.Sentence)

    def __eq__(self, other) -> bool:
        if isinstance(other, int):
            return self.nid == other
        if isinstance(other, AnkiNote):
            return self.nid == other.nid
        return False

    def __hash__(self) -> int:
        return hash(self.nid)

    def get_necessary_fields(self, *, picture: bool, audio: bool, strict: bool = True) -> dict[str, str]:
        """
        Get necessary note type fields, raise MissingAnkiFields based on strict.

        strict: True - raise error if any field is missing
                False - raise error if all fields are missing
        """
        requested_fields = []
        tmp_fields = {
            "Sentence": self.registered_fields.get("Sentence", "")
        }

        if picture:
            requested_fields.append("Picture")
        if audio:
            requested_fields.append("Sentence Audio")

        missing = []

        for field in requested_fields:
            if field not in self.registered_fields:
                missing.append(field)
            else:
                tmp_fields[field] = self.registered_fields[field]

        if (missing and strict) or (len(missing) == int(picture)+int(audio)):
            raise MissingAnkiFields(missing_fields=missing)

        return tmp_fields

    def update(self, fields: dict[str, str], tags: list[str] | None = None) -> None:
        if not fields:
            return
        invoke("guiSelectNote", note=1)
        invoke("updateNoteFields", note={"id": self.nid, "fields": fields})
        if tags:
            tags_str = " ".join(tags)
            invoke("addTags", notes=[self.nid], tags=tags_str)
        if sessionsdb.current_session["open_in_browser"]:
            invoke("guiBrowse", query=f"nid:{self.nid}")


class AnkiContext:
    previous_notes: set[int] = set()
    current_note: AnkiNote | None = None
    curr_status: AnkiStatus = AnkiStatus.STOPPED
    start_session: datetime = datetime.now()

    @classmethod
    def get_current_note_and_fields(cls, *, update_img: bool, update_audio: bool) -> tuple[AnkiNote, dict[str, str]]:
        if cls.current_note is None:
            anki_signals.note_update_info.emit("No note selected")
            raise TypeError("AnkiContext.current_note is None")

        try:
            note_fields = cls.current_note.get_necessary_fields(picture=update_img, audio=update_audio, strict=not (update_img and update_audio))
        except MissingAnkiFields as e:
            anki_signals.note_update_info.emit(f"Following fields not found: {", ".join(e.missing_fields)}.\n\nMake sure to configure them in Settings -> Anki")
            raise e from e

        return cls.current_note, note_fields


class AnkiSignals(QObject):
    anki_status = Signal(int)
    curr_note_changed = Signal(str, str)
    note_update_info = Signal(str)
    note_update_select_line = Signal(list)
    note_update_confirm = Signal(list, object, tuple, str)

    wait_event = threading.Event()
    returned_value: Any = None

    def wait_result(self) -> Any:
        self.returned_value = None
        self.wait_event = threading.Event()
        self.wait_event.wait()
        tmp_result = self.returned_value
        self.returned_value = None
        return tmp_result

    def update_status(self, status: AnkiStatus) -> None:
        AnkiContext.curr_status = status
        self.anki_status.emit(status.value)


anki_signals = AnkiSignals()


def request(action: str, **params) -> dict[str, Any]:
    return {"action": action, "params": params, "version": 6}


def invoke(action: str, **params) -> Any:
    try:
        requestJson = json.dumps(request(action, **params)).encode("utf-8")
        response = json.load(urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{AnkiSettings.port}", requestJson)))
        if len(response) != 2:  # noqa: PLR2004
            logger.error("AnkiConnect : response has an unexpected number of fields (%s, %s)", action, params)
            msg = f"response has an unexpected number of fields ({action = }, {params = })"
            raise AnkiError(msg)
        if "error" not in response:
            logger.error("AnkiConnect: response is missing required error field (%s, %s)", action, params)
            msg = f"response is missing required error field ({action = }, {params = })"
            raise AnkiError(msg)
        if "result" not in response:
            logger.error("AnkiConnect: response is missing required result field (%s, %s)", action, params)
            msg = f"response is missing required result field ({action = }, {params = })"
            raise AnkiError(msg)
        if response["error"] is not None:
            logger.error("AnkiConnect: %s (%s, %s)", response["error"], action, params)
            msg = f"{response["error"]} ({action = }, {params = })"
            raise AnkiError(msg)
        return response["result"]
    except (urllib.error.URLError, ConnectionResetError) as e:
        if AnkiContext.curr_status == AnkiStatus.CONNECTED:
            logger.error("AnkiConnect: %s (%s, %s)", e, action, params)  # noqa: TRY400
        raise AnkiError("No Connection") from e


def get_media_dir() -> str:
    return invoke("getMediaDirPath")


def get_note_types() -> list[str]:
    return invoke("modelNames")


def get_note_types_fields(name: str) -> list[str]:
    return invoke("modelFieldNames", modelName=name)


def get_all_note_types_fields(names: list[str]) -> dict[str, list[str]]:
    results = invoke("findModelsByName", modelNames=names)
    # if results is None:
    #     return None
    fields_dict: dict[str, list[str]] = {result["name"]: [field["name"] for field in result["flds"]] for result in results}
    return fields_dict


def get_last_note() -> int:
    results = invoke("findNotes", query=f"deck:{AnkiSettings.deck} added:1")
    if results:
        return max(results)
    raise AnkiError("No note found")


def get_selected_note() -> int:
    results = invoke("guiSelectedNotes")
    if results:
        return max(results)
    raise AnkiError("No note found")


def get_note_info(note: int) -> tuple[dict[str, Any], dict[str, str]]:
    results = invoke("notesInfo", notes=[note])
    note_type = results[0]["modelName"]

    if note_type not in AnkiSettings.registered_note_types:
        msg = f"noteType '{note_type}' not found in settings"
        raise AnkiError(msg)

    registered_note_type_fields = AnkiSettings.registered_note_types[note_type]

    infos = {
        "noteType": note_type,
    }

    for field_type, field in registered_note_type_fields.items():
        infos[field_type] = results[0]["fields"][field]["value"]

    return infos, registered_note_type_fields


def estimate_last_interval(buffer_copy: "Sequence[audio.AudioInterval]") -> tuple[int, int]:
    """
    Estimate timings for last voiced interval.

    Traverses buffer in reverse until last voiced interval is found,
    then keeps going until a pause in the voice is found or the 10s limit is reached.
    """
    interval_end = len(buffer_copy) - 1
    pause_threshold = 1/settings.audio.interval_duration
    margin = 0.2

    for i in range(len(buffer_copy)-1, -1, -1):
        if buffer_copy[i].vad <= settings.audio.vad_threshold:
            continue
        interval_end = min(interval_end, i + int(margin/settings.audio.interval_duration))
        break

    pause = 0
    interval_start = max(0, interval_end - int(10/settings.audio.interval_duration))
    for i in range(interval_end-1, interval_start, -1):
        if buffer_copy[i].vad <= settings.audio.vad_threshold:
            pause += 1
            if pause > pause_threshold:
                interval_start = max(0, i + pause - int(margin/settings.audio.interval_duration))
                break
        else:
            pause = 0

    return interval_start, interval_end


def get_media_dir_from_settings() -> str:
    if AnkiSettings.media_dir is None:
        anki_signals.note_update_info.emit("Anki media directory not set.\n\nGo to Settings -> Anki to setup AnkiConnect.")
        raise TypeError("AnkiSettings.media_dir is None")
    return AnkiSettings.media_dir


def manual_update_note(window: Window | None, screen_region: tuple[int, ...] | None, *, update_img: bool = True, update_audio: bool = True) -> None:
    """Manually update Anki note without without relying on lines stored."""
    try:
        media_dir= get_media_dir_from_settings()
        curr_note, note_fields = AnkiContext.get_current_note_and_fields(update_img=update_img, update_audio=update_audio)
    except (MissingAnkiFields, TypeError):
        return

    update_fields = {}
    curr_time = datetime.now()

    img_path = Path(media_dir) / f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.webp"
    audio_path = Path(media_dir) / f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.mp3"

    if update_img and not update_audio:
        # If updating only image take a new screenshot and add to note
        screenshot._take_screenshot(window=window, screen_region=screen_region, save_path=img_path)  # noqa: SLF001
        update_fields[note_fields["Picture"]] = f'<img alt="snapshot" src="{f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.webp"}">'
        curr_note.update(update_fields)
        return

    # Updating audio or both
    images: list[screenshot.ImageStored] = []
    if update_img and "Picture" in note_fields:
        # Take a new screenshot but load all stored images for the user to choose
        screenshot._take_screenshot(window=window, screen_region=screen_region)  # noqa: SLF001
        images = list(screenshot.images_tmp.deque)

    if update_audio and "Sentence Audio" in note_fields:
        if "primary" not in audio.buffers:
            anki_signals.note_update_info.emit("No audio buffer found")
            return

        buffer_copy = audio.buffers["primary"].copy_slice()
        interval_start, interval_end = estimate_last_interval(buffer_copy)
    else:
        buffer_copy = None
        interval_start, interval_end = 0, 0

    anki_signals.note_update_confirm.emit(images, buffer_copy, (interval_start, interval_end), "")
    res = anki_signals.wait_result()

    if res is None:
        return

    img_idx, audio_interval, _ = res

    if audio_interval and buffer_copy:
        with sf.SoundFile(file=audio_path, mode="w", channels=audio.buffers["primary"].channels, samplerate=settings.audio.samplerate) as f:
            for interval in islice(buffer_copy, audio_interval[0], audio_interval[1]):
                f.write(interval.data)
        update_fields[note_fields["Sentence Audio"]] = f"[sound:{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.mp3]"

    if img_idx is not None:
        selected_img = images[img_idx]
        with open(img_path, "wb") as f:
            f.write(selected_img.img_bytesIO.getbuffer())
        update_fields[note_fields["Picture"]] = f'<img alt="snapshot" src="{f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.webp"}">'

    curr_note.update(update_fields)



class FoundLine:

    def __init__(self, line: util_sockets.LineStored, next_line_time: datetime | None) -> None:
        self.line = line
        self.next_line_time = next_line_time


def manual_line_selection(idxs: "Sequence[int]") -> FoundLine:
    #TODO: add customizable separator between multiple lines
    text_copy: list[util_sockets.LineStored] = list(util_sockets.text_stored.deque)
    tmp_line = util_sockets.LineStored(text="", time=datetime.now())

    for i in idxs:
        curr_line = text_copy[i]
        tmp_line.text += " " + curr_line.text
        tmp_line.time = min(tmp_line.time, curr_line.time)

    selected_line = FoundLine(tmp_line, None)

    if len(text_copy) > idxs[-1]+1:
        selected_line.next_line_time = text_copy[idxs[-1]+1].time

    return selected_line


def search_linesdb(sentence: str) -> FoundLine | None:

    text_copy = copy(util_sockets.text_stored.deque)

    if not text_copy:
        return None

    # check every line except the last
    found_lines = [
        FoundLine(line, next_line.time)
        for line, next_line in zip(text_copy, islice(text_copy, 1, len(text_copy)), strict=False)
        if line.text.find(sentence) >= 0
    ]

    # check the last line
    last_line = text_copy.pop()
    if last_line.text.find(sentence) >= 0:
        found_lines.append(FoundLine(last_line, None))

    if not found_lines:
        anki_signals.note_update_info.emit(f"No matches found for:\n{sentence}")
        return None

    if len(found_lines) > 1:
        anki_signals.note_update_select_line.emit(found_lines)
        selected_line_idx = anki_signals.wait_result()
        if selected_line_idx is None:
            return None
        selected_line = found_lines[selected_line_idx]
    else:
        selected_line = found_lines[0]

    return selected_line


def find_line_images(found_line: FoundLine) -> list[screenshot.ImageStored]:
    images = []
    for img in screenshot.images_tmp:
        if img.time < found_line.line.time:
            continue
        if found_line.next_line_time and img.time > found_line.next_line_time:
            break
        images.append(img)
    return images


def note_update_confirmation(
        note: AnkiNote,
        images: list[screenshot.ImageStored],
        selected_line: FoundLine,
        *,
        save_path: str | Path,
        update_audio: bool
    ) -> tuple | None:
    """
    Generate confirmation dialog for Anki note updates.

    note: Anki note to update
    imgaes: list of images to pass to confirmation dialog
    selected_line: line used to extract the timings for the audio interval
    save_path: path to file in which to store extracted audio
    update_audio: whether tto extract audio
    """
    buffer_copy = None
    audio_interval = None
    # line_audio = (None, None, None)
    if update_audio:
        line_audio = audio.buffers["primary"].extract_line_audio(selected_line.line.time, selected_line.next_line_time)
        buffer_copy: deque[audio.AudioInterval] | None = line_audio[0]
        audio_interval = line_audio[1:]

    line_update = selected_line.line.text.replace(note.SentenceClean, note.Sentence)

    anki_signals.note_update_confirm.emit(images, buffer_copy, audio_interval, line_update)
    res = anki_signals.wait_result()

    if res is None:
        return None

    selected_img_idx, audio_interval, line_update = res

    selected_img = images[selected_img_idx] if selected_img_idx is not None else None

    if buffer_copy and audio_interval:
        with sf.SoundFile(file=save_path, mode="w", channels=audio.buffers["primary"].channels, samplerate=settings.audio.samplerate) as f:
            for interval in islice(buffer_copy, audio_interval[0], audio_interval[1]):
                f.write(interval.data)
    else:
        line_audio = (None, None, None)

    return line_audio, selected_img, line_update

def auto_update_note(*, update_img: bool = True, update_audio: bool = True, confirmation: bool = False) -> None:
    """Update Anki note by matching note Sentence with lines stored in the buffer."""
    try:
        media_dir= get_media_dir_from_settings()
        curr_note, note_fields = AnkiContext.get_current_note_and_fields(update_img=update_img, update_audio=update_audio)
    except (MissingAnkiFields, TypeError):
        return

    line_audio = (None,)
    update_fields = {}

    curr_time = datetime.now()

    if util_sockets.selected_idxs:
        selected_line = manual_line_selection(util_sockets.selected_idxs)
    else:
        selected_line = search_linesdb(curr_note.SentenceClean)

    if selected_line is None:
        return

    # next_line_time = selected_line["next"].time if selected_line["next"] else None

    images = find_line_images(selected_line) if (update_img and "Picture" in note_fields) else []

    img_path = Path(media_dir) / f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.webp"
    audio_path = Path(media_dir) / f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.mp3"

    if confirmation:
        res = note_update_confirmation(
            curr_note, images, selected_line,
            save_path=audio_path, update_audio=(update_audio and "Sentence Audio" in note_fields)
        )
        if res is None:
            return
        line_audio, selected_img, line_update = res
        update_fields[note_fields["Sentence"]] = line_update
    else:
        if update_audio:
            line_audio = audio.buffers["primary"].extract_line_audio(selected_line.line.time, selected_line.next_line_time, save_path=audio_path)

        selected_img = images[0] if images else None

        if selected_line.line.text != curr_note.SentenceClean:
            line_update = selected_line.line.text.replace(curr_note.SentenceClean, curr_note.Sentence)
            update_fields[note_fields["Sentence"]] = line_update

    if selected_img:
        with open(img_path, "wb") as f:
            f.write(selected_img.img_bytesIO.getbuffer())
        update_fields[note_fields["Picture"]] = f'<img alt="snapshot" src="{f"{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.webp"}">'

    if line_audio[0]:
        update_fields[note_fields["Sentence Audio"]] = f"[sound:{curr_time.strftime('%Y-%m-%d_%H_%M_%S')}.mp3]"

    curr_note.update(update_fields)
    # update_note(AnkiContext.current_note.nid, update_fields)


def monitor_last_note(widget_info_update=None):
    last_anki_err_msg = ""
    while True:
        try:
            if AnkiContext.curr_status != AnkiStatus.CONNECTED:
                continue

            curr_note_tmp = get_last_note() if sessionsdb.current_session["monitor_last_note"] else get_selected_note()

            if curr_note_tmp == AnkiContext.current_note:
                continue

            curr_note_info, registered_fields = get_note_info(curr_note_tmp)

            AnkiContext.current_note = AnkiNote(nid=curr_note_tmp, info=curr_note_info, registered_fields=registered_fields)
            anki_signals.curr_note_changed.emit(curr_note_info["Expression"], AnkiContext.current_note.SentenceClean)

            if sessionsdb.current_session["monitor_last_note"] and curr_note_tmp not in AnkiContext.previous_notes:
                AnkiContext.previous_notes.add(curr_note_tmp)
                if sessionsdb.current_session["auto_update"] and AnkiContext.current_note.nid > AnkiContext.start_session.timestamp()*1000:
                    auto_update_note(confirmation=sessionsdb.current_session["preview_note"])
        except AnkiError as e:
            if AnkiContext.current_note is not None or e.msg != last_anki_err_msg:
                last_anki_err_msg = e.msg
                logger.info("No note found")
                AnkiContext.current_note = None
                err_detail = "" if e.msg == "No note found" else e.msg
                anki_signals.curr_note_changed.emit("No note found", err_detail)
        except Exception as e:
            # logger.warning("monitor_last_note: %s", e)
            logger.exception("monitor_last_note: ")
        finally:
            sleep(0.2)


def check_anki_status():
    logger.info("Start monitotoring Anki connection")
    while True:
        try:
            requestJson = json.dumps(request("version")).encode("utf-8")
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{AnkiSettings.port}", requestJson))
        except (urllib.error.URLError, ConnectionResetError) as e:
            if AnkiContext.curr_status != AnkiStatus.STARTED:
                msg = f"AnkiConnect: {e}"
                logger.error(msg)  # noqa: TRY400
                anki_signals.update_status(AnkiStatus.STARTED)
        except Exception:
            logger.exception("AnkiConnect: ")
            anki_signals.update_status(AnkiStatus.STOPPED)
            break
        else:
            if AnkiContext.curr_status != AnkiStatus.CONNECTED:
                logger.info("AnkiConnect: connected")
                anki_signals.update_status(AnkiStatus.CONNECTED)
        finally:
            sleep(1)


def start_monitoring_anki(widget_info_update=None):
    anki_thread = threading.Thread(target=monitor_last_note, args=[widget_info_update], daemon=True)
    anki_thread.start()
    status_thread = threading.Thread(target=check_anki_status, daemon=True)
    status_thread.start()


# TODO: Possibly merge following functions into a single one
def start_auto_note_update(update_img, update_audio, confirmation):
    update_thread = threading.Thread(
        target=auto_update_note,
        kwargs={"update_img": update_img, "update_audio": update_audio, "confirmation": confirmation},
        daemon=True
    )
    update_thread.start()
    return update_thread


def start_manual_note_update(window, screen_region, *, update_img, update_audio):
    update_thread = threading.Thread(
        target=manual_update_note,
        args=(window, screen_region),
        kwargs={"update_img": update_img, "update_audio": update_audio},
        daemon=True
    )
    update_thread.start()
    return update_thread
