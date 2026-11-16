#!/usr/bin/env python3
"""Magpie Recycler — ASCII console game controlled by ADPD1080 gestures over SSH.

Controls (gesture or keyboard):
  * LEFT  / RIGHT (or A / D / Arrow keys): move the magpie between the 5 lanes.
  * UP    (or W / Up arrow):    recycle the caught item.
  * DOWN  (or S / Down arrow):  send the caught item to general waste (do not recycle).
  * CLICK (or Space / Enter):   start / restart game.
  * C: recalibrate sensor baseline (keep hands away).
  * Q: quit cleanly.

Run with real hardware (same flags as demo.py):
  python3 magpie_game.py --int-gpio 25

Run without hardware (keyboard-only test mode over SSH):
  python3 magpie_game.py --keyboard
"""
import argparse
import curses
import queue
import random
import threading
import time
from dataclasses import dataclass

from adpd1080 import ADPD1080, SMBus2Bus
from gesture import Gesture, GestureEngine

LANES = 5
ARENA_HEIGHT = 13
CATCH_ROW = 11.0
MAX_LIVES = 5
SORT_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class WasteItem:
    name: str
    tag: str
    recyclable: bool


ITEMS = [
    # Recyclable items (swipe UP)
    WasteItem("Plastic Bottle", "[BTL]", True),
    WasteItem("Aluminium Can", "[CAN]", True),
    WasteItem("Newspaper", "[PAP]", True),
    WasteItem("Glass Jar", "[JAR]", True),
    WasteItem("Cardboard Box", "[BOX]", True),
    # Non-recyclable / general waste items (swipe DOWN)
    WasteItem("Apple Core", "[APL]", False),
    WasteItem("Banana Peel", "[BNA]", False),
    WasteItem("Greasy Pizza Box", "[PIZ]", False),
    WasteItem("Used Tissue", "[TIS]", False),
    WasteItem("Broken Ceramic", "[CER]", False),
]

MAGPIE_RIGHT = [
    r"  (o> ",
    r" /( )\_",
    r"  ^ ^ ",
]

MAGPIE_LEFT = [
    r" <o)  ",
    r"_/( )\\",
    r"  ^ ^ ",
]

MAGPIE_HOLD_RIGHT = [
    r"  (o>*",
    r" /( )\_",
    r"  ^ ^ ",
]

MAGPIE_HOLD_LEFT = [
    r"*<o)  ",
    r"_/( )\\",
    r"  ^ ^ ",
]


class SensorWorker:
    """Runs GestureEngine in a background thread and forwards filtered gestures."""

    def __init__(self, args):
        self.args = args
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.recal_event = threading.Event()
        self.lock = threading.Lock()
        self.status = {"l0": 0, "l1": 0, "present": False, "last": "-"}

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

        self._last_gesture_t = 0.0
        self.engine = GestureEngine(
            self.dev.next_frame,
            on_event=self._on_event,
            l_thresh=args.l_thresh,
            d_thresh=args.d_thresh,
        )
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _on_event(self, event):
        if event.kind != "gesture":
            return
        if self.args.sensor != "any" and str(event.sensor) != self.args.sensor:
            return
        now = time.monotonic()
        if now - self._last_gesture_t < self.args.cooldown:
            return
        self._last_gesture_t = now
        with self.lock:
            self.status["last"] = f"{event.gesture.name} (S{event.sensor})"
        self.queue.put(event.gesture)

    def start(self):
        self.dev.start()
        print("Calibrating sensor baseline (keep hands away)...")
        self.engine.calibrate()
        print("Calibration complete. Launching game...")
        self.thread.start()

    def request_recalibrate(self):
        self.recal_event.set()

    def _run(self):
        while not self.stop_event.is_set():
            if self.recal_event.is_set():
                self.recal_event.clear()
                self.engine.calibrate()
            try:
                frame = self.dev.next_frame()
            except Exception:
                if self.stop_event.is_set():
                    break
                raise
            self.engine.process_frame(frame)
            with self.lock:
                self.status["l0"] = self.engine.trackers[0].level
                self.status["l1"] = self.engine.trackers[1].level
                self.status["present"] = self.engine.present

    def get_status(self):
        with self.lock:
            return dict(self.status)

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
        return {}
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    curses.init_pair(1, curses.COLOR_GREEN, bg)   # Recycle / positive
    curses.init_pair(2, curses.COLOR_YELLOW, bg)  # Falling / prompt
    curses.init_pair(3, curses.COLOR_RED, bg)     # Waste / error
    curses.init_pair(4, curses.COLOR_CYAN, bg)    # Magpie / HUD
    curses.init_pair(5, curses.COLOR_WHITE, bg)   # Neutral
    return {
        "green": curses.color_pair(1) | curses.A_BOLD,
        "yellow": curses.color_pair(2) | curses.A_BOLD,
        "red": curses.color_pair(3) | curses.A_BOLD,
        "cyan": curses.color_pair(4) | curses.A_BOLD,
        "white": curses.color_pair(5),
    }


