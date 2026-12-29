import sys
from datetime import datetime
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING

if (main_path := Path(__file__).parent.resolve()) not in sys.path:
    sys.path.insert(0, str(main_path))
    # print(*sys.path, sep="\n")

from PySide6.QtCore import (
    # QCoreApplication,
    QItemSelectionModel,
    QObject,
    QRunnable,
    QSignalBlocker,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QFont,
    QIcon,
    QMouseEvent,
    QPalette,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from UI.custom_widgets import CalibrationDialog, RegionSelect, StatusIndicator
from UI.custom_widgets.confirmation_dialog import (
    AlertDialog,
    NotePreviewDialog,
    SelectLineDialog,
)
from UI.settings_gui import SettingsWindow
from util import anki, audio, database, screenshot, shared
from util import sockets as util_sockets
from util.database import (
    audiodb,
    imagedb,
    linedb,
    sessionsdb,
    settings,
)
from util.logging_setup import get_logger
from util.platform_util import (
    Window,
    config_path,
    getAllApps,
    getAppWindows,
    is_wayland,
    platform,
)

if platform == "darwin":
    from util.AggregateDevice import createAggregateDevice, destroyAggregateDevice
    from util.platform_util import check_and_ask_recording_permission



if platform in ["win32", "darwin"]:
    from util.audio.player_sd import PlayerWorkerSD
    PlayerWorker = PlayerWorkerSD
else:
    from util.audio.player_sc import PlayerWorkerSC
    PlayerWorker = PlayerWorkerSC

if TYPE_CHECKING:
    from util.custom_typings import AudioInputDevice, Session, SessionKeysBool


logger = get_logger()


def _startMonitoring(audio_input: "AudioInputDevice", window: Window | None) -> None:
    screen_region=sessionsdb.current_session["screen_region"] if sessionsdb.current_session["use_screen_region"] else None

    database.db_update_manager = database.DBUpdateManager(
        database.database_path,
        audio.buffers["primary"],
        util_sockets.text_stored
    )
    database.db_update_manager.start()

    audio.record_audio_buffer = audio.recordAudioBuffer(audio_input)
    audio.record_audio_buffer.start()

    if window or screen_region:
        screenshot.screenshot_manager = screenshot.ScreenshotManager(
            interval=settings.image.capture_interval,
            window=window,
            screen_region=screen_region
        )
        screenshot.screenshot_manager.start()

    util_sockets.ws_server = util_sockets.WebsocketManagerThread(
        ws_port=settings.general.ws_port,
        listen_urls=settings.general.listen_urls,
        window=window,
        screen_region=screen_region
    )
    util_sockets.ws_server.start()


def _stopMonitoring() -> None:

    if audio.record_audio_buffer is not None:
        audio.record_audio_buffer.stop_recording()
        audio.record_audio_buffer.join()
        audio.record_audio_buffer = None

    if screenshot.screenshot_manager is not None:
        screenshot.screenshot_manager.stop_recording()
        screenshot.screenshot_manager.join()
        screenshot.screenshot_manager = None

    if database.db_update_manager is not None:
        database.db_update_manager.stop()
        database.db_update_manager.join()
        database.db_update_manager = None

    if util_sockets.ws_server:
        util_sockets.ws_server.stop_server()


if is_wayland:
    from util.platform_util import set_sources, start_screencapture, stop_screencapture
    def startMonitoring(audio_input) -> None:
        src_type = "MONITOR" if sessionsdb.current_session["use_screen_region"] else "WINDOW"
        start_screencapture(src_type=src_type)
        _startMonitoring(audio_input)

    def stopMonitoring():
        _stopMonitoring()
        stop_screencapture()
else:
    startMonitoring = _startMonitoring
    stopMonitoring = _stopMonitoring


class UpdateSignals(QObject):
    update_apps = Signal(list, int)
    update_windows = Signal(list, int)

class UpdateWorker(QRunnable):

    def __init__(self, parent):
        super().__init__()
        self.parent = parent
        self.signals = UpdateSignals()
        self.stop_event = False

    def stop(self):
        self.stop_event = True

    @Slot()
    def run(self):
        try:
            while not self.stop_event:
                self.update_apps_windows()
                sleep(1)
        except RuntimeError:
            self.stop()

    def update_apps_windows(self):
        """Update apps and windows selection QComboBox."""
        if self.parent.app_select.view().isVisible() or self.parent.window_select.view().isVisible():
            return

        if sessionsdb.current_session["use_screen_region"]:
            return

        if self.parent.app_select.currentText == "**No App Selected**":
            self.parent.apps = getAllApps()
            app_names = [a.localizedName() for a in self.parent.apps]
            self.signals.update_apps.emit(app_names, -1)
        else:
            self.parent.apps = getAllApps()
            app_names = [a.localizedName() for a in self.parent.apps]

            try:
                curr_app_idx = self.parent.apps.index(self.parent.curr_app)
                self.signals.update_apps.emit(app_names, curr_app_idx)
            except ValueError:
                self.signals.update_apps.emit(app_names, -1)
                self.signals.update_windows.emit([], -1)
                return

            self.parent.windows = getAppWindows(self.parent.apps[curr_app_idx])

            win_titles = [w.title for w in self.parent.windows]

            try:
                curr_win_idx = self.parent.windows.index(self.parent.curr_win)
                self.signals.update_windows.emit(win_titles, curr_win_idx)
            except ValueError:
                self.signals.update_windows.emit(win_titles, -1)


class SessionComboBox(QComboBox):

    def __init__(self):
        super().__init__()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        new_name = self.currentText()

        if not new_name:
            return
        if new_name == settings.general.last_session:
            return

        try:
            sessionsdb.rename_session(settings.general.last_session, new_name)
        except ValueError:
            # TODO: inform user
            pass
        else:
            # settings.general.last_session = new_name
            settings.update_option(
                "general",
                "last_session",
                new_name
            )

        with QSignalBlocker(self) as blocker:
            curr_idx = self.currentIndex()
            self.clear()
            self.addItems(list(sessionsdb.sessions_dict.keys()))
            self.setCurrentIndex(curr_idx)


class ClickableLabel(QLabel):
    clicked = Signal()

    def __init__(self, text: str) -> None:
        super().__init__(text)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit()


class MainWindow(QMainWindow):
    def __init__(self):  # noqa: PLR0915
        super().__init__()

        # Secondary Windows
        self.settings_window = None
        self.screen_region_window = None
        self.calibration_window = None
        self.confirm_dialog = None

        # Miscellaneous Variables
        self.lines_shown = False
        self.with_lines_height = None
        self.apps = getAllApps()
        self.curr_app = None
        self.windows: list = []
        self.curr_win = None
        self.audio_inputs, preferred_idx = audio.get_audio_inputs()
        self.audio_input: AudioInputDevice | None = None
        self.player_state = audio.PlayerState()

        self.av_monitoring = False

        self.setWindowTitle("AnkiMiningAssistant")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus()

        # --------------------------------------------------------------------------------------
        # ------------- Creating Widgets -------------------------------------------------------
        # --------------------------------------------------------------------------------------

        # ------------- Session GroupBox -------------------------------------------------------

        self.session_box = QGroupBox("Session")
        self.session_box.setFixedWidth(280)
        self.session_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self.session_select = SessionComboBox()  #QComboBox()
        self.session_select.setEditable(True)
        self.session_select.addItems(list(sessionsdb.sessions_dict.keys()))
        self.session_select.currentIndexChanged.connect(self.set_session)
        # self.session_select.focusOutEvent = self.update_session_name

        self.del_session_button = QPushButton("-")
        self.del_session_button.setFixedWidth(self.session_select.sizeHint().height())
        self.del_session_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.del_session_button.released.connect(self.del_session)

        self.new_session_button = QPushButton("+")
        self.new_session_button.setFixedWidth(self.session_select.sizeHint().height())
        self.new_session_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.new_session_button.released.connect(self.add_session)

        self.app_sel_label = QLabel("App: ")
        self.app_sel_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum)

        self.app_select = QComboBox()
        self.app_select.addItems([a.localizedName() for a in self.apps])
        self.app_select.addItem("**No App Selected**")
        self.app_select.setCurrentIndex(-1)
        self.app_select.activated.connect(self.set_app)

        self.win_sel_label = QLabel("Window: ")

        self.window_select = QComboBox()
        self.window_select.addItem("**No Window Selected**")
        self.window_select.activated.connect(self.set_window)

        if is_wayland:
            self.select_source_button = QPushButton("Select Source")
            self.select_source_button.clicked.connect(set_sources)

        self.audio_input_sel_label = QLabel("Audio Input: ")

        self.audio_input_select = QComboBox()
        self.audio_input_select.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.audio_input_select.addItems([audio_input.name for audio_input in self.audio_inputs])
        self.audio_input_select.addItem("**No Input Selected**")
        self.audio_input_select.currentIndexChanged.connect(self.set_audio_input)

        self.audio_input_refresh_button_font = QFont()
        self.audio_input_refresh_button_font.setPixelSize(20)

        self.audio_input_refresh_button = QPushButton("⟳")
        self.audio_input_refresh_button.setFixedWidth(self.audio_input_select.sizeHint().height())
        self.audio_input_refresh_button.setFixedHeight(self.audio_input_select.sizeHint().height())
        self.audio_input_refresh_button.setFont(self.audio_input_refresh_button_font)
        self.audio_input_refresh_button.setStyleSheet("QPushButton { padding: 0px; padding-bottom: 2px}")
        self.audio_input_refresh_button.released.connect(self.refresh_audio_inputs)

        self.screen_region_check = QCheckBox("Use screen region: ")
        self.screen_region_check.checkStateChanged.connect(
            self.toggle_screen_region
        )

        self.screen_region_button = QPushButton("Set")
        self.screen_region_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.screen_region_button.clicked.connect(self.open_screen_region)

        self.continuous_recording = QCheckBox("Continuous Recording")

        if settings.audio.continuous_recording:
            self.continuous_recording.setCheckState(Qt.CheckState.Checked)

        self.continuous_recording.checkStateChanged.connect(
            self.set_check_setting_slot_gen("continuous_recording")
        )

        # ------------- Tool Buttons -------------------------------------------------------

        # Screenshot Button
        self.rec_screen_button = QToolButton()
        self.rec_screen_button.setIcon(QIcon(str(main_path / "assets/screenshot_button.png")))
        self.rec_screen_button.setIconSize(QSize(25, 25))
        self.rec_screen_button.setMinimumWidth(40)
        self.rec_screen_button.setMinimumHeight(40)
        self.rec_screen_button.released.connect(
            self.update_note_button_slot_gen(update_img=True, update_audio=False)
        )

        # Audio Button
        self.rec_audio_button = QToolButton()
        self.rec_audio_button.setIcon(QIcon(str(main_path / "assets/audio_button.png")))
        self.rec_audio_button.setIconSize(QSize(25, 25))
        self.rec_audio_button.setMinimumWidth(40)
        self.rec_audio_button.setMinimumHeight(40)
        self.rec_audio_button.released.connect(
            self.update_note_button_slot_gen(update_img=False, update_audio=True)
        )

        # Screenshot/Audio Button
        self.rec_both_button = QToolButton()
        self.rec_both_button.setIcon(QIcon(str(main_path / "assets/screenshot_audio_button.png")))
        self.rec_both_button.setIconSize(QSize(30, 30))
        self.rec_both_button.setMinimumWidth(40)
        self.rec_both_button.setMinimumHeight(40)
        self.rec_both_button.released.connect(
            self.update_note_button_slot_gen(update_img=True, update_audio=True)
        )

        # ------------- Anki GroupBox -------------------------------------------------------

        self.anki_box = QGroupBox("Anki")
        self.anki_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.anki_box.setMinimumWidth(370)
        # self.anki_box.setMaximumHeight(180)

        self.anki_font = QFont()
        self.anki_font.setPointSize(18)
        self.anki_last_card = QLabel()
        self.anki_last_card.setFont(self.anki_font)
        self.sentence_font = QFont()
        self.sentence_font.setPointSize(15)
        self.anki_sentence = QLabel()
        self.anki_sentence.setMinimumHeight(100)
        self.anki_sentence.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.anki_sentence.setWordWrap(True)
        self.anki_sentence.setFont(self.sentence_font)

        self.anki_note_refresh_button_font = QFont()
        self.anki_note_refresh_button_font.setPixelSize(20)

        # Refresh button geometry is set in the layout section
        self.anki_note_refresh_button = QPushButton("⟳", self.anki_box)
        self.anki_note_refresh_button.setFont(self.anki_note_refresh_button_font)
        self.anki_note_refresh_button.setStyleSheet("QPushButton { padding: 0px; padding-bottom: 2px}")
        self.anki_note_refresh_button.setFixedSize(21,21)
        self.anki_note_refresh_button.released.connect(self.refresh_anki_note)

        self.auto_update_check = QCheckBox("Auto Update")

        self.auto_update_check.checkStateChanged.connect(
            self.set_check_setting_slot_gen("auto_update")
        )
        self.open_in_browser_check = QCheckBox("Open in Browser")

        self.open_in_browser_check.checkStateChanged.connect(
            self.set_check_setting_slot_gen("open_in_browser")
        )

        self.preview_note_check = QCheckBox("Preview Note")

        self.preview_note_check.checkStateChanged.connect(
            self.set_check_setting_slot_gen("preview_note")
        )


        self.anki_monitoring_type_label = QLabel("Monitor: ")
        self.last_note_radio = QRadioButton("last note")
        self.selected_note_radio = QRadioButton("selected note")
        if sessionsdb.current_session["monitor_last_note"]:
            self.last_note_radio.setChecked(True)
        else:
            self.selected_note_radio.setChecked(True)
        self.last_note_radio.toggled.connect(self.set_anki_monitoring_last_note)

        # ------------- Monitoring Bar -------------------------------------------------------

        self.monitoring_button = QPushButton("Start Monitoring")
        self.monitoring_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.monitoring_button.released.connect(self.toggleMonitoring)
        self.monitoring_button.setEnabled(False)

        self.play_button = QPushButton("Play")
        self.play_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.play_button.released.connect(self.playAudio)

        self.audio_slider = QSlider()
        # self.audio_slider.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        self.audio_slider.setMinimum(0)
        self.audio_slider.setMaximum(10000)
        self.audio_slider.setValue(0)
        self.audio_slider.setSingleStep(1)
        self.audio_slider.setOrientation(Qt.Orientation.Horizontal)
        self.audio_slider.sliderPressed.connect(self.slider_pressed)
        self.audio_slider.sliderReleased.connect(self.slider_released)


        self.player_widget = QWidget()
        self.player_h_layout = QHBoxLayout()
        self.player_h_layout.setContentsMargins(0, 0, 0, 0)
        self.player_h_layout.addWidget(self.play_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.player_h_layout.addWidget(self.audio_slider)
        self.player_h_layout.setStretchFactor(self.audio_slider, 2)
        self.player_widget.setLayout(self.player_h_layout)


        self.monitoring_status = StatusIndicator("Status: ", shared.signals.monitoring_state)
        self.vad_status = StatusIndicator("Voice: ", audio.audio_signals.vad_state)
        self.screenshot_status = StatusIndicator("Screenshots: ", screenshot.signals.screenshot_state)


        self.monitoring_status_widgets = QWidget()
        # self.monitoring_status_widgets.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        self.monitoring_status_h_layout = QHBoxLayout()
        self.monitoring_status_h_layout.setContentsMargins(0, 0, 0, 0)
        self.monitoring_status_h_layout.setSpacing(10)
        # AlignRight since StatusIndicator inverts layout
        self.monitoring_status_h_layout.addWidget(self.monitoring_status, alignment=Qt.AlignmentFlag.AlignRight)
        self.monitoring_status_h_layout.addWidget(self.vad_status, alignment=Qt.AlignmentFlag.AlignRight)
        self.monitoring_status_h_layout.addWidget(self.screenshot_status, alignment=Qt.AlignmentFlag.AlignRight)
        self.monitoring_status_h_layout.setStretchFactor(self.screenshot_status, 1)
        self.monitoring_status_widgets.setLayout(self.monitoring_status_h_layout)


        self.monitoring_status_player_stacked = QStackedWidget()
        self.monitoring_status_player_stacked.setContentsMargins(0, 0, 0, 0)
        self.monitoring_status_player_stacked.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Maximum)
        self.monitoring_status_player_stacked.addWidget(self.player_widget)
        self.monitoring_status_player_stacked.addWidget(self.monitoring_status_widgets)
        self.monitoring_status_player_stacked.setCurrentWidget(self.player_widget)


        # ------------- Bottom Buttons ---------------------------------------------------------

        self.show_lines_label = ClickableLabel("∨ Hide Lines")  # noqa: RUF001
        self.show_lines_label.clicked.connect(self.toggle_lines)
        self.settings_button = QPushButton("Settings")
        self.settings_button.released.connect(self.open_config)

        # ------------- Lines List -------------------------------------------------------------

        self.listwidget = QListWidget()
        self.list_font = QFont()
        self.list_font.setPointSize(20)
        self.listwidget.setFont(self.list_font)
        self.listwidget.setSpacing(10)
        self.listwidget.setWordWrap(True)
        self.listwidget.setMinimumHeight(1)
        # self.listwidget.setAlternatingRowColors(True)
        # self.listwidget.addItems(["日本人が肉を日常食べるようになったのは明治以降である." for _ in range(20)])
        self.listwidget.addItems([line.text for line in util_sockets.text_stored])
        self.listwidget.setSelectionMode(QAbstractItemView.SelectionMode.MultiSelection)
        self.listwidget.itemSelectionChanged.connect(self.update_selected_lines)

        if not self.lines_shown:
            self.show_lines_label.setText("> Show Lines")
            self.listwidget.hide()

        # --------------------------------------------------------------------------------------
        # ------------- Building Layout --------------------------------------------------------
        # --------------------------------------------------------------------------------------

        self.session_box_layout = QVBoxLayout()
        self.session_box_layout.setSpacing(5)

        self.session_combo_layout = QHBoxLayout()
        self.session_combo_layout.addWidget(self.session_select)
        self.session_combo_layout.addWidget(self.del_session_button)
        self.session_combo_layout.addWidget(self.new_session_button)
        self.session_combo_layout.setStretch(0, 1)

        self.session_audio_input_layout = QHBoxLayout()
        self.session_audio_input_layout.addWidget(self.audio_input_select)
        self.session_audio_input_layout.addWidget(self.audio_input_refresh_button)
        self.session_audio_input_layout.setStretchFactor(self.audio_input_select, 1)

        self.screen_region_hbox = QHBoxLayout()
        self.screen_region_hbox.setContentsMargins(0, 10, 0, 5)
        self.screen_region_hbox.addWidget(self.screen_region_check)
        self.screen_region_hbox.addWidget(self.screen_region_button)

        self.session_box_layout.addLayout(self.session_combo_layout)

        if is_wayland:
            self.session_box_layout.addWidget(self.select_source_button)
        else:
            self.session_box_layout.addWidget(self.app_sel_label)
            self.session_box_layout.addWidget(self.app_select)
            self.session_box_layout.addWidget(self.win_sel_label)
            self.session_box_layout.addWidget(self.window_select)

        self.session_box_layout.addWidget(self.audio_input_sel_label)
        self.session_box_layout.addLayout(self.session_audio_input_layout)
        self.session_box_layout.addLayout(self.screen_region_hbox)
        self.session_box_layout.addWidget(self.continuous_recording)
        self.session_box.setLayout(self.session_box_layout)

        self.session_out_layout = QVBoxLayout()
        # self.session_out_layout.setContentsMargins(0, 0, 10, 0)
        self.session_out_layout.addWidget(self.session_box)

        self.button_layout = QVBoxLayout()
        self.button_layout.setContentsMargins(0, 20, 10, 0)
        self.button_layout.addWidget(self.rec_screen_button)
        self.button_layout.addWidget(self.rec_audio_button)
        self.button_layout.addWidget(self.rec_both_button)

        self.anki_info_grid = QGridLayout()
        self.anki_info_grid.setColumnStretch(1, 1)
        self.anki_info_grid.setRowStretch(1, 1)

        self.anki_info_grid.addWidget(QLabel("Expression:"), 0, 0, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.anki_info_grid.addWidget(QLabel("Sentence:"), 1, 0, alignment=Qt.AlignmentFlag.AlignTop)
        self.anki_info_grid.addWidget(self.anki_last_card, 0, 1)
        self.anki_info_grid.addWidget(self.anki_sentence, 1, 1, 2, 1)
        self.anki_info_grid.addWidget(self.anki_note_refresh_button, 2, 0, alignment=Qt.AlignmentFlag.AlignLeft)

        self.anki_checks_layout = QHBoxLayout()
        self.anki_checks_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.anki_checks_layout.addWidget(self.auto_update_check)
        self.anki_checks_layout.addWidget(self.open_in_browser_check)
        self.anki_checks_layout.addWidget(self.preview_note_check)

        self.anki_monitoring_type_layout = QHBoxLayout()
        self.anki_monitoring_type_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.anki_monitoring_type_layout.addWidget(self.anki_monitoring_type_label)
        self.anki_monitoring_type_layout.addWidget(self.last_note_radio)
        self.anki_monitoring_type_layout.addWidget(self.selected_note_radio)

        self.anki_box_layout = QVBoxLayout()
        self.anki_box_layout.addLayout(self.anki_info_grid)
        self.anki_box_layout.addLayout(self.anki_checks_layout)
        self.anki_box_layout.addLayout(self.anki_monitoring_type_layout)
        self.anki_box.setLayout(self.anki_box_layout)

        self.top_right_vbox = QHBoxLayout()
        # self.top_right_vbox.setContentsMargins(0, 0, 0, 10)
        self.top_right_vbox.addLayout(self.button_layout)
        self.top_right_vbox.addWidget(self.anki_box)

        self.monitoring_bar_h_layout = QHBoxLayout()
        self.monitoring_bar_h_layout.setSpacing(5)
        self.monitoring_bar_h_layout.setContentsMargins(0, 0, 0, 0)
        self.monitoring_bar_h_layout.addWidget(self.monitoring_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.monitoring_bar_h_layout.addWidget(self.monitoring_status_player_stacked)
        self.monitoring_bar_h_layout.setStretchFactor(self.monitoring_status_player_stacked, 1)


        self.right_vbox = QVBoxLayout()
        self.right_vbox.setContentsMargins(10, 0, 0, 0)
        self.right_vbox.addLayout(self.top_right_vbox)
        self.right_vbox.addLayout(self.monitoring_bar_h_layout)

        self.top_row = QHBoxLayout()
        self.top_row.setContentsMargins(20, 0, 20, 0)
        self.top_row.setSpacing(5)
        self.top_row.addLayout(self.session_out_layout)
        self.top_row.addLayout(self.right_vbox)

        self.middle_row = QHBoxLayout()
        self.middle_row.setContentsMargins(10, 0, 10, 0)
        self.middle_row.addWidget(self.show_lines_label, alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom)
        self.middle_row.addWidget(self.settings_button, alignment=Qt.AlignmentFlag.AlignRight)

        self.main_layout = QVBoxLayout()
        self.main_layout.setContentsMargins(0, 10, 0, 0)
        self.main_layout.setSpacing(0)
        self.main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.main_layout.addLayout(self.top_row)
        # self.main_layout.addLayout(self.bottom_half)
        self.main_layout.addLayout(self.middle_row)
        self.main_layout.addWidget(self.listwidget)


        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        self.anki_status = StatusIndicator("Anki: ", anki.anki_signals.anki_status)
        self.ws_status = StatusIndicator("WS: ", util_sockets.socket_signals.ws_state)

        self.listeners_status = {}

        # self.status_bar.addPermanentWidget(self.vad_status)
        self.status_bar.addPermanentWidget(self.anki_status)
        self.status_bar.addPermanentWidget(self.ws_status)

        self.add_listeners_status()

        widget = QWidget()
        widget.setLayout(self.main_layout)
        self.setCentralWidget(widget)

        # --------------------------------------------------------------------------------------
        # ------------- Extra setup ------------------------------------------------------------
        # --------------------------------------------------------------------------------------

        # Set session after creating othr widgets since they are
        # used in set_session
        if settings.general.last_session in sessionsdb.sessions_dict:
            tmp_idx = list(sessionsdb.sessions_dict.keys()).index(settings.general.last_session)
            self.session_select.setCurrentIndex(tmp_idx)
        else:
            tmp_idx = list(sessionsdb.sessions_dict.keys()).index("Manual")
            self.session_select.setCurrentIndex(tmp_idx)
        self.set_session(tmp_idx)

        # set audio_input after creating monitoring button
        if preferred_idx is not None:
            self.audio_input_select.setCurrentIndex(preferred_idx)
            self.set_audio_input(preferred_idx)
        else:
            self.audio_input_select.setCurrentText("**No Input Selected**")

        util_sockets.socket_signals.listener_state.connect(self.update_listener_status)
        util_sockets.socket_signals.line_received.connect(self.add_line_listwidget)
        util_sockets.socket_signals.line_deleted.connect(self.remove_line_listwidget)

        anki.anki_signals.curr_note_changed.connect(self.update_anki_note_info)
        anki.anki_signals.note_update_info.connect(self.openAlertDialog)
        anki.anki_signals.note_update_select_line.connect(self.openLineSelectionDialog)
        anki.anki_signals.note_update_confirm.connect(self.openConfirmDialog)

        self.player = None
        self.player_state.signals.cursor_update.connect(self.updateSlider)
        self.player_state.signals.playing_state_changed.connect(
            self.update_play_button
        )

        if platform == "darwin" and not check_and_ask_recording_permission():
            self.openAlertDialog(
                "Screen & System Audio Recording Permission is needed for the screenshot functionality.\n\n"
                "Grant it from System Settings Privacy & Secutity tab.\n\nIf permissions were previously granted and this "
                "message persists after reopening the app, remove it from the permission list by pressing the - button and manually add it again."
            )

        if not is_wayland:
            # Start thread to monitor apps/windows
            self.threadpool = QThreadPool()
            self.update_worker = UpdateWorker(self)
            self.threadpool.start(self.update_worker)
            self.update_worker.signals.update_apps.connect(self.update_apps_combo)
            self.update_worker.signals.update_windows.connect(self.update_windows_combo)

        anki.start_monitoring_anki()

    def refresh_audio_inputs(self) -> None:
        with QSignalBlocker(self.audio_input_select) as blocker:
            curr_text = self.audio_input_select.currentText()
            self.audio_inputs, _ = audio.get_audio_inputs()
            self.audio_input_select.clear()
            self.audio_input_select.addItems([audio_input.name for audio_input in self.audio_inputs])
            self.audio_input_select.addItem("**No Input Selected**")
            self.audio_input_select.setCurrentText(curr_text)

    def refresh_anki_note(self) -> None:
        anki.AnkiContext.current_note = None

    def add_listeners_status(self):
        for url in settings.general.listen_urls:
            if url in self.listeners_status:
                continue

            if not self.listeners_status:
                tmp_status = StatusIndicator("Listening: ")
            else:
                tmp_status = StatusIndicator()

            tmp_status.setToolTip(url)

            self.listeners_status[url] = tmp_status
            self.status_bar.addPermanentWidget(tmp_status)

    @Slot()
    def update_listeners(self):
        # if util_sockets.ws_server is not None:
        #     util_sockets.ws_server.stop_server()
        #     util_sockets.ws_server.join()
        self.add_listeners_status()


    def open_config(self) -> None:
        if self.settings_window is not None:
            self.settings_window = None
        self.settings_window = SettingsWindow()
        self.settings_window.setting_alert.connect(self.openAlertDialog)
        self.settings_window.general_page.listeners_updated.connect(
            self.update_listeners
        )
        self.settings_window.show()

    def open_screen_region(self) -> None:

        @Slot()
        def handle_cancel():
            if sessionsdb.current_session["screen_region"] == (0, 0, 0, 0):
                self.screen_region_check.setChecked(False)

        @Slot()
        def handle_finish():
            self.screen_region_window = None

        if is_wayland and settings.image.pixel_ratio is None:
            #TODO: delete calibration window on finish
            self.calibration_window = CalibrationDialog()
            self.calibration_window.show()
        else:
            x1, y1, x2, y2 = sessionsdb.current_session["screen_region"]
            self.screen_region_window = RegionSelect(x1, y1, x2-x1, y2-y1)
            self.screen_region_window.cancelled.connect(handle_cancel)
            self.screen_region_window.finished.connect(handle_finish)
            self.screen_region_window.show()

    @Slot(str, int)
    def update_listener_status(self, url: str, state: int) -> None:
        if url == "all":
            for listener in self.listeners_status.values():
                listener.setCheckState(Qt.CheckState(state))
            return
        self.listeners_status[url].setCheckState(Qt.CheckState(state))

    def update_status_slot_gen(self, status_widget: QCheckBox):
        @Slot(int)
        def update_status(state: int) -> None:
            status_widget.setCheckState(Qt.CheckState(state))
        return update_status

    @Slot(object)
    def add_line_listwidget(self, line) -> None:
        self.listwidget.addItem(line.text)

    @Slot(int)
    def remove_line_listwidget(self, line_idx) -> None:
        item = self.listwidget.takeItem(line_idx)
        if item:
            del item

    @Slot(str, str)
    def update_anki_note_info(self, expression: str, sentence: str) -> None:
        # self.last_note_info.setText(info)
        self.anki_last_card.setText(expression)
        self.anki_sentence.setText(sentence)

    @Slot(bool)
    def update_play_button(self, state) -> None:
        text = "Pause" if state else "Play"
        self.play_button.setText(text)

    def update_note_button_slot_gen(self, *, update_img: bool, update_audio: bool):
        @Slot()
        def update_note_button() -> None:
            if settings.general.last_session == "Manual":
                screen_region=sessionsdb.current_session["screen_region"] if sessionsdb.current_session["use_screen_region"] else None
                anki.start_manual_note_update(self.curr_win, screen_region, update_img=update_img, update_audio=update_audio)
                return
            anki.start_auto_note_update(update_img=update_img, update_audio=update_audio, confirmation=sessionsdb.current_session["preview_note"])
        return update_note_button

    def update_selected_lines(self):
        tmp_idx = sorted([a.row() for a in self.listwidget.selectedIndexes()])
        tmp_idx = tuple(tmp_idx)
        util_sockets.selected_idxs = tmp_idx

    @Slot(list, int)
    def update_apps_combo(self, app_names, app_idx):
        """Update app selection QComboBox."""
        self.app_select.clear()
        self.app_select.addItems(app_names)
        self.app_select.addItem("**No App Selected**")
        if app_idx > -1:
            self.app_select.setCurrentIndex(app_idx)
        else:
            self.app_select.setCurrentText("**No App Selected**")
            if self.curr_app is None:
                return
            self.set_app(None)


    @Slot(list, int)
    def update_windows_combo(self, win_titles, win_idx):
        """Update window selection QComboBox."""
        self.window_select.clear()
        self.window_select.addItems(win_titles)
        self.window_select.addItem("**No Window Selected**")
        if win_idx > -1:
            self.window_select.setCurrentIndex(win_idx)
        else:
            self.window_select.setCurrentText("**No Window Selected**")
            if self.curr_win is None:
                return
            self.set_window(None)

    def add_session(self) -> None:
        new_session_name = str(datetime.now())
        new_session: Session = {
            "AppName": "",
            "WindowTitle": "",
            "continuous_recording": settings.audio.continuous_recording,
            "auto_update": settings.anki.auto_update_last_note,
            "open_in_browser": settings.anki.open_note_in_gui,
            "preview_note": True,
            "monitor_last_note": True,
            "use_screen_region": False,
            "screen_region": (0, 0, 0, 0),
        }
        sessionsdb.new_session(new_session_name, new_session)
        self.session_select.clear()
        self.session_select.addItems(list(sessionsdb.sessions_dict.keys()))
        self.session_select.setCurrentIndex(list(sessionsdb.sessions_dict.keys()).index(new_session_name))

    def del_session(self) -> None:
        curr_session = self.session_select.currentText()

        alert = AlertDialog(f"Delete session '{curr_session}'?", cancel=True)
        if not alert.exec():
            return

        sessionsdb.delete_session(curr_session)
        self.session_select.clear()
        self.session_select.addItems(list(sessionsdb.sessions_dict.keys()))

    def updateSlider(self) -> None:
        value = 0
        if self.player_state.total_intervals > 0:
            value = int(self.player_state.cursor/self.player_state.total_intervals*10000)
        self.audio_slider.setValue(value)

    def set_session(self, idx) -> None:
        if self.av_monitoring:
            logger.info("Session change detected, pausing monitoring")
            self.toggleMonitoring()

        # settings.general.last_session = list(sessionsdb.sessions_dict.keys())[idx]
        settings.update_option(
            "general",
            "last_session",
            list(sessionsdb.sessions_dict.keys())[idx]
        )
        sessionsdb.current_session = sessionsdb.sessions_dict[settings.general.last_session]
        self.curr_app = None
        self.curr_win = None

        self.continuous_recording.setChecked(sessionsdb.current_session["continuous_recording"])
        self.auto_update_check.setChecked(sessionsdb.current_session["auto_update"])
        self.open_in_browser_check.setChecked(sessionsdb.current_session["open_in_browser"])
        self.preview_note_check.setChecked(sessionsdb.current_session["preview_note"])

        if sessionsdb.current_session["monitor_last_note"]:
            self.last_note_radio.setChecked(True)
        else:
            self.selected_note_radio.setChecked(True)

        if settings.general.last_session == "Manual":
            self.auto_update_check.setEnabled(False)
            self.preview_note_check.setEnabled(False)
            self.session_select.setEditable(False)
        else:
            self.auto_update_check.setEnabled(True)
            self.preview_note_check.setEnabled(True)
            self.session_select.setEditable(True)

        try:
            self.apps = getAllApps()
            self.app_select.clear()
            self.app_select.addItems([a.localizedName() for a in self.apps])
            self.app_select.addItem("**No App Selected**")
            self.app_select.setCurrentText("**No App Selected**")

            for i in range(len(self.apps)):
                if self.apps[i].localizedName() == sessionsdb.current_session["AppName"]:
                    self.app_select.setCurrentIndex(i)
                    break

            if self.app_select.currentText() == "**No App Selected**":
                if sessionsdb.current_session["AppName"]:
                    msg = f"'{sessionsdb.current_session["AppName"]}' not running"
                    self.status_bar.showMessage(msg, 5000)
                    logger.info(msg)
                return

            self.set_app(self.app_select.currentIndex())
            self.window_select.setCurrentText("**No Window Selected**")

            for i in range(len(self.windows)):
                if self.windows[i].title == sessionsdb.current_session["WindowTitle"]:
                    self.window_select.setCurrentIndex(i)
                    break

            if self.window_select.currentText() == "**No Window Selected**":
                msg = f"'{sessionsdb.current_session["WindowTitle"]}' window not found"
                self.status_bar.showMessage(msg, 5000)
                # self.window_select.setCurrentText("**No Window Selected**")
                # self.set_window(None)
                logger.info(msg)
                return

            self.set_window(self.window_select.currentIndex())
        finally:
            self.screen_region_check.setChecked(sessionsdb.current_session["use_screen_region"])

    def set_app(self, index: int | None) -> None:
        if index is None or index < 0 or index > len(self.apps)-1:
            self.curr_app = None
            logger.info("No App Selected")
            return

        # sessionsdb.current_session["AppName"] = self.apps[index].localizedName()
        sessionsdb.update_session(
            settings.general.last_session,
            "AppName",
            self.apps[index].localizedName()
        )
        self.curr_app = self.apps[index]

        self.windows = getAppWindows(self.apps[index])
        self.window_select.clear()
        self.window_select.addItems([w.title for w in self.windows])
        self.window_select.addItem("**No Window Selected**")
        self.window_select.setCurrentText("**No Window Selected**")
        self.set_window(None)


    def set_window(self, index: int | None) -> None:
        if index is None or index < 0 or index > len(self.windows)-1:
            # screenshot.win = None
            self.curr_win = None
            logger.info("No Window Selected")
            return

        # screenshot.win = self.windows[index]
        # sessionsdb.current_session["WindowTitle"] = self.windows[index].title
        sessionsdb.update_session(
            settings.general.last_session,
            "WindowTitle",
            self.windows[index].title
        )
        self.curr_win = self.windows[index]


    def set_audio_input(self, index: int) -> None:
        if index < 0:
            return

        if self.audio_input_select.currentText() == "**No Input Selected**":
            self.monitoring_button.setEnabled(False)
            self.audio_input = None
            return

        prev_channels = audio.buffers["primary"].channels if "primary" in audio.buffers else audio.AudioBuffer.get_db_channels()

        if prev_channels and self.audio_inputs[index].channels != prev_channels:
            alert = AlertDialog(
                f"Current AudioBuffer using {prev_channels} channels while "
                f"selected input uses {self.audio_inputs[index].channels}.\n\n"
                "If you procede, the current buffer will be emptied.\n",
                cancel=True,
            )
            if not alert.exec():
                if self.audio_input is None or self.audio_input.name not in (a.name for a in self.audio_inputs):
                    self.audio_input_select.setCurrentText("**No Input Selected**")
                else:
                    self.audio_input_select.setCurrentText(self.audio_input.name)
                return
            audiodb.clear()
            if "primary" in audio.buffers:
                audio.buffers["primary"].deque.clear()

        self.audio_input = self.audio_inputs[index]
        settings.update_option("audio", "audio_input", self.audio_inputs[index].name)
        if "primary" not in audio.buffers:
            audio.buffers["primary"] = audio.AudioBuffer(channels=self.audio_input.channels, is_primary=True)
            audio.buffers["secondary"] = audio.AudioBuffer(channels=self.audio_input.channels, max_time=0.5)
            self.player_state.total_intervals = len(audio.buffers["primary"])

        self.monitoring_button.setEnabled(True)

    def set_check_setting_slot_gen(self, setting: "SessionKeysBool"):
        @Slot(Qt.CheckState)
        def set_check_setting(state: Qt.CheckState) -> None:
            sessionsdb.update_session(
            settings.general.last_session,
            setting,
            state == Qt.CheckState.Checked
            )
        return set_check_setting

    @Slot(bool)
    def set_anki_monitoring_last_note(self, state: bool) -> None:  # noqa: FBT001
        sessionsdb.update_session(
            settings.general.last_session,
            "monitor_last_note",
            state
        )
        # anki.AnkiContext.current_note = None

    def toggle_screen_region(self, state: Qt.CheckState) -> None:
        sessionsdb.update_session(
        settings.general.last_session,
        "use_screen_region",
        state == Qt.CheckState.Checked
        )
        if state == Qt.CheckState.Checked:
            # sessionsdb.current_session["use_screen_region"] = True
            self.app_select.setEnabled(False)
            self.window_select.setEnabled(False)
            self.set_window(None)
            if sessionsdb.current_session["screen_region"] == (0, 0, 0, 0):
                self.open_screen_region()
        else:
            # sessionsdb.current_session["use_screen_region"] = False
            self.app_select.setEnabled(True)
            self.window_select.setEnabled(True)
            self.set_window(self.window_select.currentIndex())

    def toggleMonitoring(self) -> None:
        if not self.av_monitoring and self.audio_input:
            self.monitoring_button.setText("Stop Monitoring")
            self.av_monitoring = True

            if self.player_state.playing and self.player:
                self.player.stop()

            self.play_button.setDisabled(True)
            self.audio_input_select.setDisabled(True)
            self.screen_region_check.setDisabled(True)
            self.screen_region_button.setDisabled(True)
            self.continuous_recording.setDisabled(True)
            self.app_select.setDisabled(True)
            self.window_select.setDisabled(True)
            self.monitoring_status_player_stacked.setCurrentWidget(self.monitoring_status_widgets)
            startMonitoring(audio_input=self.audio_input, window=self.curr_win)
        else:
            stopMonitoring()
            self.monitoring_button.setText("Start Monitoring")
            self.av_monitoring = False
            self.play_button.setDisabled(False)
            self.audio_input_select.setDisabled(False)
            self.screen_region_check.setDisabled(False)
            self.screen_region_button.setDisabled(False)
            self.continuous_recording.setDisabled(False)
            self.app_select.setDisabled(False)
            self.window_select.setDisabled(False)
            self.monitoring_status_player_stacked.setCurrentWidget(self.player_widget)

    @Slot(str)
    def openAlertDialog(self, txt: str) -> None:
        alert = AlertDialog(txt)
        alert.exec()

    @Slot(list)
    def openLineSelectionDialog(self, lines: list) -> None:
        select_dialog = SelectLineDialog(lines)
        res = select_dialog.exec()
        if res == QDialog.DialogCode.Accepted:
            anki.anki_signals.returned_value = select_dialog.selected_line()
        else:
            anki.anki_signals.returned_value = None
        anki.anki_signals.wait_event.set()

    @Slot(list, object, tuple, str)
    def openConfirmDialog(self, imgs: list, audio_data, audio_interval: tuple, sentence: str) -> None:
        self.confirm_dialog = NotePreviewDialog(imgs, audio_data, audio_interval, sentence)
        res = self.confirm_dialog.exec()
        if res == QDialog.DialogCode.Accepted:
            anki.anki_signals.returned_value = self.confirm_dialog.getValues()
        else:
            anki.anki_signals.returned_value = None
        anki.anki_signals.wait_event.set()
        self.confirm_dialog = None

    def playAudio(self) -> None:
        if "primary" not in audio.buffers:
            return
        if self.player_state.playing and self.player:
            self.player.stop()
        else:
            self.player_state.total_intervals = len(audio.buffers["primary"])
            self.player = PlayerWorker(self.player_state)
            self.player.start()

    def slider_pressed(self) -> None:
        self.player_state.signals.cursor_update.disconnect(self.updateSlider)

    def slider_released(self) -> None:
        if not self.player_state.playing:
            self.player_state.cursor = int((self.audio_slider.value()/10000)*self.player_state.total_intervals)
        elif self.player:
            self.player.stop()
            self.player.join()
            self.player_state.cursor = int((self.audio_slider.value()/10000)*self.player_state.total_intervals)
            self.player = PlayerWorker(self.player_state)
            self.player.start()
        self.player_state.signals.cursor_update.connect(self.updateSlider)

    @Slot()
    def toggle_lines(self) -> None:
        if not self.lines_shown:
            self.lines_shown = True
            self.listwidget.show()
            self.show_lines_label.setText("∨ Hide Lines")  # noqa: RUF001
            height = self.with_lines_height or self.minimumSizeHint().height() + 200
            self.resize(self.width(), height)
        else:
            self.listwidget.setCurrentRow(-1)
            for row in (a.row() for a in self.listwidget.selectedIndexes()):
                self.listwidget.setCurrentRow(row, QItemSelectionModel.SelectionFlag.Deselect)
            self.lines_shown = False
            self.with_lines_height = self.height()
            self.listwidget.hide()
            self.show_lines_label.setText("> Show Lines")
            self.resize(self.width(), self.minimumSizeHint().height())


def update_all_dbs() -> None:
    # TODO: Consider deleting
    logger.info("Updating database...")
    logger.info("Saving settings...")
    settings.store_settings()
    logger.info("Saving images...")
    imagedb.store_imgs(screenshot.images_tmp)
    logger.info("Saving audio...")
    if "primary" in audio.buffers:
        audiodb.store_buffer_intervals(audio.buffers["primary"])
        audiodb.store_inactive_intervals(audio.buffers["primary"])
    logger.info("Saving lines")
    linedb.store_lines(util_sockets.text_stored)
    logger.info("Saving sessions")
    sessionsdb.store_sessions()


def main() -> None:
    aggr_id, tap_id = None, None

    if platform == "darwin":
        aggr_id, tap_id = createAggregateDevice(private=True)
        app_icon_path = str(main_path / "assets/pyside_app_icon_512_mac.png")
    else:
        app_icon_path = str(main_path / "assets/pyside_app_icon_512.png")

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(app_icon_path))
    window = MainWindow()
    window.show()

    if sys.platform == "darwin":
        window.raise_()

    app.exec()
    if not is_wayland:
        window.update_worker.stop()

    if aggr_id is not None:
        destroyAggregateDevice(aggr_id, tap_id)

    stopMonitoring()

    if window.player_state.playing and window.player:
        window.player.stop()


    # update_all_dbs()


if __name__ == "__main__":
    main()
