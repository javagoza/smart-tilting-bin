#!/usr/bin/env python3
"""Theremin Painter — 2D ASCII greyscale gesture canvas for the CN0569 over SSH.

Tracks continuous (x, y) hand position and proximity (L) from an ADPD2140
sensor on the CN0569 board, rendering strokes in ASCII greyscale into a
circular history buffer:
  * Closer hand  -> higher reflection L -> denser / darker ASCII glyphs (@, %, #)
  * Farther hand -> lower reflection L  -> lighter / sparser glyphs (., :, -)

Controls (live over SSH):
  * Space       : Clear circular buffer (canvas)
  * C           : Recalibrate background baseline (keep hands away)
  * I           : Toggle paper mode (dark ink on light background)
  * + / -       : Adjust spatial zoom (angle span)
  * [ / ]       : Adjust proximity ceiling (L max)
  * X / Y       : Flip horizontal or vertical axis
  * Q           : Quit cleanly

Simulated test modes (no hardware required):
  python3 theremin_painter.py --sim       # Lissajous wave / keyboard
  python3 theremin_painter.py --sim-e14   # Draws the element14 (e14) logo
"""
import argparse
import curses
import math
import threading
import time
from collections import deque
from dataclasses import dataclass

from adpd1080 import ADPD1080, SMBus2Bus
from gesture import position

# 9 visible ASCII density levels from lightest (far) to darkest/densest (close)
GREY_RAMP = ".:-=+*#%@"


@dataclass(frozen=True)
class StrokePoint:
    x: float          # normalised canvas coordinate [-1.0, 1.0]
    y: float          # normalised canvas coordinate [-1.0, 1.0]
    intensity: float  # normalised proximity [0.0, 1.0]
    stroke_id: int
    timestamp: float


def clamp(val, lo, hi):
    return lo if val < lo else hi if val > hi else val


def intensity_to_char(intensity):
    idx = int(round(clamp(intensity, 0.0, 1.0) * (len(GREY_RAMP) - 1)))
    return GREY_RAMP[idx]


def _resample_stroke(vertices, step=0.04):
    """Resample a 2D polyline at roughly constant arc-length spacing."""
    pts = []
    for i in range(len(vertices) - 1):
        x0, y0 = vertices[i]
        x1, y1 = vertices[i + 1]
        dist = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(math.ceil(dist / step)))
        for k in range(n):
            t = k / n
            pts.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    pts.append(vertices[-1])
    return pts


def _build_e14_sequence():
    """Build timed (x, y, intensity, local_stroke_id) steps for the e14 logo.
    None entries represent brief 'hand lifted' pauses between strokes."""
    strokes = [
        # 'e' (crossbar -> upper loop -> left stem -> bottom curve)
        [
            (-0.82, 0.04),
            (-0.26, 0.04),
            (-0.26, -0.18),
            (-0.32, -0.28),
            (-0.42, -0.32),
            (-0.68, -0.32),
            (-0.78, -0.28),
            (-0.82, -0.16),
            (-0.82, 0.34),
            (-0.78, 0.46),
            (-0.68, 0.52),
            (-0.28, 0.52),
        ],
        # '1' (tall vertical bar)
        [
            (-0.02, -0.60),
            (-0.02, 0.52),
        ],
        # '4' (left vertical -> rounded corner -> horizontal crossbar)
        [
            (0.24, -0.60),
            (0.24, 0.08),
            (0.28, 0.17),
            (0.38, 0.21),
            (0.86, 0.21),
        ],
        # '4' (right vertical stem)
        [
            (0.66, -0.60),
            (0.66, 0.52),
        ],
    ]

    seq = []
    for sid, verts in enumerate(strokes):
        pts = _resample_stroke(verts, step=0.04)
        total = max(1, len(pts) - 1)
        for idx, (x, y) in enumerate(pts):
            u = idx / total
            # Hand dips closer (darker) in the middle of each stroke, lighter at ends
            intensity = 0.45 + 0.55 * math.sin(math.pi * u)
            seq.append((x, y, intensity, sid))
        seq.extend([None] * 8)  # brief lift between strokes
    seq.extend([None] * 60)     # admire finished logo before next pass
    return seq


