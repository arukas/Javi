"""Replay fixed 1468×1198 Retina pixels and OCR boxes. No screen, account or API."""
import argparse
import hashlib
import importlib.util
import json
import statistics
import sys
import time
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

import Quartz as Q

SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SOURCE))
from perception import TextBlock

WIDTH, HEIGHT = 1468, 1198
REGION = (.30, .10, .69, .72)


def draw_label(ctx, text, x, baseline):
    import AppKit as A
    import CoreText

    attrs = {A.NSFontAttributeName: A.NSFont.systemFontOfSize_(26),
             A.NSForegroundColorAttributeName: A.NSColor.blackColor()}
    string = A.NSAttributedString.alloc().initWithString_attributes_(text, attrs)
    Q.CGContextSetTextPosition(ctx, x, HEIGHT-baseline)
    CoreText.CTLineDraw(CoreText.CTLineCreateWithAttributedString(string), ctx)


def scene(render_text=False):
    ctx = Q.CGBitmapContextCreate(None, WIDTH, HEIGHT, 8, WIDTH * 4,
                                  Q.CGColorSpaceCreateDeviceRGB(), Q.kCGImageAlphaPremultipliedLast)
    Q.CGContextSetRGBFillColor(ctx, .98, .98, .98, 1)
    Q.CGContextFillRect(ctx, Q.CGRectMake(0, 0, WIDTH, HEIGHT))
    if render_text:
        draw_label(ctx, "TEAM CHAT", 484, 84)
    blocks = []
    for i in range(10):
        x, y = (484 if i % 2 == 0 else 1000), 151 + 80*i
        w = 40 if i == 0 else 420
        color = (.91, .91, .92) if i % 2 == 0 else (.60, .94, .56)
        Q.CGContextSetRGBFillColor(ctx, *color, 1)
        Q.CGContextFillRect(ctx, Q.CGRectMake(x, HEIGHT-y-48, w, 48))
        if render_text:
            draw_label(ctx, "7" if i == 0 else f"Meeting today {i}", x+8, y+34)
        blocks.append(TextBlock(f"消息{i}", 1, (x+10)/WIDTH, 1-(y+34)/HEIGHT,
                                min(80, w-16)/WIDTH, 20/HEIGHT))
    return Q.CGBitmapContextCreateImage(ctx), blocks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module-dir", type=Path, default=SOURCE,
                        help="directory containing the calibrated_messages.py version to time")
    parser.add_argument("--old-component", type=Path,
                        help="use an older component implementation with the selected color classifier")
    parser.add_argument("--vision", action="store_true", help="also run real Vision on rendered text")
    parser.add_argument("--runs", type=int, default=21)
    args = parser.parse_args()
    if args.runs < 2:
        parser.error("--runs must be at least 2")
    sys.path.insert(0, str(args.module_dir.resolve()))
    import calibrated_messages as classifier
    if args.old_component:
        spec = importlib.util.spec_from_file_location("old_classifier", args.old_component)
        reference = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reference)
        classifier.component = reference.component
    image, blocks = scene()
    # One omitted digit. Isolate the pixel search from Vision's variable runtime.
    with patch("perception.ocr_image", return_value=[TextBlock("7", .9, .2, .3, .25, .4)]):
        for name, operation in [
            ("classify", lambda: classifier.extract(image, blocks, REGION)),
            ("recover", lambda: classifier.recover_numeric_bubbles(image, blocks[1:], REGION)),
        ]:
            expected = operation()
            if len(expected) != 10:
                raise AssertionError((name, len(expected)))
            digest = hashlib.sha256(json.dumps([vars(m) for m in expected],
                                               sort_keys=True).encode()).hexdigest()[:16]
            samples = []
            for _ in range(args.runs):
                start = time.perf_counter_ns()
                result = operation()
                samples.append((time.perf_counter_ns()-start)/1e6)
                assert result == expected
            print(f"{name} n={args.runs} median={statistics.median(samples):.2f}ms "
                  f"p95={statistics.quantiles(samples, n=20, method='inclusive')[18]:.2f}ms "
                  f"output={digest}")


    if args.vision:
        from calibration import Calibration
        from perception import read_calibrated
        painted, _ = scene(render_text=True)
        x, y, w, h = REGION
        cal = Calibration(WIDTH, HEIGHT, x*WIDTH, y*HEIGHT, w*WIDTH, h*HEIGHT)
        win = {"wid": 1, "w": WIDTH, "h": HEIGHT}
        timings = []
        for _ in range(args.runs + 1):
            result = read_calibrated(painted, cal, win)
            assert result["chat_title"] == "TEAM CHAT"
            rows = [(m.text, m.side) for m in result["messages"]]
            assert len(rows) >= 9 and {side for _, side in rows} >= {"them", "me"}
            if timings:
                assert rows == previous
            previous = rows
            timings.append(result["timing_ms"]["total"])
        print(f"Vision+recover+classify n={args.runs} median={statistics.median(timings[1:]):.2f}ms "
              f"output={hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]}")

    from chat_context import Conversations
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/"conversations.json"
        names = {f"客户组{i:03d}": {} for i in range(200)}
        names["周末活动通知"] = {}
        path.write_text(json.dumps(names))
        store = Conversations(path)
        for title in ("周末活动通知", "周末活动通告"):
            samples = []
            for _ in range(args.runs+1):
                start = time.perf_counter_ns()
                matched = store.resolve_title(title)
                samples.append((time.perf_counter_ns()-start)/1e6)
                assert matched == "周末活动通知"
            print(f"title {'exact' if title == matched else 'OCR drift'} n={args.runs} "
                  f"cold={samples[0]:.4f}ms median={statistics.median(samples[1:]):.4f}ms")


if __name__ == "__main__":
    main()
