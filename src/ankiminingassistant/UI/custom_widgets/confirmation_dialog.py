import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QFont,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from util.audio import AudioInterval, PlayerState

from .audio_bar import AudioBar
from .thumbnail import Thumbnail

if sys.platform in ["win32", "darwin"]:
    from util.audio.player_sd import PlayerWorkerSD
    PlayerWorker = PlayerWorkerSD
else:
    from util.audio.player_sc import PlayerWorkerSC
    PlayerWorker = PlayerWorkerSC

if TYPE_CHECKING:
    from collections.abc import Sequence

    from util.anki import FoundLine
    from util.screenshot import ImageStored


class AlertDialog(QDialog):

    def __init__(self, alert_txt, *args, cancel=False, **kwargs):
        super().__init__(*args, **kwargs)

        self.setWindowTitle("Alert")

        buttons = QDialogButtonBox.StandardButton.Ok

        if cancel:
            buttons = buttons | QDialogButtonBox.StandardButton.Cancel

        QBtn = (
            buttons
        )

        self.buttonBox = QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)

        if cancel:
            self.buttonBox.rejected.connect(self.reject)

        self.alert_label = QLabel(alert_txt)
        self.alert_label.setWordWrap(True)

        self.main_layout = QVBoxLayout()
        self.main_layout.addWidget(self.alert_label, alignment=Qt.AlignmentFlag.AlignHCenter)
        self.main_layout.addWidget(self.buttonBox)
        self.setLayout(self.main_layout)