class SensorThereminWorker:
    """Continuously samples the CN0569 and writes strokes into a circular buffer."""

    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.recal_event = threading.Event()

        self.buffer = deque(maxlen=args.history)
        self.baseline = [0] * 8
        self.span = args.span
        self.l_thresh = args.l_thresh
        self.l_max = args.l_max
        self.flip_x = args.flip_x
        self.flip_y = args.flip_y

        self.cursor = None          # (nx, ny, intensity, raw_L) when hand present
        self.raw_level = 0
        self._stroke_id = 0
        self._gap_frames = 999
        self._ema_x = 0.0
        self._ema_y = 0.0
        self._ema_l = 0.0
        self._last_saved = None     # (nx, ny, intensity, t)

        self.dev = ADPD1080(
            SMBus2Bus(args.bus, args.addr),
            fs_hz=args.fs,
            fifo_burst=not args.no_burst,
        )
        self.dev.init()
        self.irq = None
        if args.int_gpio is not None:
            from irq import InterruptLine

            self.irq = InterruptLine(
                args.int_gpio, args.gpio_chip, active_low=args.int_active_low
            )
            self.dev.use_interrupt(
                self.irq.wait,
                packets=args.int_packets,
                active_low=args.int_active_low,
                open_drain=args.int_open_drain,
            )

        self.thread = threading.Thread(target=self._run, daemon=True)

    def calibrate(self, n=24):
        acc = [0] * 8
        for _ in range(n):
            frame = self.dev.next_frame()
            for i, val in enumerate(frame):
                acc[i] += val
        self.baseline = [int(a / n) for a in acc]
        with self.lock:
            self._gap_frames = 999
            self.cursor = None

    def start(self):
        self.dev.start()
        print("Calibrating sensor baseline (keep hands away)...")
        self.calibrate()
        print("Calibration complete. Opening ASCII canvas...")
        self.thread.start()

    def clear_buffer(self):
        with self.lock:
            self.buffer.clear()
            self._last_saved = None

    def request_recalibrate(self):
        self.recal_event.set()

    def snapshot(self):
        with self.lock:
            return (
                list(self.buffer),
                self.cursor,
                self.raw_level,
                self.buffer.maxlen,
                self.span,
                self.l_max,
                self.flip_x,
                self.flip_y,
            )

    def _run(self):
        s_off = 4 * self.args.sensor
        alpha = self.args.smooth
        while not self.stop_event.is_set():
            if self.recal_event.is_set():
                self.recal_event.clear()
                self.calibrate()
            try:
                frame = self.dev.next_frame()
            except Exception:
                if self.stop_event.is_set():
                    break
                raise

            v = [max(0, f - b) for f, b in zip(frame, self.baseline)]
            ch = v[s_off : s_off + 4]
            level = ch[0] + ch[1] + ch[2] + ch[3]
            now = time.monotonic()

            with self.lock:
                self.raw_level = level
                if level <= self.l_thresh:
                    self._gap_frames += 1
                    if self._gap_frames >= 3:
                        self.cursor = None
                    continue

                raw_x, raw_y = position(ch)
                if self.flip_x:
                    raw_x = -raw_x
                if self.flip_y:
                    raw_y = -raw_y

                if self._gap_frames >= 3:
                    # Starting a new continuous brushstroke
                    self._stroke_id += 1
                    self._ema_x = raw_x
                    self._ema_y = raw_y
                    self._ema_l = float(level)
                    self._last_saved = None
                else:
                    self._ema_x = alpha * raw_x + (1.0 - alpha) * self._ema_x
                    self._ema_y = alpha * raw_y + (1.0 - alpha) * self._ema_y
                    self._ema_l = alpha * level + (1.0 - alpha) * self._ema_l
                self._gap_frames = 0

                nx = clamp(self._ema_x / self.span, -1.0, 1.0)
                ny = clamp(self._ema_y / self.span, -1.0, 1.0)
                norm_l = clamp(
                    (self._ema_l - self.l_thresh) / max(1.0, self.l_max - self.l_thresh),
                    0.0,
                    1.0,
                )
                # Perceptual curve so greyscale spreads smoothly over distance
                intensity = norm_l ** 0.45
                self.cursor = (nx, ny, intensity, int(self._ema_l))

                should_store = self._last_saved is None
                if not should_store:
                    lx, ly, li, lt = self._last_saved
                    moved = math.hypot(nx - lx, ny - ly) >= 0.015
                    shade_changed = abs(intensity - li) >= 0.08
                    dwell = (now - lt) >= 0.12
                    should_store = moved or shade_changed or dwell

                if should_store:
                    self.buffer.append(
                        StrokePoint(nx, ny, intensity, self._stroke_id, now)
                    )
                    self._last_saved = (nx, ny, intensity, now)

    def stop(self):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1.0)
        try:
            self.dev.stop()
        finally:
            self.dev.bus.close()
            if self.irq is not None:
                self.irq.close()


