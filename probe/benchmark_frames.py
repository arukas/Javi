"""Compare real calibrated reads of synthetic PNGs. Only window lookup and capture are faked."""
import argparse
import hashlib
import json
import statistics
import time
from types import SimpleNamespace
from unittest.mock import patch

import Quartz as Q
from Foundation import NSMutableData
from benchmark_recognition import WIDTH, HEIGHT, REGION, scene
from calibration import Calibration
import perception as p


def png_bytes(image):
    data = NSMutableData.data()
    dest = Q.CGImageDestinationCreateWithData(data, 'public.png', 1, None)
    Q.CGImageDestinationAddImage(dest, image, None)
    assert Q.CGImageDestinationFinalize(dest)
    return bytes(data)


def pixels_digest(path):
    image = p._load_png_image(path)
    data = Q.CGDataProviderCopyData(Q.CGImageGetDataProvider(image))
    return hashlib.sha256(data).digest()


def run(n):
    painted, _ = scene(render_text=True)
    ctx = Q.CGBitmapContextCreate(None, WIDTH, HEIGHT, 8, WIDTH * 4,
                                  Q.CGColorSpaceCreateDeviceRGB(), Q.kCGImageAlphaPremultipliedLast)
    Q.CGContextDrawImage(ctx, Q.CGRectMake(0, 0, WIDTH, HEIGHT), painted)
    Q.CGContextSetRGBFillColor(ctx, 0, 0, 0, 1)
    Q.CGContextFillRect(ctx, Q.CGRectMake(600, 1080, 1, 1))
    frames = [png_bytes(painted), png_bytes(Q.CGBitmapContextCreateImage(ctx))]
    x, y, w, h = REGION
    cal = Calibration(WIDTH, HEIGHT, x*WIDTH, y*HEIGHT, w*WIDTH, h*HEIGHT)
    win = SimpleNamespace(wid=1, title='chat', w=WIDTH, h=HEIGHT, x=0, y=0)
    versions = {'always': lambda path: None, 'pixels': pixels_digest, 'png': p._capture_digest}
    previous = {k: {} for k in versions}
    expected = {}
    timings = {(name, state): [] for name in versions for state in ('same', 'changed')}

    def capture(_wid, path):
        return path.write_bytes(frames[index]) > 0

    with patch.object(p, 'capture_window', capture), patch.object(p, 'find_wechat_window', lambda _: win):
        index = 0
        # Every algorithm sees the same sequence, with order rotated to spread thermal drift.
        for i in range(-1, 2*n):
            changed = i % 2
            index ^= changed
            order = list(versions)
            shift = i % len(order)
            for name in order[shift:]+order[:shift]:
                prev = previous[name]
                with patch.object(p, '_capture_digest', versions[name]):
                    start = time.perf_counter_ns()
                    result = p.read_conversation(calibration=cal, prev_layout=prev.get('layout'),
                                                 prev_fingerprint=prev.get('fingerprint'))
                    elapsed = (time.perf_counter_ns()-start)/1e6
                assert result['ok'] and result['unchanged'] == (not changed and name != 'always')
                if not result['unchanged']:
                    previous[name] = result
                full = previous[name]
                assert full['chat_title'] == 'TEAM CHAT' and len(full['messages']) >= 9
                rows = json.dumps([full['chat_title'], [vars(m) for m in full['messages']]], sort_keys=True)
                assert rows == expected.setdefault(index, rows)
                if i >= 0:
                    timings[name, 'changed' if changed else 'same'].append(elapsed)
    print(f'{WIDTH}x{HEIGHT} {len(frames[0])} bytes, n={n} per state, output',
          *(hashlib.sha256(s.encode()).hexdigest()[:12] for s in expected.values()))
    for (name, state), samples in timings.items():
        p95 = statistics.quantiles(samples, n=20, method='inclusive')[18]
        print(f'{name:7s} {state:7s} median={statistics.median(samples):.3f}ms p95={p95:.3f}ms')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=int, default=21)
    count = parser.parse_args().runs
    if count < 2:
        parser.error('--runs must be at least 2')
    run(count)
