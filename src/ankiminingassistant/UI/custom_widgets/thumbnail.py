from PIL import Image
from PIL.ImageQt import ImageQt
from PySide6.QtCore import QRunnable, Qt, QThreadPool, Signal, SignalInstance, Slot
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QLabel,
    QSizePolicy,
)


class ImageLoader(QRunnable):

    def __init__(self, signal: SignalInstance, img_src, w: int) -> None:
        super().__init__()
        self.signal = signal
        self.img_src = img_src
        self.img_width = w

    def run(self):
        with Image.open(self.img_src) as img:
            qimg = ImageQt(img)
            # img_pixmap = QPixmap.fromImage(qimg).scaledToWidth(self.img_width, mode=Qt.TransformationMode.SmoothTransformation)
            img_pixmap = QPixmap.fromImage(qimg).scaledToHeight(int(self.img_width*9/16), mode=Qt.TransformationMode.SmoothTransformation)
            self.signal.emit(img_pixmap)

class Thumbnail(QLabel):

    clicked = Signal(int)
    img_loaded = Signal(QPixmap)

    def __init__(self, img_src, w: int, index: int | None = None, *, selectable: bool = False, threadpool: QThreadPool | None = None):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(w)
        self.setMinimumHeight(int(w*9/16))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_src = img_src
        self.img_pixmap = None
        self.selectable = selectable
        self.selected = False
        self.hover = False
        self.img_width = w
        self.index = index
        # self.threadpool = threadpool
        if threadpool is None:
            self.setImage(img_src, w)
        else:
            self.img_loaded.connect(self.setPixmap)
            img_loader = ImageLoader(signal=self.img_loaded, img_src=img_src, w=w)
            threadpool.start(img_loader)
        if selectable and self.index is None:
            raise ValueError("missing or invalid index")

    def setImage(self, img_src, w: int | None = None):
        # if self.img_pixmap is not None and self.img_src == img_src:
        #     return

        self.img_src = img_src

        if w is not None:
            self.img_width = w

        with Image.open(img_src) as img:
            qimg = ImageQt(img)
            # self.img_pixmap = QPixmap.fromImage(qimg).scaledToWidth(self.img_width, mode=Qt.TransformationMode.SmoothTransformation)
            self.img_pixmap = QPixmap.fromImage(qimg).scaledToHeight(int(self.img_width*9/16), mode=Qt.TransformationMode.SmoothTransformation)

        self.setPixmap(self.img_pixmap)

    def setSelected(self, selected):
        self.selected = selected
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self.selectable:
            self.clicked.emit(self.index)

    def enterEvent(self, event):
        # self.setCursor(Qt.PointingHandCursor)
        if self.selectable:
            self.hover = True
            self.update()

    def leaveEvent(self, event):
        # self.setCursor(Qt.ArrowCursor)
        if self.selectable:
            self.hover = False
            self.update()

    def paintEvent(self, arg__1):
        super().paintEvent(arg__1)
        if not self.selectable or not self.isEnabled():
            return
        if not self.hover and not self.selected:
            return
        painter = QPainter(self)
        pen = QPen()
        pen.setColor(QColor(86, 86, 86, 180))
        painter.setPen(pen)
        brush = QBrush()
        brush.setColor(QColor(22, 22, 22, 180))
        brush.setStyle(Qt.BrushStyle.SolidPattern)
        painter.setBrush(brush)

        painter.drawRect(0, 0, self.size().width(), self.size().height())
        painter.end()