class SimulatedThereminWorker:
    """Offline simulator for testing the ASCII circular buffer over SSH."""

    def __init__(self, args, pattern="wave"):
        self.lock = threading.Lock()
        self.buffer = deque(maxlen=args.history)
        self.span = args.span
        self.l_thresh = args.l_thresh
        self.l_max = args.l_max
        self.flip_x = args.flip_x
        self.flip_y = args.flip_y
        self.vx = 0.0
        self.vy = 0.0
        self.v_int = 0.55
        self.mode = pattern  # "wave" | "e14" | "manual"
        self.drawing = True
        self.stroke_id = 1
        self._t0 = time.monotonic()

        self._e14_seq = _build_e14_sequence()
        self._seq_t0 = self._t0
        self._seq_idx = 0
        self._e14_cycle = 0

    def start(self):
        pass

    def stop(self):
        pass

    def clear_buffer(self):
        with self.lock:
            self.buffer.clear()

    def request_recalibrate(self):
        pass

    def set_mode(self, mode):
        with self.lock:
            if mode == "e14":
                self.mode = "e14"
                self._seq_t0 = time.monotonic()
                self._seq_idx = 0
                self._e14_cycle += 10
                self.drawing = False
            elif mode == "wave":
                self.mode = "wave" if self.mode != "wave" else "manual"
                self.stroke_id += 1
                self.drawing = True

    def step_sim(self):
        now = time.monotonic()
        with self.lock:
            if self.mode == "e14":
                target = int((now - self._seq_t0) * 32.0)
                seq_len = len(self._e14_seq)
                while self._seq_idx <= target:
                    pos = self._seq_idx % seq_len
                    if self._seq_idx > 0 and pos == 0:
                        self._e14_cycle += 10
                    item = self._e14_seq[pos]
                    self._seq_idx += 1
                    if item is None:
                        self.drawing = False
                    else:
                        x, y, inten, sid = item
                        self.vx, self.vy, self.v_int = x, y, inten
                        self.drawing = True
                        nx = -x if self.flip_x else x
                        ny = -y if self.flip_y else y
                        self.buffer.append(
                            StrokePoint(nx, ny, inten, self._e14_cycle + sid, now)
                        )
            elif self.mode == "wave":
                t = now - self._t0
                self.vx = 0.78 * math.sin(1.3 * t)
                self.vy = 0.72 * math.sin(2.6 * t)
                self.v_int = 0.5 + 0.48 * math.sin(0.9 * t)
                if self.drawing:
                    nx = -self.vx if self.flip_x else self.vx
                    ny = -self.vy if self.flip_y else self.vy
                    self.buffer.append(StrokePoint(nx, ny, self.v_int, self.stroke_id, now))
            else:
                if self.drawing:
                    nx = -self.vx if self.flip_x else self.vx
                    ny = -self.vy if self.flip_y else self.vy
                    self.buffer.append(StrokePoint(nx, ny, self.v_int, self.stroke_id, now))

    def move(self, dx, dy, di=0.0):
        with self.lock:
            if self.mode != "manual":
                self.mode = "manual"
                self.stroke_id += 1
            self.vx = clamp(self.vx + dx, -1.0, 1.0)
            self.vy = clamp(self.vy + dy, -1.0, 1.0)
            self.v_int = clamp(self.v_int + di, 0.05, 1.0)

    def toggle_pen(self):
        with self.lock:
            self.drawing = not self.drawing
            if self.drawing:
                self.stroke_id += 1

    def snapshot(self):
        self.step_sim()
        with self.lock:
            nx = -self.vx if self.flip_x else self.vx
            ny = -self.vy if self.flip_y else self.vy
            fake_l = int(
                self.l_thresh + (self.v_int ** (1.0 / 0.45)) * (self.l_max - self.l_thresh)
            )
            cursor = (nx, ny, self.v_int, fake_l) if self.drawing else None
            return (
                list(self.buffer),
                cursor,
                fake_l if self.drawing else 0,
                self.buffer.maxlen,
                self.span,
                self.l_max,
                self.flip_x,
                self.flip_y,
            )


