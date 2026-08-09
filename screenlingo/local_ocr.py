from __future__ import annotations

import os
import time
from dataclasses import dataclass


NORMALIZED_COORDINATE_MAX = 1000
FOCUS_LONG_SIDE = 560
FocusBox = tuple[int, int, int, int]


def recommended_ocr_threads(cpu_count: int | None = None) -> int:
    """Avoid ONNX Runtime oversubscription on interactive desktop workloads."""
    available = cpu_count if cpu_count is not None else os.cpu_count()
    if not isinstance(available, int) or available < 1:
        available = 1
    return min(4, available)


@dataclass(frozen=True)
class OCRLine:
    text: str
    x: int
    y: int
    width: int
    height: int
    confidence: float = 1.0
    visual_score: float = 1.0


def normalized_focus_box(
    lines: tuple[OCRLine, ...], image_width: int, image_height: int
) -> FocusBox | None:
    """Build a generous vertical text band from the latest OCR result.

    Visual novels usually keep successive dialogue in one vertical area.  We
    deliberately retain the full width: cropping only the quiet vertical space
    is already much faster, while a longer next line cannot escape sideways.
    """
    if not lines or image_width < 2 or image_height < 2:
        return None
    top = min(line.y for line in lines)
    bottom = max(line.y + line.height for line in lines)
    line_height = max(1, max(line.height for line in lines))
    band_top = max(0, top - max(24, line_height * 2))
    band_bottom = min(image_height, bottom + max(120, line_height * 5))
    if band_bottom - band_top < min(180, image_height):
        missing = min(180, image_height) - (band_bottom - band_top)
        band_top = max(0, band_top - missing // 2)
        band_bottom = min(image_height, band_bottom + missing - missing // 2)
        if band_bottom - band_top < min(180, image_height):
            band_top = max(0, band_bottom - min(180, image_height))
    return (
        0,
        round(band_top * NORMALIZED_COORDINATE_MAX / image_height),
        NORMALIZED_COORDINATE_MAX,
        round(band_bottom * NORMALIZED_COORDINATE_MAX / image_height),
    )


def pixel_focus_box(
    normalized: FocusBox | None, image_width: int, image_height: int
) -> FocusBox | None:
    """Scale a stored 0..1000 focus band to the current captured frame."""
    if normalized is None or image_width < 2 or image_height < 2:
        return None
    left, top, right, bottom = normalized
    left = max(0, min(image_width - 1, round(left * image_width / NORMALIZED_COORDINATE_MAX)))
    top = max(0, min(image_height - 1, round(top * image_height / NORMALIZED_COORDINATE_MAX)))
    right = max(left + 1, min(image_width, round(right * image_width / NORMALIZED_COORDINATE_MAX)))
    bottom = max(top + 1, min(image_height, round(bottom * image_height / NORMALIZED_COORDINATE_MAX)))
    return left, top, right, bottom


def _looks_like_edge_hud(
    line: OCRLine, image_width: int | None, image_height: int | None
) -> bool:
    """Identify short status labels in the extreme top-right game chrome.

    Visual novels commonly leave labels such as auto/skip speed visible while
    the dialogue itself changes or briefly disappears during a transition. If
    that label becomes the only OCR result, an adaptive crop can otherwise
    lock onto the HUD and stop seeing subsequent dialogue.
    """
    if not image_width or not image_height or image_width < 2 or image_height < 2:
        return False
    text = line.text.strip()
    return (
        0 < len(text) <= 48
        and line.y <= image_height * 0.18
        and line.x + line.width >= image_width * 0.78
        and line.x >= image_width * 0.55
        and line.width <= image_width * 0.42
        and line.height <= image_height * 0.14
    )


def select_active_lines(
    lines: tuple[OCRLine, ...],
    limit: int = 8,
    image_width: int | None = None,
    image_height: int | None = None,
) -> tuple[OCRLine, ...]:
    """Keep prominent dialogue while rejecting transient edge HUD labels."""
    usable = tuple(line for line in lines if line.text.strip() and line.confidence >= 0.55)
    if not usable:
        return ()
    content = tuple(
        line for line in usable
        if not _looks_like_edge_hud(line, image_width, image_height)
    )
    # A HUD-only transition frame is not dialogue. Returning no text makes a
    # focused pass retry the full frame and, crucially, preserves the previous
    # dialogue focus band instead of drifting permanently to the screen edge.
    if not content:
        return ()
    usable = content
    best = max(line.visual_score for line in usable)
    # Downscaling a focused band slightly softens both current and historical
    # glyphs. A 0.78 ratio still keeps equally bright wrapped lines, while a
    # dim previous VN line no longer rides just above the old 0.72 cutoff.
    threshold = max(6.0, best * 0.78)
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
                # RapidOCR's automatic setting uses every logical processor.
                # That is counterproductive for short, repeated game captures:
                # on the 20-thread release test machine, four workers cut the
                # same-frame median from 2.0-2.8 s to 0.37-0.57 s while also
                # leaving headroom for the game and translation request.
                "EngineConfig.onnxruntime.intra_op_num_threads": (
                    recommended_ocr_threads()
                ),
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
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
        # Warm the bound-window shape and adaptive path too. ONNX has a visible
        # first-run penalty when switching from a short manual region to a full
        # 720 x 405 client area, and another when moving to a cropped VN band.
        window_image = self.np.full((405, 720, 3), 64, dtype=self.np.uint8)
        self.cv2.putText(
            window_image,
            "That was ten years ago.",
            (36, 105),
            self.cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (245, 245, 245),
            2,
            self.cv2.LINE_AA,
        )
        ok, window_encoded = self.cv2.imencode(".png", window_image)
        if ok:
            self.recognize(window_encoded.tobytes(), limit=1)
            self.recognize(
                window_encoded.tobytes(), limit=1,
                focus_box=(0, 20, 720, 220),
            )

    def recognize(
        self, png: bytes, limit: int = 8, focus_box: FocusBox | None = None
    ) -> tuple[tuple[OCRLine, ...], int]:
        started = time.perf_counter()
        array = self.np.frombuffer(png, dtype=self.np.uint8)
        image = self.cv2.imdecode(array, self.cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError("本地 OCR 无法解码截图")
        full_height, full_width = image.shape[:2]
        offset_x = offset_y = 0
        if focus_box is not None:
            left, top, right, bottom = focus_box
            left = max(0, min(full_width - 1, int(left)))
            top = max(0, min(full_height - 1, int(top)))
            right = max(left + 1, min(full_width, int(right)))
            bottom = max(top + 1, min(full_height, int(bottom)))
            image = image[top:bottom, left:right]
            offset_x, offset_y = left, top
        coordinate_scale = 1.0
        if focus_box is not None and max(image.shape[:2]) > FOCUS_LONG_SIDE:
            coordinate_scale = FOCUS_LONG_SIDE / max(image.shape[:2])
            image = self.cv2.resize(
                image,
                (
                    max(2, round(image.shape[1] * coordinate_scale)),
                    max(2, round(image.shape[0] * coordinate_scale)),
                ),
                interpolation=self.cv2.INTER_AREA,
            )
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
                    str(text).strip(),
                    round(left / coordinate_scale) + offset_x,
                    round(top / coordinate_scale) + offset_y,
                    max(1, round((right - left) / coordinate_scale)),
                    max(1, round((bottom - top) / coordinate_scale)),
                    float(confidence), visual_score,
                ))
            except (IndexError, TypeError, ValueError):
                continue
        selected = select_active_lines(
            tuple(lines), limit=limit,
            image_width=full_width, image_height=full_height,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000)
        return selected, elapsed_ms