def play(stdscr, worker):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    stdscr.nodelay(True)
    stdscr.timeout(40)
    colours = init_colours()

    def c(name):
        return colours.get(name, 0)

    state = "title"  # "title" | "playing" | "gameover"
    lane = LANES // 2
    facing_right = True
    score = 0
    best_score = 0
    lives = MAX_LIVES
    streak = 0
    sorted_ok = 0

    falling = None       # dict(item, lane, y, speed)
    holding = None       # WasteItem caught in the beak
    sort_deadline = 0.0
    next_spawn_at = 0.0
    feedback = "Ready! Catch falling items and sort them."
    feedback_colour = "cyan"

    def reset_game():
        nonlocal lane, facing_right, score, lives, streak, sorted_ok
        nonlocal falling, holding, next_spawn_at, feedback, feedback_colour
        lane = LANES // 2
        facing_right = True
        score = 0
        lives = MAX_LIVES
        streak = 0
        sorted_ok = 0
        falling = None
        holding = None
        next_spawn_at = time.monotonic() + 0.5
        feedback = "Move LEFT/RIGHT to catch an item!"
        feedback_colour = "cyan"

    def spawn_item():
        speed = min(3.5, 1.7 + sorted_ok * 0.06)
        return {
            "item": random.choice(ITEMS),
            "lane": random.randrange(LANES),
            "y": 0.0,
            "speed": speed,
        }

    def read_actions():
        actions = []
        if worker is not None:
            while True:
                try:
                    actions.append(worker.queue.get_nowait())
                except queue.Empty:
                    break
        while True:
            key = stdscr.getch()
            if key == -1:
                break
            if key in (ord("q"), ord("Q")):
                actions.append("QUIT")
            elif key in (ord("c"), ord("C")):
                actions.append("RECAL")
            elif key in (curses.KEY_LEFT, ord("a"), ord("A")):
                actions.append(Gesture.LEFT)
            elif key in (curses.KEY_RIGHT, ord("d"), ord("D")):
                actions.append(Gesture.RIGHT)
            elif key in (curses.KEY_UP, ord("w"), ord("W")):
                actions.append(Gesture.UP)
            elif key in (curses.KEY_DOWN, ord("s"), ord("S")):
                actions.append(Gesture.DOWN)
            elif key in (ord(" "), ord("\n"), ord("\r"), curses.KEY_ENTER):
                actions.append(Gesture.CLICK)
        return actions

    last_t = time.monotonic()

    while True:
        now = time.monotonic()
        dt = min(0.1, now - last_t)
        last_t = now

        for act in read_actions():
            if act == "QUIT":
                return
            if act == "RECAL":
                if worker is not None:
                    worker.request_recalibrate()
                    feedback = "Recalibrating sensor baseline..."
                    feedback_colour = "yellow"
                continue

            if state in ("title", "gameover"):
                if act in (Gesture.CLICK, Gesture.UP, Gesture.DOWN):
                    reset_game()
                    state = "playing"
                continue

            # state == "playing"
            if holding is None:
                if act == Gesture.LEFT and lane > 0:
                    lane -= 1
                    facing_right = False
                elif act == Gesture.RIGHT and lane < LANES - 1:
                    lane += 1
                    facing_right = True
            else:
                if act in (Gesture.UP, Gesture.DOWN):
                    chose_recycle = act == Gesture.UP
                    if chose_recycle == holding.recyclable:
                        streak += 1
                        pts = 10 + min(streak - 1, 5) * 5
                        score += pts
                        sorted_ok += 1
                        best_score = max(best_score, score)
                        bin_name = "RECYCLING" if chose_recycle else "GENERAL WASTE"
                        feedback = f"Squawk! {holding.name} -> {bin_name} (+{pts} pts)"
                        feedback_colour = "green"
                    else:
                        lives -= 1
                        streak = 0
                        right_bin = "RECYCLING" if holding.recyclable else "GENERAL WASTE"
                        feedback = f"Wrong bin! {holding.name} belongs in {right_bin}."
                        feedback_colour = "red"
                    holding = None
                    next_spawn_at = now + 0.45

        if state == "playing":
            if holding is not None:
                if now >= sort_deadline:
                    lives -= 1
                    streak = 0
                    feedback = f"Too slow! Dropped {holding.name}. (-1 life)"
                    feedback_colour = "red"
                    holding = None
                    next_spawn_at = now + 0.45
            elif falling is None:
                if now >= next_spawn_at:
                    falling = spawn_item()
            else:
                falling["y"] += falling["speed"] * dt
                if falling["y"] >= CATCH_ROW:
                    item = falling["item"]
                    if falling["lane"] == lane:
                        holding = item
                        sort_deadline = now + SORT_TIMEOUT_S
                        feedback = f"Caught {item.name}! UP=Recycle | DOWN=Do not recycle"
                        feedback_colour = "yellow"
                    else:
                        lives -= 1
                        streak = 0
                        feedback = f"Missed {item.name}! (-1 life)"
                        feedback_colour = "red"
                        next_spawn_at = now + 0.55
                    falling = None

            if lives <= 0:
                best_score = max(best_score, score)
                state = "gameover"

        # --- Render ASCII UI ---
        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()
        if max_y < 22 or max_x < 64:
            safe_add(stdscr, 0, 0, f"Terminal too small ({max_x}x{max_y}). Resize to >= 64x22.", c("red"))
            stdscr.refresh()
            continue

        lane_width = 11
        board_w = LANES * lane_width + 2
        ox = max(1, (max_x - board_w) // 2)

        # Header
        title = "=== MAGPIE RECYCLER (CN0569 GESTURE GAME) ==="
        safe_add(stdscr, 0, max(1, (max_x - len(title)) // 2), title, c("cyan"))

        hearts = "<3 " * max(0, lives) + ".. " * max(0, MAX_LIVES - max(0, lives))
        hud = f"Score: {score:<4d}  Best: {best_score:<4d}  Streak: x{max(1, streak):<2d}  Lives: {hearts}"
        safe_add(stdscr, 1, ox, hud, c("white"))

        # Top bins indicator
        safe_add(stdscr, 2, ox, "  [^ UP: RECYCLE]                           [v DOWN: DO NOT RECYCLE]", c("green"))

        # Arena border
        top_y = 3
        safe_add(stdscr, top_y, ox, "+" + "-" * (board_w - 2) + "+", c("white"))
        for r in range(ARENA_HEIGHT):
            safe_add(stdscr, top_y + 1 + r, ox, "|", c("white"))
            safe_add(stdscr, top_y + 1 + r, ox + board_w - 1, "|", c("white"))
        ground_y = top_y + 1 + ARENA_HEIGHT
        safe_add(stdscr, ground_y, ox, "+" + "=" * (board_w - 2) + "+", c("white"))

        if state == "title":
            lines = [
                "Welcome to Magpie Recycler!",
                "",
                "Items will fall down 5 lanes.",
                "1. Swipe LEFT / RIGHT to hop and catch them.",
                "2. Swipe UP to recycle, or DOWN for general waste.",
                "",
                "   (o>   Help the magpie keep the park clean!",
                "  /( )\\_",
                "   ^ ^",
                "",
                "Press SPACE / ENTER or perform a CLICK gesture to start.",
            ]
            for idx, txt in enumerate(lines):
                safe_add(stdscr, top_y + 2 + idx, ox + 4, txt, c("cyan" if idx in (0, 6, 7, 8) else "white"))

        elif state == "gameover":
            lines = [
                "GAME OVER!",
                "",
                f"Final Score : {score}",
                f"Best Score  : {best_score}",
                f"Items Sorted: {sorted_ok}",
                "",
                "Press SPACE / ENTER or CLICK gesture to play again.",
                "Press Q to quit.",
            ]
            for idx, txt in enumerate(lines):
                safe_add(stdscr, top_y + 3 + idx, ox + 6, txt, c("red" if idx == 0 else "white"))

        else:
            # Draw lane markers along ground
            for i in range(LANES):
                lx = ox + 1 + i * lane_width + lane_width // 2
                safe_add(stdscr, ground_y, lx, str(i + 1), c("white"))

            # Draw falling item
            if falling is not None:
                fy = top_y + 1 + int(falling["y"])
                fx = ox + 1 + falling["lane"] * lane_width + (lane_width - len(falling["item"].tag)) // 2
                safe_add(stdscr, fy, fx, falling["item"].tag, c("yellow"))
                name_x = ox + 1 + falling["lane"] * lane_width + max(0, (lane_width - len(falling["item"].name)) // 2)
                if fy > top_y + 1:
                    safe_add(stdscr, fy - 1, name_x, falling["item"].name[:lane_width], c("white"))

            # Draw magpie at bottom of arena
            if holding is not None:
                sprite = MAGPIE_HOLD_RIGHT if facing_right else MAGPIE_HOLD_LEFT
            else:
                sprite = MAGPIE_RIGHT if facing_right else MAGPIE_LEFT
            mx = ox + 1 + lane * lane_width + 2
            my = ground_y - len(sprite)
            for i, row in enumerate(sprite):
                safe_add(stdscr, my + i, mx, row, c("cyan"))

            # If holding an item, display sorting banner inside top of arena
            if holding is not None:
                rem = max(0.0, sort_deadline - now)
                banner = f"HOLDING: {holding.name}  ({rem:.1f}s)"
                prompt = "Swipe UP = Recycle  |  Swipe DOWN = Do Not Recycle"
                safe_add(stdscr, top_y + 2, ox + (board_w - len(banner)) // 2, banner, c("yellow"))
                safe_add(stdscr, top_y + 3, ox + (board_w - len(prompt)) // 2, prompt, c("white"))

        # Feedback & sensor telemetry bar
        safe_add(stdscr, ground_y + 1, ox, feedback, c(feedback_colour))
        if worker is not None:
            st = worker.get_status()
            tele = (
                f"Sensor L0:{st['l0']:<6d} L1:{st['l1']:<6d} "
                f"Hand:{'YES' if st['present'] else 'no ':<3s}  "
                f"Last:{st['last']:<16s}"
            )
        else:
            tele = "Keyboard mode (no I2C sensor). Arrows/WASD to play."
        safe_add(stdscr, ground_y + 2, ox, tele, c("white"))
        safe_add(
            stdscr,
            ground_y + 3,
            ox,
            "Keys: Arrows/WASD=Move/Sort  Space=Start  C=Recalibrate  Q=Quit",
            c("white"),
        )

        stdscr.refresh()


def main():
    ap = argparse.ArgumentParser(description="Magpie Recycler ASCII gesture game for CN0569")
    ap.add_argument("--bus", type=int, default=1)
    ap.add_argument("--addr", type=lambda s: int(s, 0), default=0x64)
    ap.add_argument("--fs", type=int, default=512)
    ap.add_argument("--l-thresh", type=int, default=2000)
    ap.add_argument("--d-thresh", type=float, default=0.07)
    ap.add_argument("--no-burst", action="store_true")
    ap.add_argument("--int-gpio", type=int, metavar="BCM")
    ap.add_argument("--int-active-low", action="store_true")
    ap.add_argument("--int-open-drain", action="store_true")
    ap.add_argument("--int-packets", type=int, default=2, choices=[1, 2, 3])
    ap.add_argument("--gpio-chip", default="/dev/gpiochip0")
    ap.add_argument(
        "--sensor",
        choices=["0", "1", "any"],
        default="0",
        help="Which ADPD2140 sensor controls the game (default: 0)",
    )
    ap.add_argument(
        "--cooldown",
        type=float,
        default=0.25,
        help="Minimum seconds between consecutive gestures (default: 0.25)",
    )
    ap.add_argument(
        "--keyboard",
        action="store_true",
        help="Run without ADPD1080 hardware (keyboard control only)",
    )
    args = ap.parse_args()

    worker = None
    if not args.keyboard:
        worker = SensorWorker(args)
        worker.start()

    try:
        curses.wrapper(play, worker)
    finally:
        if worker is not None:
            worker.stop()


if __name__ == "__main__":
    main()