def safe_add(stdscr, y, x, text, attr=0):
    max_y, max_x = stdscr.getmaxyx()
    if y < 0 or y >= max_y or x >= max_x:
        return
    if x < 0:
        text = text[-x:]
        x = 0
    clipped = text[: max_x - x - 1]
    if clipped:
        try:
            stdscr.addstr(y, x, clipped, attr)
        except curses.error:
            pass


def init_colours():
    if not curses.has_colors():
        return {"has_color": False}
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    curses.init_pair(1, curses.COLOR_WHITE, bg)
    curses.init_pair(2, curses.COLOR_CYAN, bg)
    curses.init_pair(3, curses.COLOR_YELLOW, bg)
    curses.init_pair(4, curses.COLOR_BLACK, curses.COLOR_WHITE)  # paper ink
    curses.init_pair(5, curses.COLOR_RED, curses.COLOR_WHITE)    # paper cursor
    return {
        "has_color": True,
        "white": curses.color_pair(1),
        "cyan": curses.color_pair(2) | curses.A_BOLD,
        "yellow": curses.color_pair(3) | curses.A_BOLD,
        "paper": curses.color_pair(4),
        "paper_cursor": curses.color_pair(5) | curses.A_BOLD,
    }


def paint_canvas(stdscr, worker, paper_mode=False):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.nodelay(True)
    stdscr.timeout(33)  # ~30 FPS refresh over SSH
    colours = init_colours()
    status_msg = "Move your hand above the CN0569 to paint (closer = darker)."
    if isinstance(worker, SimulatedThereminWorker):
        status_msg = f"Simulator mode: {worker.mode.upper()}"

    while True:
        # Handle SSH keyboard controls
        while True:
            key = stdscr.getch()
            if key == -1:
                break
            if key in (ord("q"), ord("Q")):
                return
            elif key == ord(" "):
                worker.clear_buffer()
                status_msg = "Canvas cleared."
            elif key in (ord("c"), ord("C")):
                worker.request_recalibrate()
                status_msg = "Baseline recalibrated (keep hands away)."
            elif key in (ord("i"), ord("I")):
                paper_mode = not paper_mode
                status_msg = f"Canvas theme: {'Light Paper' if paper_mode else 'Dark Terminal'}."
            elif key in (ord("+"), ord("=")):
                with worker.lock:
                    worker.span = max(0.10, round(worker.span - 0.05, 2))
                    s = worker.span
                status_msg = f"Zoom in: angle span = +/-{s:.2f}"
            elif key in (ord("-"), ord("_")):
                with worker.lock:
                    worker.span = min(1.00, round(worker.span + 0.05, 2))
                    s = worker.span
                status_msg = f"Zoom out: angle span = +/-{s:.2f}"
            elif key == ord("["):
                with worker.lock:
                    worker.l_max = max(worker.l_thresh + 5000, int(worker.l_max * 0.8))
                    lm = worker.l_max
                status_msg = f"Proximity sensitivity up: L_max = {lm}"
            elif key == ord("]"):
                with worker.lock:
                    worker.l_max = min(1_000_000, int(worker.l_max * 1.25))
                    lm = worker.l_max
                status_msg = f"Proximity sensitivity down: L_max = {lm}"
            elif key in (ord("x"), ord("X")):
                with worker.lock:
                    worker.flip_x = not worker.flip_x
                    fx = worker.flip_x
                status_msg = f"Horizontal axis flipped: {fx}"
            elif key in (ord("y"), ord("Y")):
                with worker.lock:
                    worker.flip_y = not worker.flip_y
                    fy = worker.flip_y
                status_msg = f"Vertical axis flipped: {fy}"
            elif isinstance(worker, SimulatedThereminWorker):
                if key in (curses.KEY_LEFT, ord("a"), ord("A")):
                    worker.move(-0.06, 0.0)
                elif key in (curses.KEY_RIGHT, ord("d"), ord("D")):
                    worker.move(0.06, 0.0)
                elif key in (curses.KEY_UP, ord("w"), ord("W")):
                    worker.move(0.0, -0.06)
                elif key in (curses.KEY_DOWN, ord("s"), ord("S")):
                    worker.move(0.0, 0.06)
                elif key in (ord("z"), ord("Z")):
                    worker.move(0.0, 0.0, 0.1)
                elif key in (ord("u"), ord("U")):
                    worker.move(0.0, 0.0, -0.1)
                elif key in (ord("t"), ord("T")):
                    worker.set_mode("wave")
                    status_msg = f"Simulator mode: {worker.mode.upper()}"
                elif key in (ord("e"), ord("E")):
                    worker.set_mode("e14")
                    status_msg = "Simulator mode: E14 LOGO"
                elif key in (ord("p"), ord("P")):
                    worker.toggle_pen()
                    status_msg = "Toggled simulated pen."

        points, cursor, raw_l, cap, span, l_max, flip_x, flip_y = worker.snapshot()

        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()
        if max_y < 14 or max_x < 56:
            safe_add(stdscr, 0, 0, f"Terminal too small ({max_x}x{max_y}). Resize to >= 56x14.")
            stdscr.refresh()
            continue

        canvas_w = max_x - 2
        canvas_h = max_y - 6
        top_y = 1

        # Header
        title = "=== THEREMIN PAINTER (CN0569 2D ASCII GREYSCALE) ==="
        safe_add(stdscr, 0, max(0, (max_x - len(title)) // 2), title, colours.get("cyan", 0))

        # Canvas background & border
        safe_add(stdscr, top_y, 0, "+" + "-" * canvas_w + "+")
        paper_attr = colours.get("paper", curses.A_REVERSE) if paper_mode else colours.get("white", 0)
        blank_row = " " * canvas_w
        for r in range(canvas_h):
            safe_add(stdscr, top_y + 1 + r, 0, "|")
            safe_add(stdscr, top_y + 1 + r, 1, blank_row, paper_attr)
            safe_add(stdscr, top_y + 1 + r, 1 + canvas_w, "|")
        bottom_y = top_y + 1 + canvas_h
        safe_add(stdscr, bottom_y, 0, "+" + "-" * canvas_w + "+")

        def to_cell(nx, ny):
            cx = int(round((nx + 1.0) * 0.5 * (canvas_w - 1)))
            cy = int(round((ny + 1.0) * 0.5 * (canvas_h - 1)))
            return clamp(cx, 0, canvas_w - 1), clamp(cy, 0, canvas_h - 1)

        # Render circular buffer into off-screen cell grid (preserves newer points + age fade)
        grid = {}  # (cx, cy) -> (char, age_ratio, intensity)
        n_pts = len(points)
        for idx, pt in enumerate(points):
            age_ratio = (idx + 1) / n_pts if n_pts else 1.0  # 0=oldest, 1=newest
            cx1, cy1 = to_cell(pt.x, pt.y)

            if idx > 0 and points[idx - 1].stroke_id == pt.stroke_id:
                prev = points[idx - 1]
                cx0, cy0 = to_cell(prev.x, prev.y)
                steps = max(1, abs(cx1 - cx0), abs(cy1 - cy0))
                for s in range(steps + 1):
                    t = s / steps
                    ix = int(round(cx0 + (cx1 - cx0) * t))
                    iy = int(round(cy0 + (cy1 - cy0) * t))
                    ii = prev.intensity + (pt.intensity - prev.intensity) * t
                    grid[(ix, iy)] = (intensity_to_char(ii), age_ratio, ii)
            else:
                grid[(cx1, cy1)] = (intensity_to_char(pt.intensity), age_ratio, pt.intensity)

        # Blit painted cells onto the curses canvas
        for (cx, cy), (ch, age_ratio, intensity) in grid.items():
            if paper_mode:
                attr = paper_attr | (curses.A_DIM if age_ratio < 0.25 else curses.A_BOLD if intensity > 0.65 else 0)
            else:
                if age_ratio < 0.20 or intensity < 0.30:
                    attr = colours.get("white", 0) | curses.A_DIM
                elif intensity > 0.70:
                    attr = colours.get("white", 0) | curses.A_BOLD
                else:
                    attr = colours.get("white", 0)
            safe_add(stdscr, top_y + 1 + cy, 1 + cx, ch, attr)

        # Draw live hand crosshair
        if cursor is not None:
            nx, ny, c_int, _ = cursor
            hx, hy = to_cell(nx, ny)
            c_attr = colours.get("paper_cursor" if paper_mode else "yellow", curses.A_BOLD)
            safe_add(stdscr, top_y + 1 + hy, 1 + hx, "+", c_attr)

        # Telemetry & Theremin HUD
        if cursor is not None:
            nx, ny, c_int, ema_l = cursor
            brush = intensity_to_char(c_int)
            hand_txt = f"ACTIVE Pos:({nx:+.2f},{ny:+.2f}) L:{ema_l:<6d} Brush:[{brush}] {int(c_int * 100):3d}%"
        else:
            hand_txt = f"AWAY   (L:{raw_l:<6d}) — hover hand to paint"

        hud1 = (
            f"Hand: {hand_txt} | "
            f"Buffer: {n_pts}/{cap} | Span:+/-{span:.2f} Lmax:{l_max}"
        )
        hud2 = f"Greyscale (Far->Close): {' '.join(GREY_RAMP)} | {status_msg}"
        hud3 = "Keys: Space=Clear  C=Recal  I=Paper  +/-=Zoom  [/]=Range  X/Y=Flip  Q=Quit"
        if isinstance(worker, SimulatedThereminWorker):
            hud3 = "Sim: Arrows/WASD=Move  Z/U=Depth  P=Pen  T=Wave  E=e14  I=Paper  Space=Clear  Q=Quit"

        safe_add(stdscr, bottom_y + 1, 1, hud1, colours.get("cyan", 0))
        safe_add(stdscr, bottom_y + 2, 1, hud2, colours.get("white", 0))
        safe_add(stdscr, bottom_y + 3, 1, hud3, colours.get("white", 0))

        stdscr.refresh()


def main():
    ap = argparse.ArgumentParser(description="2D ASCII Theremin Gesture Painter for CN0569")
    ap.add_argument("--bus", type=int, default=1)
    ap.add_argument("--addr", type=lambda s: int(s, 0), default=0x64)
    ap.add_argument("--fs", type=int, default=512)
    ap.add_argument("--l-thresh", type=int, default=2000, help="Minimum signal L to detect hand")
    ap.add_argument("--l-max", type=int, default=180000, help="Signal L for darkest brush")
    ap.add_argument("--span", type=float, default=0.35, help="Angle span mapped to canvas edge")
    ap.add_argument("--smooth", type=float, default=0.35, help="EMA smoothing factor (0..1)")
    ap.add_argument("--history", type=int, default=400, help="Circular buffer size (points)")
    ap.add_argument("--sensor", type=int, choices=[0, 1], default=0, help="ADPD2140 sensor index")
    ap.add_argument("--flip-x", action="store_true", help="Invert horizontal axis")
    ap.add_argument("--flip-y", action="store_true", help="Invert vertical axis")
    ap.add_argument("--paper", action="store_true", help="Start in light-paper mode")
    ap.add_argument("--no-burst", action="store_true")
    ap.add_argument("--int-gpio", type=int, metavar="BCM")
    ap.add_argument("--int-active-low", action="store_true")
    ap.add_argument("--int-open-drain", action="store_true")
    ap.add_argument("--int-packets", type=int, default=2, choices=[1, 2, 3])
    ap.add_argument("--gpio-chip", default="/dev/gpiochip0")
    ap.add_argument("--sim", action="store_true", help="Simulated Theremin mode without I2C hardware")
    ap.add_argument("--sim-e14", action="store_true", help="Simulated mode painting the e14 logo")
    args = ap.parse_args()

    if args.sim or args.sim_e14:
        worker = SimulatedThereminWorker(args, pattern="e14" if args.sim_e14 else "wave")
    else:
        worker = SensorThereminWorker(args)

    worker.start()
    try:
        curses.wrapper(paint_canvas, worker, args.paper)
    finally:
        worker.stop()


if __name__ == "__main__":
    main()