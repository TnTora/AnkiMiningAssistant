from datetime import datetime, timedelta
from enum import Enum


class RecordingState(Enum):
    STOPPED = 0
    RECORDING = 1
    PAUSED = 2


recording_state: RecordingState = RecordingState.STOPPED


class RecordingContext:
    state: RecordingState = RecordingState.STOPPED
    last_active_date: datetime | None = None
    total_offset: timedelta = timedelta(seconds=0)
