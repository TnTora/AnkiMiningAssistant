import sys
import threading
from collections import deque
from collections.abc import Generator, Iterable, Iterator
from datetime import datetime, timedelta
from itertools import islice
from pathlib import Path
from time import time
from typing import TYPE_CHECKING, Literal, overload

import numpy as np
import soundfile as sf
from PySide6.QtCore import QObject, Signal

from util import database
from util.custom_typings import AudioInputDevice
from util.database import AudioSettings, GeneralSettings, audiodb, sessionsdb
from util.logging_setup import get_logger
from util.shared import RecordingContext, RecordingState

from .vad_onnx import ONNX_Vad

# TODO: add recording backend option in audio settings
if False:
    from . import audio_backend_sd as audio_backend
    recordingThread = audio_backend.recordingThreadSD
    get_audio_inputs = audio_backend.get_audio_inputs_sd
else:
    from . import audio_backend_sc as audio_backend
    # from .recorder_sc import recordingThreadSC, get_audio_inputs_sc
    recordingThread = audio_backend.recordingThreadSC
    get_audio_inputs = audio_backend.get_audio_inputs_sc

if sys.platform == "darwin":
    from util.AggregateDevice import isloopback
    def _isloopback(audio_input):
        return isloopback(audio_input.id)
else:
    def _isloopback(audio_input):
        return audio_input.isloopback

if TYPE_CHECKING:
    from os import PathLike


logger = get_logger()

monitoringAudio = None

buffers: dict[str, "AudioBuffer"] = {}
record_audio_buffer: "recordAudioBuffer | None" = None

model = ONNX_Vad(path=Path(__file__).resolve().parent.parent.parent / "assets/silero_vad.onnx")


class AudioSignals(QObject):
    """
    Signals to communicate with main window.

    VAD State: 0 - error,
               1 - no voice detected,
               2 - voice detected
    """

    vad_state = Signal(int)


audio_signals = AudioSignals()


class AudioInterval:
    __slots__ = ["data", "vad", "time"]

    def __init__(self, data: np.ndarray, vad: float, time: datetime | None = None) -> None:
        self.data: np.ndarray = data
        self.vad: float = vad
        self.time: datetime = time or datetime.now()


class InactiveInterval:
    __slots__ = ["start_time", "end_time"]

    def __init__(self, start_time: datetime, end_time: datetime | None = None) -> None:
        self.start_time: datetime = start_time
        self.end_time: datetime | None = end_time


