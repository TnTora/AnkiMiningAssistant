from datetime import datetime, timedelta
from enum import Enum

from PySide6.QtCore import QObject, Signal


class RecordingState(Enum):
    STOPPED = 0
    PAUSED = 1
    RECORDING = 2

class SharedSignals(QObject):
    """
    Signals to communicate with main window.

    Monitoring State: 0 - STOPPED,
                      1 - PAUSED,
                      2 - RECORDING.
    """

    monitoring_state = Signal(int)

signals = SharedSignals()

recording_state: RecordingState = RecordingState.STOPPED


class RecordingContext:
    state: RecordingState = RecordingState.STOPPED
    last_active_date: datetime | None = None
    total_offset: timedelta = timedelta(seconds=0)

    @classmethod
    def set_state(cls, recording_state: RecordingState) -> None:
        signals.monitoring_state.emit(recording_state.value)
        cls.state = recording_state
