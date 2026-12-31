"""
ui/notes_window.py — RichTextEdit, the note box of the file preview.
"""
import base64

from PySide6.QtWidgets import QTextEdit
from PySide6.QtCore import QMimeData, QBuffer
from PySide6.QtGui import QImage


class RichTextEdit(QTextEdit):
    """QTextEdit hỗ trợ paste ảnh từ clipboard dưới dạng base64 HTML."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptRichText(True)

    def insertFromMimeData(self, source: QMimeData):
        if source.hasImage():
            image: QImage = source.imageData()
            buf = QBuffer()
            buf.open(QBuffer.ReadWrite)
            image.save(buf, "PNG")
            b64 = base64.b64encode(buf.data()).decode()
            self.textCursor().insertHtml(f'<img src="data:image/png;base64,{b64}">')
        else:
            super().insertFromMimeData(source)
