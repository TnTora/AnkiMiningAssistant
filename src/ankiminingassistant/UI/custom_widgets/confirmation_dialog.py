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

from .audio_bar import ScrollableAudioBarPlayer
from .thumbnail import Thumbnail, ThumbnailSelector
from .toggle import Toggle

if TYPE_CHECKING:
    from collections.abc import Sequence

    from util.anki import FoundLine
    from util.audio import AudioInterval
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
        # self.selected_img_idx = 0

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

        self.margin = 10

        # --------------------------------------------------------------------------------------
        # ------------- Audio Preview ----------------------------------------------------------
        # --------------------------------------------------------------------------------------

        # create audio widgets before thumbnails or audiobar creation will stall untill thumbnails are loaded
        if self.audio_data is not None:
            if self.audio_range is None:
                raise ValueError("NotePreviewDialog: no audio_range provided for audio_data")

            self.audio_bar = ScrollableAudioBarPlayer(h=80, audio_data=self.audio_data, start_interval=self.audio_range[0], end_interval=self.audio_range[1])

            self.audio_header = QWidget()
            self.audio_top_label = QLabel("Audio Interval")
            self.audio_top_label.setFont(self.header_font)
            self.audio_top_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

            self.audio_enabled_check = Toggle()
            self.audio_enabled_check.setChecked(True)
            self.audio_enabled_check.toggled.connect(self.audio_bar.setEnabled)

            self.audio_enabled_check.setStyleSheet("margin-top: 2px;")

            self.audio_header_layout = QHBoxLayout()
            self.audio_header_layout.setSpacing(20)
            self.audio_header_layout.setContentsMargins(self.margin, self.margin, self.margin, self.margin)
            self.audio_header_layout.addWidget(self.audio_top_label, alignment=Qt.AlignmentFlag.AlignLeft)

            if self.imgs:
                self.audio_enabled_check.setEnabled(True)
                self.audio_header_layout.addWidget(self.audio_enabled_check, alignment=Qt.AlignmentFlag.AlignRight)
            else:
                self.audio_enabled_check.setEnabled(False)

            self.audio_header.setLayout(self.audio_header_layout)

        # --------------------------------------------------------------------------------------
        # ------------- Image Preview ----------------------------------------------------------
        # --------------------------------------------------------------------------------------

        if self.imgs:
            self.img_selector = ThumbnailSelector(self.imgs)

            self.img_header = QWidget()
            self.img_top_label = QLabel("Image Selection")
            self.img_top_label.setFont(self.header_font)
            self.img_top_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            # self.img_loader_threadpool = QThreadPool()

            self.img_enabled_check = Toggle()
            self.img_enabled_check.setChecked(True)
            self.img_enabled_check.toggled.connect(self.img_selector.setEnabled)

            self.img_enabled_check.setStyleSheet("margin-top: 2px;")

            self.img_header_layout = QHBoxLayout()
            self.img_header_layout.setSpacing(20)
            self.img_header_layout.setContentsMargins(self.margin, self.margin, self.margin, self.margin)
            self.img_header_layout.addWidget(self.img_top_label, alignment=Qt.AlignmentFlag.AlignLeft)

            if self.audio_data:
                self.img_enabled_check.setEnabled(True)
                self.img_header_layout.addWidget(self.img_enabled_check, alignment=Qt.AlignmentFlag.AlignRight)
            else:
                self.img_enabled_check.setEnabled(False)

            self.img_header.setLayout(self.img_header_layout)

        # --------------------------------------------------------------------------------------
        # ------------- Sentence Preview -------------------------------------------------------
        # --------------------------------------------------------------------------------------

        if self.sentence:
            self.sentence_top_label = QLabel("Sentence")
            self.sentence_top_label.setFont(self.header_font)
            self.sentence_top_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            # self.sentence_top_label.setMargin(self.margin)
            self.sentence_top_label.setIndent(0)
            self.sentence_top_label.setStyleSheet(f"margin: {self.margin};")

            self.sentence_font = QFont()
            self.sentence_font.setPointSize(20)

            self.sentence_text_edit = QTextEdit()
            self.sentence_text_edit.setPlainText(self.sentence)
            self.sentence_text_edit.setFixedHeight(100)
            self.sentence_text_edit.setFont(self.sentence_font)
            # self.sentence_text_edit.setStyleSheet("margin: 0px")

        # --------------------------------------------------------------------------------------
        # ------------- Build Layout ------------------------------------------------------------
        # --------------------------------------------------------------------------------------

        self.main_layout = QVBoxLayout()
        self.main_layout.setSpacing(0)
        if self.imgs:
            self.main_layout.addWidget(self.img_header)
            self.main_layout.addWidget(self.img_selector)
            self.main_layout.addSpacerItem(QSpacerItem(5, 15))
        if self.audio_data:
            self.main_layout.addWidget(self.audio_header)
            self.main_layout.addWidget(self.audio_bar)
            self.main_layout.addSpacerItem(QSpacerItem(5, 15))
        if self.sentence:
            self.main_layout.addWidget(self.sentence_top_label, alignment=Qt.AlignmentFlag.AlignLeft)
            self.main_layout.addWidget(self.sentence_text_edit)
        self.main_layout.addWidget(self.buttonBox)
        self.setLayout(self.main_layout)


    def closeEvent(self, event):
        if self.audio_data:
            self.audio_bar.player.stop()


    def getValues(self) -> tuple[int | None, tuple[int, int] | None, str | None]:
        tmp_img_idx = None
        tmp_interval = None
        tmp_sentence = None

        if self.imgs and self.img_enabled_check.isChecked():
            tmp_img_idx = self.img_selector.get_selected_img_idx()
        if self.audio_data and self.audio_enabled_check.isChecked():
            tmp_interval = self.audio_bar.getRange()
        if self.sentence:
            tmp_sentence = self.sentence_text_edit.toPlainText().strip()

        return tmp_img_idx, tmp_interval, tmp_sentence
