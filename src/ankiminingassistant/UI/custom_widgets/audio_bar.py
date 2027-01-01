import sys
from collections.abc import Sequence
from itertools import islice
from math import ceil, floor

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)
from util import audio
from util.audio.shared_components import PlayerState
from util.database import settings

if sys.platform in ["win32", "darwin"]:
    from util.audio.player_sd import PlayerWorkerSD
    PlayerWorker = PlayerWorkerSD
else:
    from util.audio.player_sc import PlayerWorkerSC
    PlayerWorker = PlayerWorkerSC


def calculate_rms(a):
    """Estimate loudness of audio interval."""
    return np.sqrt(np.mean(np.square(a), axis=0))


class AudioBar(QWidget):

    player_cursor_updated = Signal(int)
    zoom_changed = Signal(int)

    # zoom from 1 to 32
    zoom_min = 1
    zoom_max = 32

    interval_w_px = 3
    spacing_px = 2
    interval_and_spacing_px = interval_w_px + spacing_px

    mouse_press_max_distance_cursor = 5
    mouse_press_max_distance_handles = 5

    def __init__(
        self,
        h: int,
        audio_data: Sequence[audio.AudioInterval],
        start_interval: int,
        end_interval: int,
    ) -> None:

        super().__init__()
        self.setMouseTracking(True)

        self.zoom: int = 3

        self.main_unit = 1
        self.sub_unit = 0.1
        self.one_sec_interval_px = self.interval_and_spacing_px/(settings.audio.interval_duration*self.zoom)
        self.sub_unit_px = round(self.sub_unit * self.one_sec_interval_px)
        self.main_unit_px = round(self.main_unit/self.sub_unit) * self.sub_unit_px

        self.audio_data = audio_data
        self.total_intervals: int = len(self.audio_data)
        self.zoomed_out_intervals: int = ceil(self.total_intervals/self.zoom)

        w: int = self.spacing_px + (self.zoomed_out_intervals * self.interval_and_spacing_px)
        self.setFixedWidth(w)
        self.setFixedHeight(h)

        self.intervals_rms_vad = np.empty((self.zoomed_out_intervals, 2))
        self.intervals_rms_vad.fill(None)

        self.calculate_intervals()
        self.peak = np.max(self.intervals_rms_vad[:,0])

        self.left_handle: int = start_interval
        self.right_handle: int = end_interval

        self.left_handle_x: int | float = self.spacing_px + self.left_handle/self.zoom * self.interval_and_spacing_px
        self.right_handle_x: int | float = self.interval_and_spacing_px + self.right_handle/self.zoom * self.interval_and_spacing_px
        self._handle_pressed = None

        self.playable = False
        self.player_cursor = -1
        self.player_cursor_x = 0

        self.old_mouse_pos_x = None

    def calculate_intervals(self, start_idx: int | None = None, end_idx: int | None = None) -> None:
        """
        Calculate intervals to draw.

        Merge audio intervals based on zoom attribute and calculate
        their respective rms.
        """
        start_idx: int = (start_idx or 0) * self.zoom
        end_idx: int = end_idx*self.zoom if end_idx is not None else self.total_intervals
        tmp_interval = np.empty((0, audio.buffers["primary"].channels))
        tmp_vad = False
        i: int = start_idx
        for interval in islice(self.audio_data, start_idx, end_idx):
            if not np.isnan(self.intervals_rms_vad[floor(i/self.zoom)][0]):
                i += 1
                continue

            tmp_interval = np.append(tmp_interval, interval.data, axis=0)
            tmp_vad = tmp_vad or interval.vad > settings.audio.vad_threshold

            i += 1
            if i % self.zoom != 0:
                continue

            rms = np.max(calculate_rms(tmp_interval))
            self.intervals_rms_vad[floor((i-1)/self.zoom)] = [rms, tmp_vad]

            tmp_interval = np.empty((0, audio.buffers["primary"].channels))
            tmp_vad = False
        if len(tmp_interval) > 0:
            rms = np.max(calculate_rms(tmp_interval))
            self.intervals_rms_vad[-1] = [rms, tmp_vad]

    def setZoom(self, scale: int) -> None:
        """Update zoom and attributes depending on its value."""
        if self.zoom == scale:
            return

        self.zoom = scale
        self.zoomed_out_intervals: int = ceil(self.total_intervals/self.zoom)

        self.intervals_rms_vad = np.empty((self.zoomed_out_intervals, 2))
        self.intervals_rms_vad.fill(None)

        w = self.spacing_px + (self.zoomed_out_intervals * self.interval_and_spacing_px)
        self.setFixedWidth(w)
        self.update_units()
        self.update()

    def setPlayable(self, playable: bool) -> None:  # noqa: FBT001
        """Display player cursor."""
        self.playable = playable
        self.player_cursor = max(self.player_cursor, 0) if playable else -1
        self.player_cursor_x = max(self.player_cursor_x, 0) if playable else -10
        self.update()

    def setPlayerCursor(self, cursor: int) -> None:
        """Set cursor to a specific interval."""
        min_interval = self.left_handle or 0
        max_interval = self.right_handle or self.total_intervals

        if cursor < min_interval or cursor > max_interval:
            return

        self.player_cursor = cursor
        self.update()

    def setRange(self, start: int, end: int) -> None:
        """Set values for left_handle and right_handle delimiting selection."""
        self.left_handle = start
        self.right_handle = end
        self.left_handle_x = self.spacing_px + self.left_handle/self.zoom * self.interval_and_spacing_px
        self.right_handle_x = self.interval_and_spacing_px + self.right_handle/self.zoom * self.interval_and_spacing_px

        if self.playable:
            self.player_cursor = start
            self.player_cursor_updated.emit(self.player_cursor)

        self.update()

    def getRange(self) -> tuple[int, int]:
        return self.left_handle, self.right_handle+1

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return

        pos_x = event.pos().x()

        if abs(pos_x - self.player_cursor_x) < self.mouse_press_max_distance_cursor:
            self._handle_pressed = "player"
        elif abs(pos_x - self.left_handle_x) < self.mouse_press_max_distance_handles:
            self._handle_pressed = "left"
        elif abs(pos_x - self.right_handle_x) < self.mouse_press_max_distance_handles:
            self._handle_pressed = "right"
        elif self.left_handle_x < pos_x < self.right_handle_x:
            self._handle_pressed = "selection"
            self.old_mouse_pos_x = pos_x
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return

        if self._handle_pressed in ["player", "selection"] and self.playable:
            self.player_cursor_updated.emit(self.player_cursor)

        self._handle_pressed = None
        self.old_mouse_pos_x = None

    def move_left_handle(self, new_pos: float) -> None:
        # Mantain at least 3 times the max_distance to prevent elements interactive zones to overlap
        min_intervals_diff = ceil(3*self.mouse_press_max_distance_handles/self.interval_and_spacing_px)*self.zoom
        if new_pos > self.right_handle_x - 3*self.mouse_press_max_distance_handles:
            self.left_handle = self.right_handle - min_intervals_diff
        else:
            # self.left_handle_x = self.spacing_px + self.left_handle/self.zoom * self.interval_and_spacing_px
            self.left_handle = max(int((new_pos - self.spacing_px)*self.zoom/self.interval_and_spacing_px), 0)

        if new_pos > self.player_cursor_x and self.playable:
            self.player_cursor = self.left_handle

        self.update()

    def move_right_handle(self, new_pos: float) -> None:
        # Mantain at least 3 times the max_distance to prevent elements interactive zones to overlap
        min_intervals_diff = ceil(3*self.mouse_press_max_distance_handles/self.interval_and_spacing_px)*self.zoom
        if new_pos < self.left_handle_x + 3*self.mouse_press_max_distance_handles:
            self.right_handle = self.left_handle + min_intervals_diff
        else:
            self.right_handle = min(int((new_pos - self.spacing_px)*self.zoom/self.interval_and_spacing_px), self.total_intervals)

        if new_pos < self.player_cursor_x and self.playable:
            self.player_cursor = self.right_handle

        self.update()

    def move_player_cursor(self, new_pos: float) -> None:
        min_interval = self.left_handle or 0
        max_interval = self.right_handle or self.total_intervals
        tmp_interval = int((new_pos - (self.spacing_px + self.interval_w_px/2)) * self.zoom/self.interval_and_spacing_px)

        if tmp_interval < min_interval:
            self.player_cursor = min_interval
        elif tmp_interval > max_interval:
            self.player_cursor = max_interval
        else:
            self.player_cursor = tmp_interval

        self.update()

    def move_selection_box(self, new_pos: float) -> None:
        if self.old_mouse_pos_x is None:
            return

        diff_x = new_pos - self.old_mouse_pos_x
        diff = round(diff_x * self.zoom/self.interval_and_spacing_px)
        self.old_mouse_pos_x = new_pos

        if self.left_handle+diff < 0:
            diff = -self.left_handle
        elif self.right_handle+diff > self.total_intervals:
            diff = self.total_intervals - self.right_handle

        self.left_handle += diff
        self.right_handle += diff
        if self.playable:
            self.player_cursor += diff
        self.update()

    def update_mouse_cursor_shape(self, pos_x: int) -> None:
        if abs(pos_x - self.player_cursor_x) < self.mouse_press_max_distance_cursor:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif (abs(pos_x - self.left_handle_x) < self.mouse_press_max_distance_handles
              or abs(pos_x - self.right_handle_x) < self.mouse_press_max_distance_handles):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif self.left_handle_x < pos_x < self.right_handle_x:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos_x = event.pos().x()

        if self._handle_pressed is None:
            self.update_mouse_cursor_shape(pos_x)
        elif self._handle_pressed == "left":
            self.move_left_handle(pos_x)
        elif self._handle_pressed == "right":
            self.move_right_handle(pos_x)
        elif self._handle_pressed == "player":
            self.move_player_cursor(pos_x)
        elif self._handle_pressed == "selection":
            self.move_selection_box(pos_x)

    def to_seconds_from_end(self, pixels: float) -> float:
        return (self.width() - pixels - self.spacing_px)/self.one_sec_interval_px

    def update_units(self) -> None:
        if self.zoom < 5:  # noqa: PLR2004
            self.main_unit = 1
            self.sub_unit = 0.1
        elif self.zoom < 10:  # noqa: PLR2004
            self.main_unit = 2
            self.sub_unit = 0.4
        elif self.zoom < 25:  # noqa: PLR2004
            self.main_unit = 2
            self.sub_unit = 1
        else:
            self.main_unit = 5
            self.sub_unit = 2.5

        self.one_sec_interval_px = self.interval_and_spacing_px/(settings.audio.interval_duration*self.zoom)
        self.sub_unit_px = round(self.sub_unit * self.one_sec_interval_px)
        self.main_unit_px = round(self.main_unit/self.sub_unit) * self.sub_unit_px

    def draw_bars(self, painter: QPainter, start_idx: int, end_idx: int) -> None:
        self.calculate_intervals(start_idx, end_idx)
        voice_color = QColor(216, 191, 65) if self.isEnabled() else QColor(150, 150, 150)
        no_voice_color = QColor(20, 20, 20)

        pen = QPen()
        pen.setColor(no_voice_color)

        brush = QBrush()
        brush.setColor(no_voice_color)
        brush.setStyle(Qt.BrushStyle.SolidPattern)

        pen_voice = QPen()
        pen_voice.setColor(voice_color)

        brush_voice = QBrush()
        brush_voice.setColor(voice_color)
        brush_voice.setStyle(Qt.BrushStyle.SolidPattern)

        bar_x_pos = self.spacing_px + start_idx*self.interval_and_spacing_px

        for i in range(start_idx, end_idx):
            rms, vad = self.intervals_rms_vad[i]

            if vad:
                painter.setPen(pen_voice)
                painter.setBrush(brush_voice)
            else:
                painter.setPen(pen)
                painter.setBrush(brush)

            bar_heigth = (rms/self.peak) * (painter.device().height()-6)
            bar_y_pos = (painter.device().height() - bar_heigth)/2
            painter.drawRoundedRect(QRectF(bar_x_pos, bar_y_pos, self.interval_w_px, bar_heigth), 1, 3)
            bar_x_pos += self.interval_and_spacing_px

    def draw_selection_box(self, painter: QPainter) -> None:
        if self.isEnabled():
            selection_color_pen = QColor(252, 115, 10)
            selection_color_brush = QColor(252, 115, 10, 127)
        else:
            selection_color_pen = QColor(30, 30, 30)
            selection_color_brush = QColor(50, 50, 50, 127)


        pen = QPen()
        brush = QBrush()
        brush.setStyle(Qt.BrushStyle.SolidPattern)

        pen.setColor(selection_color_pen)
        painter.setPen(pen)
        brush.setColor(selection_color_brush)
        painter.setBrush(brush)

        selection_w = (self.interval_w_px + (self.right_handle - self.left_handle)*self.interval_and_spacing_px)/self.zoom
        self.left_handle_x = self.spacing_px + self.left_handle/self.zoom * self.interval_and_spacing_px
        self.right_handle_x = self.left_handle_x + selection_w
        painter.drawRect(QRectF(self.left_handle_x, 0, selection_w, painter.device().height()))

        handles_font = QFont()
        handles_font.setPixelSize(10)
        fm = QFontMetrics(handles_font)
        painter.setFont(handles_font)
        pen.setColor(QColor(0, 0, 0))
        painter.setPen(pen)

        # Draw left timestamp
        left_to_sec = self.to_seconds_from_end(self.left_handle_x)
        left_msec = round((left_to_sec % 1)*1000)
        left_min, left_sec = divmod(left_to_sec, 60)
        left_time_str = f"-{int(left_min):02d}:{int(left_sec):02d}.{left_msec:03d} "
        left_txt_rect = fm.boundingRect(left_time_str).translated(int(self.left_handle_x), 0)

        # Move left timestamp if too close to right handle
        if selection_w < 2*(left_txt_rect.width()+5):
            left_txt_rect.translate(3, painter.device().height()-left_txt_rect.height()-2)
        else:
            left_txt_rect.translate(3, painter.device().height()-1)

        painter.drawText(left_txt_rect, left_time_str)

        # Draw rigth timestamp
        right_to_sec = max(self.to_seconds_from_end(self.right_handle_x), 0)
        right_msec = round((right_to_sec % 1)*1000)
        right_min, right_sec = divmod(right_to_sec, 60)
        right_time_str = f"-{int(right_min):02d}:{int(right_sec):02d}.{right_msec:03d} "
        right_txt_rect = fm.boundingRect(right_time_str).translated(int(self.right_handle_x), 0)
        right_txt_rect.translate(-right_txt_rect.width()-3, painter.device().height()-1)
        painter.drawText(right_txt_rect, right_time_str)

    def draw_timeline(self, painter: QPainter, start_px: int, end_px: int) -> None:
        pen = QPen()
        pen.setColor(QColor(30, 30, 30))
        painter.setPen(pen)

        current_px = start_px

        while current_px < end_px:
            if abs((self.width() - current_px - self.spacing_px) % self.main_unit_px) < 0.01:  # noqa: PLR2004
                painter.drawLine(QPointF(current_px, 0), QPointF(current_px, 10))
            else:
                painter.drawLine(QPointF(current_px, 0), QPointF(current_px, 5))
            current_px += self.sub_unit_px


    def paintEvent(self, event: QPaintEvent) -> None:
        # Draw only visible elements plus a few on either side.
        start_idx = max(((event.rect().x() - self.spacing_px)//self.interval_and_spacing_px)-10, 0)
        end_idx = ((event.rect().x()+event.rect().width() - self.spacing_px)//self.interval_and_spacing_px)+10
        end_idx = min(end_idx, self.zoomed_out_intervals)

        if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark:
            background_color = QColor(100, 100, 100)
        else:
            background_color = QColor(245, 245, 245)

        painter = QPainter(self)
        pen = QPen()
        pen.setColor(background_color)
        painter.setPen(pen)
        brush = QBrush()
        brush.setColor(background_color)
        brush.setStyle(Qt.BrushStyle.SolidPattern)
        painter.setBrush(brush)

        # Draw Background
        painter.drawRect(event.rect())

        # Draw audio intervals as bars
        self.draw_bars(painter, start_idx, end_idx)

        # Draw Selection box
        if self.left_handle is not None and self.right_handle is not None:
            self.draw_selection_box(painter)

        # Draw Player Cursor
        if self.playable:
            player_cursor_color = QColor(237, 34, 16)
            pen.setColor(player_cursor_color)
            pen.setWidth(1)
            painter.setPen(pen)
            self.player_cursor_x = self.spacing_px + self.interval_w_px/2 + self.player_cursor/self.zoom * self.interval_and_spacing_px
            painter.drawLine(QPointF(self.player_cursor_x, 0), QPointF(self.player_cursor_x, painter.device().height()))

        # Draw timeline lined up with last interval
        start_px = self.width() - floor((self.width() - event.rect().x() - self.spacing_px)/self.sub_unit_px) * self.sub_unit_px - self.spacing_px
        end_px = event.rect().x()+event.rect().width()
        self.draw_timeline(painter, start_px, end_px)

        painter.end()


class ScrollableAudioBarPlayer(QWidget):

    def __init__(
        self,
        h: int,
        audio_data: Sequence[audio.AudioInterval],
        start_interval: int,
        end_interval: int,
        parent: QWidget | None = None
    ) -> None:

        super().__init__(parent)
        self.h = h
        self.audio_data = audio_data
        self.start_interval = start_interval
        self.end_interval = end_interval
        self.original_selection = (start_interval, end_interval)

        self.audio_bar = AudioBar(h=80, audio_data=self.audio_data, start_interval=self.start_interval, end_interval=self.end_interval)
        self.audio_bar.setPlayable(False)

        self.audio_bar.player_cursor_updated.connect(
            self.update_bar_cursor
        )

        self.zoom_slider = QSlider()
        self.zoom_slider.setOrientation(Qt.Orientation.Horizontal)
        self.zoom_slider.setMinimum(0)
        self.zoom_slider.setMaximum(31)
        self.zoom_slider.setValue(self.audio_bar.zoom_max - self.audio_bar.zoom)
        self.zoom_slider.setFixedWidth(100)
        # self.zoom_slider.setInvertedAppearance(True)

        self.zoom_slider.valueChanged.connect(
            self.update_zoom
        )

        self.scroll_audio = QScrollArea()
        self.scroll_audio.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_audio.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll_audio.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # self.scroll_audio.setMaximumWidth(500)
        self.scroll_audio.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Minimum)
        self.scroll_audio.setWidget(self.audio_bar)
        self.scroll_audio.setStyleSheet("""
            QScrollArea{
                border: 1px solid #909090;
                border-radius:2px;
            }
        """)

        self.scroll_audio.ensureVisible(int(self.audio_bar.left_handle_x), 0, xmargin=self.scroll_audio.width()-100)

        self.player_state = PlayerState()
        self.player = PlayerWorker(self.player_state, audio_data=self.audio_data)

        self.play_button = QPushButton("Play")
        self.play_button.clicked.connect(self.playAudio)
        self.player_state.signals.cursor_update.connect(
            self.update_cursor
        )
        self.player_state.setCursor(self.audio_bar.left_handle)

        self.reset_button = QPushButton("Reset Selection")
        self.reset_button.clicked.connect(self.reset_selection)

        self.zoom_label = QLabel("Zoom:")
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.zoom_label.setContentsMargins(0, 0, 0, 4)
        # TODO: change label text to zoom icon

        self.bottom_audio_layout = QHBoxLayout()
        self.bottom_audio_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.bottom_audio_layout.addWidget(self.play_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.bottom_audio_layout.addWidget(self.reset_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.bottom_audio_layout.addSpacerItem(QSpacerItem(50, 5, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed))
        self.bottom_audio_layout.addWidget(self.zoom_label, alignment=Qt.AlignmentFlag.AlignRight)
        self.bottom_audio_layout.addWidget(self.zoom_slider, alignment=Qt.AlignmentFlag.AlignRight)
        self.bottom_audio_layout.setStretch(1, 1)

        self.main_layout = QVBoxLayout()
        self.main_layout.setContentsMargins(0, 0, 0, 0)

        self.main_layout.addWidget(self.scroll_audio)
        self.main_layout.addSpacerItem(QSpacerItem(5, 5))
        self.main_layout.addLayout(self.bottom_audio_layout)

        self.setLayout(self.main_layout)


    def getRange(self) -> tuple[int, int]:
        return self.audio_bar.getRange()

    @Slot(int)
    def update_bar_cursor(self, cursor):
        self.player_state.setCursor(cursor)

    @Slot(int)
    def update_bar_zoom(self, zoom):
        self.zoom_slider.setValue(zoom)

    @Slot(int)
    def update_cursor(self, cursor: int) -> None:
        if cursor < self.audio_bar.left_handle:
            cursor = self.audio_bar.left_handle
            self.audio_bar.setPlayerCursor(cursor=self.audio_bar.left_handle)
        elif cursor >= self.audio_bar.right_handle:
            # cursor = self.audio_bar.right_handle
            self.player.stop()
            self.play_button.setText("Play")
            # self.audio_bar.setPlayerCursor(cursor=self.audio_bar.right_handle)
            self.audio_bar.setPlayable(False)
            return
        else:
            self.audio_bar.setPlayerCursor(cursor)

        cursor_x = self.audio_bar.spacing_px + self.audio_bar.interval_w_px/2 + cursor/self.audio_bar.zoom * self.audio_bar.interval_and_spacing_px
        if self.player_state.playing:
            self.scroll_audio.ensureVisible(int(cursor_x), 0)

    @Slot(int)
    def update_zoom(self, value: int) -> None:
        value = self.audio_bar.zoom_max - value
        self.audio_bar.setZoom(value)
        self.scroll_audio.ensureVisible(int(self.audio_bar.left_handle_x), 0, xmargin=self.scroll_audio.width()-100)

    @Slot()
    def reset_selection(self) -> None:
        self.audio_bar.setRange(*self.original_selection)
        self.scroll_audio.ensureVisible(int(self.audio_bar.left_handle_x)+200, 0)

    @Slot()
    def playAudio(self) -> None:
        if self.player_state.playing:
            self.play_button.setText("Play")
            self.player.stop()
        else:
            if self.audio_bar.player_cursor < 0:
                self.player_state.setCursor(self.audio_bar.left_handle)
                self.audio_bar.setPlayerCursor(self.audio_bar.left_handle)
            self.audio_bar.setPlayable(True)
            self.play_button.setText("Pause")
            self.player = PlayerWorker(self.player_state, audio_data=self.audio_data)
            self.player.start()
