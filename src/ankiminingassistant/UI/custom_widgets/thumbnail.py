from typing import TYPE_CHECKING

from PIL import Image
from PIL.ImageQt import ImageQt
from PySide6.QtCore import QRunnable, Qt, QThreadPool, Signal, SignalInstance, Slot
from PySide6.QtGui import QBrush, QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from util.screenshot import ImageStored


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


class ThumbnailSelector(QWidget):

    def __init__(self, images: "Sequence[ImageStored]", parent = None):

        super().__init__(parent)
        self.images = images
        self.img_loader_threadpool = QThreadPool()
        self.selected_img_idx = 0

        self.curr_img = Thumbnail(self.images[0].img_bytesIO, 400)

        self.thumbnails = []

        for i, img in enumerate(self.images):
            tmp_thumb = Thumbnail(img.img_bytesIO, w=100, index=i, selectable=True, threadpool=self.img_loader_threadpool)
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
        self.thumbs_layout.setContentsMargins(0, 0, 0, 0)
        self.thumbs_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        self.thumbs_layout.addWidget(self.curr_img)
        self.thumbs_layout.addWidget(self.scroll_thumbs)

        self.setLayout(self.thumbs_layout)

    @Slot(int)
    def select_img(self, i: int) -> None:
        self.thumbnails[self.selected_img_idx].setSelected(False)
        self.selected_img_idx = i
        self.thumbnails[self.selected_img_idx].setSelected(True)
        self.curr_img.setImage(self.images[i].img_bytesIO)

    def get_selected_img_idx(self) -> int:
        return self.selected_img_idx