class AudioBuffer:

    storage_time_limit: timedelta = GeneralSettings.storage_time_limit
    inactive_intervals: list[InactiveInterval] = []
    # inactive = True
    # last_active_date: datetime | None = None
    # total_offset = timedelta(seconds=0)

    def __init__(self, channels: int=2, max_time: float | None = None, *, is_primary: bool = False) -> None:
        self.max_time: float = max_time or AudioBuffer.storage_time_limit.total_seconds()
        max_intervals = int(self.max_time // AudioSettings.interval_duration)+1
        self.deque: deque[AudioInterval] = deque(maxlen=max_intervals)
        self.channels: int = channels
        self.is_primary: bool = is_primary
        if self.is_primary:
            self.load_from_db()
            if self.inactive_intervals:
                RecordingContext.last_active_date = self.inactive_intervals[-1].start_time
                RecordingContext.total_offset = AudioBuffer.get_total_offset()
                # AudioBuffer.last_active_date = self.inactive_intervals[-1].start_time
                # AudioBuffer.total_offset = AudioBuffer.get_total_offset()

    def load_from_db(self) -> None:
        for data, vad, timestamp in audiodb.load_buffer_intervals():
            _time = datetime.fromtimestamp(timestamp)
            self.update(data, vad, _time)
        for start, end in audiodb.load_inactive_intervals():
            start_time = datetime.fromtimestamp(start)
            try:
                end_time = datetime.fromtimestamp(end)
            except TypeError:
                end_time = None
            self.inactive_intervals.append(
                InactiveInterval(
                    start_time=start_time,
                    end_time=end_time
                )
            )

    def update(self, new_audio: np.ndarray, new_vad: float, time: datetime) -> None:

        new_interval = AudioInterval(data=new_audio, vad=new_vad, time=time)
        self.deque.append(new_interval)
        if self.is_primary and database.db_update_manager:
            database.db_update_manager.put(("audio", new_interval))
            self.update_inactive_interval_end(time)

    def __iter__(self) -> Iterator[AudioInterval]:
        return self.deque.__iter__()

    def __getitem__(self, index: int) -> AudioInterval:
        return self.deque[index]

    def __len__(self) -> int:
        return self.deque.__len__()

    @staticmethod
    def get_db_channels() -> int | None:
        """Returns channels number for audio in db."""
        first_interval = next(audiodb.load_buffer_intervals(), None)
        if first_interval is None:
            return None
        try:
            prev_channels = first_interval[0].shape[1]
        except IndexError:
            prev_channels = 1
        return prev_channels

    def data(self, start_idx: int = 0, end_idx: int | None = None) -> np.ndarray:
        end_idx = end_idx or len(self.deque)

        data = np.concatenate(
            [interval.data for interval in self.slice_(start_idx, end_idx)],
            axis=0,
        )

        return data

    def get_data_in_blocks(self, blocksize: int, starting_idx: int = 0, audio_data=None) -> Generator[tuple[np.ndarray, int], None, None]:
        leftover_array: np.ndarray = np.empty((0, self.channels))
        interval_idx: int = starting_idx

        if audio_data is not None:
            intervals: Iterator[AudioInterval] = islice(audio_data, starting_idx, None)
        else:
            intervals: Iterator[AudioInterval] = self.slice_(start_idx=starting_idx, copy=True)


        for interval in intervals:
            start_idx = blocksize-len(leftover_array)
            leftover_array = np.append(leftover_array, interval.data[0:start_idx], axis=0)
            result, remainder = divmod(len(interval.data)-start_idx, blocksize)
            end_idx = start_idx + int(result*blocksize)  # int(AudioSettings.samplerate * AudioSettings.interval_duration)

            if len(leftover_array) == blocksize:
                yield leftover_array, interval_idx
                leftover_array = np.empty((0, self.channels))
            else:
                # if blocksize > len(interval.data) the contents of the interval have already been appended
                interval_idx += 1
                continue

            for i in range(start_idx, end_idx, blocksize):
                yield interval.data[i:i+blocksize], interval_idx

            interval_idx += 1

            if remainder > 0:
                leftover_array = interval.data[end_idx:]
                if interval_idx == len(self):
                    yield leftover_array, interval_idx

    def slice_(self, start_idx: int | None = None, end_idx: int | None = None, *, copy: bool = False) -> Iterator[AudioInterval]:
        if copy:
            return islice(self.deque.copy(), start_idx, end_idx)
        return islice(self.deque, start_idx, end_idx)

    @overload
    def copy_slice(self, start_idx: int | None = None, end_idx: int | None = None, *, to_list: Literal[True]) -> list[AudioInterval]: ...

    @overload
    def copy_slice(self, start_idx: int | None = None, end_idx: int | None = None, *, to_list: Literal[False]) -> deque[AudioInterval]: ...

    @overload
    def copy_slice(self, start_idx: int | None = None, end_idx: int | None = None) -> deque[AudioInterval]: ...

    def copy_slice(self, start_idx: int | None = None, end_idx: int | None = None, *, to_list: bool = False) -> Iterable[AudioInterval]:
        if to_list:
            # TODO: Test performance vs indexing deque in manual_update_note
            return list(self.slice_(start_idx, end_idx))
        return deque(self.slice_(start_idx, end_idx))
        # return buffer_copy

    @classmethod
    def get_total_offset(cls) -> timedelta:
        offset = timedelta(seconds=0)

        for interval in cls.inactive_intervals:
            if interval.end_time is None:
                continue
            offset += interval.end_time - interval.start_time

        return offset

    @classmethod
    def pause(cls, new_state: RecordingState = RecordingState.STOPPED) -> None:
        if RecordingContext.state != RecordingState.RECORDING:
            return
        RecordingContext.set_state(new_state)

        #Get last active time from primary buffer
        last_active_time = buffers["primary"].deque[-1].time
        RecordingContext.last_active_date = last_active_time

        threshold = RecordingContext.last_active_date - RecordingContext.total_offset - GeneralSettings.storage_time_limit
        cls.trim_inactive_intervals(threshold)

        inactive_interval_start = last_active_time + timedelta(seconds=AudioSettings.interval_duration)
        new_inactive_interval = InactiveInterval(start_time=inactive_interval_start)
        cls.inactive_intervals.append(new_inactive_interval)
        audiodb.add_inactive_interval(new_inactive_interval)

    @classmethod
    def trim_inactive_intervals(cls, threshold: datetime) -> None:
        remove_up_to = len(cls.inactive_intervals)

        for i, interval in enumerate(cls.inactive_intervals):

            if interval.end_time is None or interval.start_time > threshold:
                remove_up_to = i
                break

            RecordingContext.total_offset -= interval.end_time - interval.start_time

        del cls.inactive_intervals[:remove_up_to]

    @classmethod
    def update_inactive_interval_end(cls, end_time: datetime) -> None:
        if cls.inactive_intervals and cls.inactive_intervals[-1].end_time is None:
            cls.inactive_intervals[-1].end_time = end_time
            RecordingContext.total_offset += (cls.inactive_intervals[-1].end_time - cls.inactive_intervals[-1].start_time)
            audiodb.update_inactive_interval(cls.inactive_intervals[-1])

    @classmethod
    def resume(cls, offset_sec: float = 0) -> None:
        RecordingContext.set_state(RecordingState.RECORDING)
        RecordingContext.last_active_date = None

    @classmethod
    def get_timing_adjustment(cls, final_time: datetime, line_time: datetime, *, allow_inactive: bool = False) -> timedelta | None:
        offset = timedelta(seconds=0)

        for interval in reversed(cls.inactive_intervals):
            if interval.start_time > final_time:
                continue

            if interval.end_time is None:
                if interval.start_time < line_time:
                    return None
                continue

            if final_time < interval.end_time:
                offset += final_time - interval.start_time
                continue

            if interval.start_time < line_time < interval.end_time:
                if allow_inactive:
                    offset += interval.end_time - line_time
                    break
                return None

            if line_time > interval.end_time:
                break

            offset += interval.end_time - interval.start_time

        return offset

    @overload
    def extract_line_audio(
        self,
        line_time: datetime,
        next_line_time: datetime | None = None,
        save_path: None = None,
    ) -> tuple["deque[AudioInterval] | None", int | None, int | None]: ...

    @overload
    def extract_line_audio(
        self,
        line_time: datetime,
        next_line_time: datetime | None,
        save_path: "str | PathLike",
    ) -> tuple["str | PathLike | None", int | None, int | None]: ...

    def extract_line_audio(
        self,
        line_time: datetime,
        next_line_time: datetime | None = None,
        save_path: "str | PathLike | None" = None,
    ) -> tuple["deque[AudioInterval] | str | PathLike | None", int | None, int | None]:

        logger.debug("extract_line_audio: line_time = %s, next_line_time =  %s", line_time.timestamp(), next_line_time.timestamp() if next_line_time else None)
        line_end = None

        if RecordingContext.state != RecordingState.RECORDING:
            curr_time = AudioBuffer.inactive_intervals[-1].start_time
        else:
            curr_time = datetime.now()

        if curr_time - line_time - RecordingContext.total_offset > AudioBuffer.storage_time_limit:
            logger.info("Line outside Buffer scope")
            return None, None, None

        data_copy = self.copy_slice()

        timing_adjustment = AudioBuffer.get_timing_adjustment(curr_time, line_time)

        if timing_adjustment is None:
            logger.info("No audio at line timestamp")
            return None, None, None

        logger.debug("extract_line_audio: curr_time = %s, timing_adjustment = %s", curr_time.timestamp(), timing_adjustment.total_seconds())

        if next_line_time is not None:
            line_audio_length = (next_line_time - line_time) - AudioBuffer.get_timing_adjustment(next_line_time, line_time)  # ty:ignore[unsupported-operator]
        else:
            line_end = len(data_copy)

        line_start = len(data_copy) - int(((curr_time - line_time) - timing_adjustment).total_seconds() // AudioSettings.interval_duration)

        logger.debug("extract_line_audio: line_start_time = %s, line_start = %s", ((curr_time - line_time) - timing_adjustment).total_seconds(), line_start)

        if line_end is None:
            line_end = line_start + int(line_audio_length.total_seconds() // AudioSettings.interval_duration)

        last_active_interval = line_end

        for i, interval in enumerate(islice(data_copy, line_start+1, line_end)):
            if interval.vad > AudioSettings.vad_threshold:
                last_active_interval = (line_start + 1) + i

        padding = int((AudioSettings.padding / 1000) / AudioSettings.interval_duration)
        line_start = max(line_start - padding, 0)
        line_end = min((last_active_interval+1) + padding, line_end)

        if save_path:
            with sf.SoundFile(file=save_path, mode="w", channels=self.channels, samplerate=AudioSettings.samplerate) as f:
                for interval in islice(data_copy, line_start, line_end):
                    f.write(interval.data)
            return save_path, line_start, line_end

        return data_copy, line_start, line_end


class recordAudioBuffer(threading.Thread):

    def __init__(self, audio_input: AudioInputDevice) -> None:
        super().__init__()
        self.stop_rec = threading.Event()
        self.resume_rec = threading.Event()
        self.PAUSE = 0
        self.audio_input: AudioInputDevice = audio_input

    def stop_recording(self) -> None:
        self.stop_rec.set()
        logger.info("Stop monitoring")

    def resume_recording(self) -> None:
        self.PAUSE = 0
        if RecordingContext.state == RecordingState.PAUSED:
            buffers["primary"].deque.extend(buffers["secondary"].deque)
            AudioBuffer.resume(offset_sec=len(buffers["secondary"])*AudioSettings.interval_duration)
            AudioBuffer.update_inactive_interval_end(buffers["secondary"].deque[0].time)
            logger.info("Resume monitoring")


    def run(self) -> None:
        buffer: AudioBuffer = buffers["primary"]
        secondary_buffer: AudioBuffer = buffers["secondary"]

        self.PAUSE = 0

        record_worker = recordingThread(self.audio_input)
        record_worker.start()

        data_queue = record_worker.queue
        record_worker.recording_started.wait()
        AudioBuffer.resume()

        logger.info("Start monitoring")

        while True:

            if self.stop_rec.is_set():
                AudioBuffer.pause()
                record_worker.stop_recording()
                model.reset()
                break

            _data = data_queue.get()
            received_time = datetime.now()

            speech_prob = model(_data, AudioSettings.samplerate)

            # print(f"prob: {speech_prob};    PAUSE: {self.PAUSE*AudioSettings.interval_duration}; {datetime.now().timestamp()}")
            # logger.debug("PAUSE: %s (%s); speech_prob: %s", self.PAUSE, self.PAUSE*AudioSettings.interval_duration, speech_prob)

            if not sessionsdb.current_session["continuous_recording"]:
                if speech_prob < AudioSettings.vad_threshold:
                    audio_signals.vad_state.emit(1)
                    if RecordingContext.state == RecordingState.RECORDING:
                        self.PAUSE += 1
                else:
                    audio_signals.vad_state.emit(2)
                    self.PAUSE = 0
                    if RecordingContext.state == RecordingState.PAUSED:
                        AudioBuffer.resume()

                if RecordingContext.state == RecordingState.PAUSED:
                    secondary_buffer.update(_data, speech_prob, received_time)
                    continue

                if AudioSettings.pause_threshold < self.PAUSE*AudioSettings.interval_duration:
                    logger.info("Pause monitoring")
                    # print(f"{datetime.now().strftime('%H_%M_%S')}: {self.PAUSE = }, {self.PAUSE*AudioSettings.interval_duration}")
                    secondary_buffer.deque.clear()
                    secondary_buffer.update(_data, speech_prob, received_time)
                    AudioBuffer.pause(new_state=RecordingState.PAUSED)
                    continue
            elif speech_prob < AudioSettings.vad_threshold:
                #TODO: emit signal to indicate no voice
                audio_signals.vad_state.emit(1)
            else:
                #TODO: emit signal to indicate voice activation
                audio_signals.vad_state.emit(2)

            buffer.update(_data, speech_prob, received_time)
