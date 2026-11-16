"""Read text from an uploaded image with RapidOCR, locally. Images are never saved or sent anywhere."""
import base64
import binascii
import re
import threading

MAX_BYTES = 8 * 1024 * 1024
_engine = None
_lock = threading.Lock()


class OcrError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _get():
    # Loading the models takes a few seconds, so do it once, on first use
    global _engine
    if _engine is None:
        from rapidocr import RapidOCR
        _engine = RapidOCR()
    return _engine


def decode(data):
    """Image bytes from a data: URL or bare base64 string."""
    data = re.sub(r"^data:image/[\w.+-]+;base64,", "", (data or "").strip())
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise OcrError("bad_image", "That isn’t an image the tool can read.")
    if not raw:
        raise OcrError("bad_image", "The image is empty.")
    if len(raw) > MAX_BYTES:
        raise OcrError("too_big", "The image is over 8 MB. Crop it or save it smaller.")
    return raw


def read(raw):
    """Lines of text found in the image, top to bottom, each with RapidOCR's confidence (0-1)."""
    with _lock:  # one image at a time: the engine isn't safe to share across threads
        try:
            r = _get()(raw)
        except Exception:
            raise OcrError("bad_image", "That file couldn’t be opened as an image. Try a PNG or JPG.")
    lines = [{"text": t, "score": round(float(s), 3)} for t, s in zip(r.txts or (), r.scores or ())]
    return {"text": "\n".join(l["text"] for l in lines), "lines": lines, "ms": round(sum(r.elapse_list or [r.elapse or 0]) * 1000)}
