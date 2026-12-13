"""Draw the configured Imou consent URL as a QR entirely in local memory."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter

from login_project import official_h5
from qrcodegen import DataTooLongError, QrCode


def qr_image(url: str, size: int = 300) -> QImage:
    """Return a centered QR with whole pixels per module and a white quiet zone."""
    if not isinstance(url, str) or not official_h5(url):
        raise ValueError("Usá la página de autorización HTTPS que te entregó Imou.")
    if not isinstance(size, int) or not 128 <= size <= 2048:
        raise ValueError("El tamaño del código QR no es válido.")
    if len(url) > 4096:
        raise ValueError("El enlace es demasiado largo para el QR. Abrilo en el navegador.")
    try:
        code = QrCode.encode_text(url, QrCode.Ecc.MEDIUM)
    except DataTooLongError:
        raise ValueError(
            "El enlace es demasiado largo para el QR. Abrilo en el navegador."
        ) from None
    width = code.get_size()
    pitch = size // (width + 8)  # Four blank modules on each side.
    if pitch < 2:
        raise ValueError("El enlace es demasiado largo para este QR. Abrilo en el navegador.")
    margin = (size - width * pitch) // 2
    image = QImage(size, size, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    try:
        for y in range(width):
            for x in range(width):
                if code.get_module(x, y):
                    painter.fillRect(
                        margin + x * pitch, margin + y * pitch, pitch, pitch, Qt.GlobalColor.black
                    )
    finally:
        painter.end()
    return image