class SelectLineDialog(QDialog):

    def __init__(self, found_lines: "Sequence[FoundLine]"):
        super().__init__()
        self.lines = found_lines

        self.setWindowTitle("Select Line")

        QBtn = (
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        self.buttonBox = QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(self.reject)

        self.main_label = QLabel("Select correct line: ")
        self.main_label.setWordWrap(True)

        self.line_list = QListWidget()
        self.line_list.setMinimumWidth(500)
        self.line_list.setWordWrap(True)
        self.list_font = QFont()
        self.list_font.setPointSize(20)
        self.line_list.setFont(self.list_font)
        self.line_list.setSpacing(5)
        self.line_list.addItems([f"{found.line.time}: {found.line.text}" for found in self.lines])

        self.main_layout = QVBoxLayout()
        self.main_layout.addWidget(self.main_label)
        self.main_layout.addWidget(self.line_list)
        self.main_layout.addWidget(self.buttonBox)
        self.setLayout(self.main_layout)

    def selected_line(self):
        curr_idx = self.line_list.currentRow()
        if curr_idx > -1:
            return curr_idx



class NotePreviewDialog(QDialog):
    def __init__(  # noqa: PLR0915
        self,
        imgs: "Sequence[ImageStored] | None" = None,
        audio_data: "Sequence[AudioInterval] | None" = None,
        audio_range: tuple[int, int] | None = None,
        sentence: str | None = None,
    ) -> None:

        super().__init__()
        self.imgs = imgs
        self.audio_data = audio_data
        self.audio_range = audio_range
        self.sentence = sentence
        self.selected_img_idx = 0

        self.setWindowTitle("Note Preview")
        # self.setMinimumWidth(600)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        QBtn = (
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )

        self.buttonBox = QDialogButtonBox(QBtn)
        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(self.reject)

        self.header_font = QFont()
        self.header_font.setPointSize(18)

        # --------------------------------------------------------------------------------------
        # ------------- Audio Preview ----------------------------------------------------------
        # --------------------------------------------------------------------------------------

        # create audio widgets before thumbnails or audiobar creation will stall untill thumbnails are loaded
        if self.audio_data is not None:
            if self.audio_range is None:
                raise ValueError("NotePreviewDialog: no audio_range provided for audio_data")

            self.audio_header = QWidget()
            self.audio_top_label = QLabel("Audio Preview")
            self.audio_top_label.setFont(self.header_font)
            self.audio_top_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

            self.audio_enabled_check = QCheckBox()
            self.audio_enabled_check.setChecked(True)
            self.audio_enabled_check.checkStateChanged.connect(self.toggle_audio)

            self.audio_enabled_check.setStyleSheet("margin-top: 2px;")

            self.audio_header_layout = QHBoxLayout()
            self.audio_header_layout.setSpacing(20)
            self.audio_header_layout.addWidget(self.audio_top_label, alignment=Qt.AlignmentFlag.AlignLeft)

            if self.imgs:
                self.audio_enabled_check.setEnabled(True)
                self.audio_header_layout.addWidget(self.audio_enabled_check, alignment=Qt.AlignmentFlag.AlignRight)
            else:
                self.audio_enabled_check.setEnabled(False)

            self.audio_header.setLayout(self.audio_header_layout)



            #TODO: Create a separate ScrollableAudioBarPlayer custom widget
            self.audio_bar = AudioBar(h=80, audio_data=self.audio_data, start_interval=self.audio_range[0], end_interval=self.audio_range[1])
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

        # --------------------------------------------------------------------------------------
        # ------------- Image Preview ----------------------------------------------------------
        # --------------------------------------------------------------------------------------

        if self.imgs:
            self.img_header = QWidget()
            self.img_top_label = QLabel("Image Preview")
            self.img_top_label.setFont(self.header_font)
            self.img_top_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.img_loader_threadpool = QThreadPool()

            self.img_enabled_check = QCheckBox()
            self.img_enabled_check.setChecked(True)
            self.img_enabled_check.checkStateChanged.connect(self.toggle_images)

            self.img_enabled_check.setStyleSheet("margin-top: 2px;")

            self.img_header_layout = QHBoxLayout()
            self.img_header_layout.setSpacing(20)
            self.img_header_layout.addWidget(self.img_top_label, alignment=Qt.AlignmentFlag.AlignLeft)

            if self.audio_data:
                self.img_enabled_check.setEnabled(True)
                self.img_header_layout.addWidget(self.img_enabled_check, alignment=Qt.AlignmentFlag.AlignRight)
            else:
                self.img_enabled_check.setEnabled(False)

            self.img_header.setLayout(self.img_header_layout)

            self.curr_img = Thumbnail(self.imgs[0].img_bytesIO, 400)

            self.thumbnails = []

            for i in range(len(self.imgs)):
                tmp_thumb = Thumbnail(self.imgs[i].img_bytesIO, w=100, index=i, selectable=True, threadpool=self.img_loader_threadpool)
                tmp_thumb.clicked.connect(self.select_img)
                self.thumbnails.append(tmp_thumb)


            self.thumbnails[0].setSelected(True)

            self.side_thumbs_layout = QVBoxLayout()
            self.side_thumbs_layout.setContentsMargins(3, 0, 0, 0)
            for thumb in self.thumbnails:
                self.side_thumbs_layout.addWidget(thumb)

            self.scroll_content = QWidget()
            self.scroll_content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            self.scroll_content.setLayout(self.side_thumbs_layout)

            self.scroll_thumbs = QScrollArea()
            self.scroll_thumbs.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll_thumbs.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll_thumbs.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            self.scroll_thumbs.setViewportMargins(0, 0, 2, 0) 
            self.scroll_thumbs.setMaximumHeight(self.curr_img.sizeHint().height())
            self.scroll_thumbs.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            self.scroll_thumbs.setWidget(self.scroll_content)

            self.thumbs_layout = QHBoxLayout()
            self.thumbs_layout.setSpacing(3)
            self.thumbs_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            self.thumbs_layout.addWidget(self.curr_img)
            self.thumbs_layout.addWidget(self.scroll_thumbs)


        # --------------------------------------------------------------------------------------
        # ------------- Sentence Preview -------------------------------------------------------
        # --------------------------------------------------------------------------------------

        if self.sentence:
            self.sentence_top_label = QLabel("Sentence Preview")
            self.sentence_top_label.setFont(self.header_font)

            self.sentence_font = QFont()
            self.sentence_font.setPointSize(20)

            self.sentence_text_edit = QTextEdit()
            self.sentence_text_edit.setPlainText(self.sentence)
            self.sentence_text_edit.setFixedHeight(100)
            self.sentence_text_edit.setFont(self.sentence_font)

        # --------------------------------------------------------------------------------------
        # ------------- Build Layout ------------------------------------------------------------
        # --------------------------------------------------------------------------------------

        self.main_layout = QVBoxLayout()
        if self.imgs:
            self.main_layout.addWidget(self.img_header)
            self.main_layout.addLayout(self.thumbs_layout)
            self.main_layout.addSpacerItem(QSpacerItem(5, 20))
        if self.audio_data:
            self.main_layout.addWidget(self.audio_header)
            self.main_layout.addWidget(self.scroll_audio)
            self.main_layout.addLayout(self.bottom_audio_layout)
            self.main_layout.addSpacerItem(QSpacerItem(5, 20))
        if self.sentence:
            self.main_layout.addWidget(self.sentence_top_label)
            self.main_layout.addWidget(self.sentence_text_edit)
        self.main_layout.addWidget(self.buttonBox)
        self.setLayout(self.main_layout)

    def closeEvent(self, event):
        if self.audio_data:
            self.player.stop()

    @Slot(int)
    def select_img(self, i: int) -> None:
        self.thumbnails[self.selected_img_idx].setSelected(False)
        self.selected_img_idx = i
        self.thumbnails[self.selected_img_idx].setSelected(True)
        self.curr_img.setImage(self.imgs[i].img_bytesIO)  # ty:ignore[not-subscriptable]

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

    @Slot(Qt.CheckState)
    def toggle_audio(self, state: Qt.CheckState) -> None:
        enabled = state == Qt.CheckState.Checked
        self.audio_bar.setEnabled(enabled)
        self.zoom_slider.setEnabled(enabled)
        self.scroll_audio.setEnabled(enabled)
        self.play_button.setEnabled(enabled)
        self.reset_button.setEnabled(enabled)

    @Slot(Qt.CheckState)
    def toggle_images(self, state: Qt.CheckState) -> None:
        enabled = state == Qt.CheckState.Checked
        self.scroll_thumbs.setEnabled(enabled)
        self.scroll_content.setEnabled(enabled)
        self.curr_img.setEnabled(enabled)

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
        self.audio_bar.setRange(*self.audio_range)  # ty:ignore[not-iterable]
        self.scroll_audio.ensureVisible(int(self.audio_bar.left_handle_x)+200, 0)

    def getValues(self) -> tuple[int | None, tuple[int, int] | None, str | None]:
        tmp_img_idx = None
        tmp_interval = None
        tmp_sentence = None

        if self.imgs and self.img_enabled_check.isChecked():
            tmp_img_idx = self.selected_img_idx
        if self.audio_data and self.audio_enabled_check.isChecked():
            tmp_interval = self.audio_bar.getRange()
        if self.sentence:
            tmp_sentence = self.sentence_text_edit.toPlainText().strip()

        return tmp_img_idx, tmp_interval, tmp_sentence
