from __future__ import annotations

import argparse
import math
import statistics
import time
from pathlib import Path


DEFAULT_THREADS = (-1, 1, 2, 4, 6, 8)


def percentile(values: list[float], ratio: float) -> float:
    """Return a nearest-rank percentile without an optional dependency."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * ratio) - 1)
    return ordered[index]


def parse_threads(value: str) -> tuple[int, ...]:
    threads = tuple(int(item.strip()) for item in value.split(",") if item.strip())
    if not threads or any(item == 0 or item < -1 for item in threads):
        raise argparse.ArgumentTypeError(
            "threads must be comma-separated positive integers; use -1 for default"
        )
    return threads


def format_ms(value: float) -> str:
    return f"{value * 1000:8.1f}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark RapidOCR thread settings on a representative game frame."
    )
    parser.add_argument("image", type=Path, help="PNG/JPEG frame to benchmark")
    parser.add_argument("--runs", type=int, default=5, help="measured runs per setting")
    parser.add_argument("--warmups", type=int, default=1, help="warm-up runs per setting")
    parser.add_argument(
        "--threads",
        type=parse_threads,
        default=DEFAULT_THREADS,
        help="comma-separated intra-op thread counts; -1 keeps the library default",
    )
    parser.add_argument(
        "--arena",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="enable ONNX Runtime's CPU memory arena",
    )
    parser.add_argument(
        "--show-samples",
        action="store_true",
        help="print individual total/detection/recognition timings",
    )
    args = parser.parse_args()

    if args.runs < 1 or args.warmups < 0:
        parser.error("--runs must be positive and --warmups cannot be negative")
    if not args.image.is_file():
        parser.error(f"image does not exist: {args.image}")

    try:
        import cv2
        from rapidocr import RapidOCR
    except ImportError as exc:
        parser.error(f"benchmark dependencies are unavailable: {exc}")

    image = cv2.imread(str(args.image), cv2.IMREAD_COLOR)
    if image is None:
        parser.error(f"OpenCV could not decode: {args.image}")

    height, width = image.shape[:2]
    print(f"image={args.image} size={width}x{height} runs={args.runs} warmups={args.warmups}")
    print(f"cpu_mem_arena={args.arena}")
    print(
        "threads  init_ms  median_ms    p90_ms    max_ms  det_med  rec_med  lines  sample"
    )

    for threads in args.threads:
        params = {
            "Global.use_cls": False,
            "Global.log_level": "warning",
            "Det.limit_type": "max",
            "Det.limit_side_len": 960,
            "EngineConfig.onnxruntime.intra_op_num_threads": threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.enable_cpu_mem_arena": args.arena,
        }
        started = time.perf_counter()
        engine = RapidOCR(params=params)
        init_seconds = time.perf_counter() - started

        for _ in range(args.warmups):
            engine(image, use_cls=False)

        totals: list[float] = []
        detections: list[float] = []
        recognitions: list[float] = []
        sample_texts: tuple[str, ...] = ()
        for _ in range(args.runs):
            started = time.perf_counter()
            result = engine(image, use_cls=False)
            totals.append(time.perf_counter() - started)
            elapse = getattr(result, "elapse_list", None)
            if elapse and len(elapse) >= 3:
                if elapse[0] is not None:
                    detections.append(float(elapse[0]))
                if elapse[2] is not None:
                    recognitions.append(float(elapse[2]))
            texts = getattr(result, "txts", None)
            if texts:
                sample_texts = tuple(str(text).strip() for text in texts if str(text).strip())

        thread_label = "auto" if threads == -1 else str(threads)
        sample = " | ".join(sample_texts[:3])
        print(
            f"{thread_label:>7}  {init_seconds * 1000:7.1f}  "
            f"{format_ms(statistics.median(totals))}  "
            f"{format_ms(percentile(totals, 0.9))}  "
            f"{format_ms(max(totals))}  "
            f"{format_ms(statistics.median(detections)) if detections else '       -'}  "
            f"{format_ms(statistics.median(recognitions)) if recognitions else '       -'}  "
            f"{len(sample_texts):5d}  {sample}"
        )
        if args.show_samples:
            print(
                " " * 9
                + "total="
                + ", ".join(f"{value * 1000:.1f}" for value in totals)
            )
            print(
                " " * 9
                + "det="
                + ", ".join(f"{value * 1000:.1f}" for value in detections)
            )
            print(
                " " * 9
                + "rec="
                + ", ".join(f"{value * 1000:.1f}" for value in recognitions)
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
