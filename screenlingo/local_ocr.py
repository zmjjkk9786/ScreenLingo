from __future__ import annotations

import time
from dataclasses import dataclass


@dataclass(frozen=True)
class OCRLine:
    text: str
    x: int
    y: int
    width: int
    height: int
    confidence: float = 1.0
    visual_score: float = 1.0


def select_active_lines(lines: tuple[OCRLine, ...], limit: int = 8) -> tuple[OCRLine, ...]:
    """Keep similarly prominent lines; faded visual-novel history drops out."""
    usable = tuple(line for line in lines if line.text.strip() and line.confidence >= 0.55)
    if not usable:
        return ()
    best = max(line.visual_score for line in usable)
    threshold = max(6.0, best * 0.72)
    active = tuple(line for line in usable if line.visual_score >= threshold)
    if not active:
        active = (max(usable, key=lambda line: line.visual_score),)
    return tuple(sorted(active, key=lambda line: (line.y, line.x))[-limit:])


def _ocr_entries(raw_result, backend: str):
    """Normalize RapidOCR 3 objects and legacy `(items, timing)` tuples."""
    if backend == "rapidocr-3":
        boxes = getattr(raw_result, "boxes", None)
        texts = getattr(raw_result, "txts", None)
        scores = getattr(raw_result, "scores", None)
        if boxes is None or texts is None or scores is None:
            return ()
        return tuple(zip(boxes, texts, scores))
    legacy_result, _timing = raw_result
    return tuple(legacy_result or ())


class LocalOCREngine:
    """Lazy RapidOCR wrapper so visual-only installs keep working."""

    def __init__(self):
        try:
            import cv2
            import numpy as np
        except ImportError as exc:
            raise RuntimeError(
                "本地 OCR 组件未安装：请运行 python -m pip install -r requirements.txt，"
                "或取消‘本地 OCR’"
            ) from exc
        self.cv2 = cv2
        self.np = np
        # RapidOCR defaults to `limit_type=min`, which enlarges a short subtitle
        # strip until its height reaches 736 px.  A 960 x 137 capture then becomes
        # several thousand pixels wide and takes seconds on CPU.  Bound the long
        # side instead and skip orientation classification: games render upright
        # text, so this keeps the same recognition result at a fraction of the cost.
        try:
            from rapidocr import RapidOCR

            self.engine = RapidOCR(params={
                "Global.use_cls": False,
                "Global.log_level": "warning",
                "Det.limit_type": "max",
                "Det.limit_side_len": 960,
            })
            self.backend = "rapidocr-3"
        except ImportError:
            try:
                # Keep existing 0.8.x environments usable during migration.
                from rapidocr_onnxruntime import RapidOCR

                self.engine = RapidOCR(
                    det_limit_type="max",
                    det_limit_side_len=960,
                    use_cls=False,
                )
                self.backend = "rapidocr-legacy"
            except ImportError as exc:
                raise RuntimeError(
                    "本地 OCR 组件未安装：请运行 python -m pip install -r requirements.txt，"
                    "或取消‘本地 OCR’"
                ) from exc

    def warm_up(self) -> None:
        """Run detector and recognizer once so the first F9 is not an ONNX cold start."""
        image = self.np.full((137, 960, 3), 64, dtype=self.np.uint8)
        self.cv2.putText(
            image,
            "ScreenLingo warmup",
            (24, 86),
            self.cv2.FONT_HERSHEY_SIMPLEX,
            1.15,
            (245, 245, 245),
            2,
            self.cv2.LINE_AA,
        )
        ok, encoded = self.cv2.imencode(".png", image)
        if ok:
            self.recognize(encoded.tobytes(), limit=1)

    def recognize(self, png: bytes, limit: int = 8) -> tuple[tuple[OCRLine, ...], int]:
        started = time.perf_counter()
        array = self.np.frombuffer(png, dtype=self.np.uint8)
        image = self.cv2.imdecode(array, self.cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError("本地 OCR 无法解码截图")
        raw_result = self.engine(image, use_cls=False)
        result = _ocr_entries(raw_result, self.backend)
        image_height, image_width = image.shape[:2]
        lines: list[OCRLine] = []
        for item in result or ():
            try:
                box, text, confidence = item
                xs = [float(point[0]) for point in box]
                ys = [float(point[1]) for point in box]
                left, top = max(0, int(min(xs))), max(0, int(min(ys)))
                right = min(image_width, max(left + 1, int(max(xs)) + 1))
                bottom = min(image_height, max(top + 1, int(max(ys)) + 1))
                crop = image[top:bottom, left:right]
                if not crop.size:
                    continue
                gray = self.cv2.cvtColor(crop, self.cv2.COLOR_BGR2GRAY)
                hsv = self.cv2.cvtColor(crop, self.cv2.COLOR_BGR2HSV)
                contrast = float(gray.std())
                saturation = hsv[:, :, 1].astype(self.np.float32)
                # VN history often keeps a colored outline but dims the glyph fill.
                # Reward bright, low-saturation foreground pixels instead of raw
                # saturation, otherwise a long faded history line can outrank the
                # current white dialogue.
                whiteness = gray.astype(self.np.float32) - saturation * 0.35
                bright_foreground = float(self.np.percentile(whiteness, 95))
                visual_score = bright_foreground + contrast * 0.25
                lines.append(OCRLine(
                    str(text).strip(), left, top, right - left, bottom - top,
                    float(confidence), visual_score,
                ))
            except (IndexError, TypeError, ValueError):
                continue
        selected = select_active_lines(tuple(lines), limit=limit)
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return selected, elapsed_ms
