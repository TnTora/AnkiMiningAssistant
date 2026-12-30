from PySide6.QtCore import Qt, SignalInstance, Slot
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QCheckBox, QSizePolicy


class StatusIndicator(QCheckBox):

    def __init__(self, text: str = "", update_signal: SignalInstance | None = None, margin_right: int = 0) -> None:
        super().__init__(text)
        self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        # self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setTristate(True)
        self.setEnabled(False)
        self.setCheckState(Qt.CheckState.Unchecked)

        margin_offset = 10 if "mac" in QApplication.style().name() else 0

        self.setStyleSheet(f"""
            QCheckBox::indicator:!enabled{{
                background-color: #e50000;
                border: 1px solid #e50000;
                border-radius: 5px;
                width: 9px;
                height: 9px;
                margin-right:{margin_right+margin_offset}px;
            }}
            QCheckBox::indicator:checked:!enabled{{
                background-color: #27b700;
                border: 1px solid #27b700;
            }}
            QCheckBox::indicator:indeterminate:!enabled{{
                background-color: #e28204;
                border: 1px solid #e28204;
            }}
            QCheckBox:!enabled{{
                color: {self.palette().color(QPalette.ColorRole.Text).name()};
            }}
        """)

        if update_signal is not None:
            update_signal.connect(self.update_status)

    @Slot(int)
    def update_status(self, state: int) -> None:
            self.setCheckState(Qt.CheckState(state))
