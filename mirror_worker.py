from __future__ import annotations

import argparse
import json
import signal
import struct
import sys
import threading
import time

import cv2

from py_scrcpy_sdk import ScrcpyClient, ScrcpyConfig
from py_scrcpy_sdk.protocol import serialize_keycode


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--max-size", type=int, default=1440)
    parser.add_argument("--max-fps", type=int, default=30)
    parser.add_argument("--bit-rate", type=int, default=16_000_000)
    return parser.parse_args()


def write_packet(
    payload: bytes | memoryview,
    source_width: int,
    source_height: int,
    frame_width: int,
    frame_height: int,
    lock: threading.Lock,
) -> None:
    packet_size = len(payload) + 16
    with lock:
        sys.stdout.buffer.write(
            struct.pack(
                ">IIIII",
                packet_size,
                source_width,
                source_height,
                frame_width,
                frame_height,
            )
        )
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()


def write_error(message: str, lock: threading.Lock) -> None:
    payload = message.encode("utf-8", "replace")
    with lock:
        sys.stdout.buffer.write(struct.pack(">I", 0))
        sys.stdout.buffer.write(struct.pack(">I", len(payload)))
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()


def command_loop(
    client: ScrcpyClient,
    stop_event: threading.Event,
    render_size: list[int],
    render_size_lock: threading.Lock,
) -> None:
    while not stop_event.is_set():
        line = sys.stdin.buffer.readline()
        if not line:
            return
        try:
            command = json.loads(line.decode("utf-8"))
            kind = command.get("type")
            if kind == "tap":
                client.tap(int(command["x"]), int(command["y"]))
            elif kind == "swipe":
                client.swipe(
                    int(command["x1"]),
                    int(command["y1"]),
                    int(command["x2"]),
                    int(command["y2"]),
                    duration_ms=max(80, min(1500, int(command.get("duration_ms", 300)))),
                )
            elif kind == "paste_text":
                text = command.get("text")
                if isinstance(text, str) and text:
                    client.paste_text(text)
            elif kind == "input_text":
                text = command.get("text")
                if isinstance(text, str) and text:
                    client.input_text(text)
            elif kind == "keycode":
                keycode = int(command["keycode"])
                metastate = max(0, int(command.get("metastate", 0)))
                if metastate:
                    # py-scrcpy-sdk's public helper cannot carry modifier
                    # state. Send the two protocol messages directly so
                    # shifted ASCII does not fall back to slower text input.
                    client._send_control(
                        serialize_keycode(0, keycode, metastate=metastate)
                    )
                    client._send_control(
                        serialize_keycode(1, keycode, metastate=metastate)
                    )
                else:
                    client.press_key(keycode)
            elif kind == "set_render_size":
                width = max(1, min(4096, int(command["width"])))
                height = max(1, min(4096, int(command["height"])))
                with render_size_lock:
                    render_size[0] = width
                    render_size[1] = height
        except Exception:
            continue


def main() -> None:
    args = parse_args()
    output_lock = threading.Lock()
    stop_event = threading.Event()
    render_size = [0, 0]
    render_size_lock = threading.Lock()
    client = ScrcpyClient(
        ScrcpyConfig(
            serial=args.serial,
            adb_path=args.adb,
            max_size=args.max_size,
            max_fps=args.max_fps,
            video_bit_rate=args.bit_rate,
            frame_timeout=8,
        )
    )

    def stop(_signum=None, _frame=None) -> None:
        stop_event.set()
        try:
            client.stop()
        except Exception:
            pass
        if _signum is not None:
            raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        threading.Thread(
            target=command_loop,
            args=(client, stop_event, render_size, render_size_lock),
            daemon=True,
        ).start()
        client.start()
        client.wait_until_ready(timeout=8, copy=False)
        # The desktop sends its canvas size immediately after spawning this
        # worker. Give that tiny command a chance to arrive so the first frame
        # does not take the expensive full-resolution fallback path.
        render_size_deadline = time.monotonic() + 0.25
        while time.monotonic() < render_size_deadline and not stop_event.is_set():
            with render_size_lock:
                if render_size[0] > 0 and render_size[1] > 0:
                    break
            time.sleep(0.01)
        last_sent_at = 0.0
        output_interval = 1 / max(1, min(args.max_fps, 30))
        last_frame_counter = -1
        while not stop_event.is_set():
            # ScrcpyClient.frames() yields while holding frame_condition.
            # Resizing or a temporarily slow stdout pipe would therefore
            # block the decoder and accumulate stale encoded frames. Snapshot
            # the newest ndarray reference under the lock, then do all heavy
            # work after releasing it. The decoder replaces (rather than
            # mutates) latest_frame, so the reference remains safe to use.
            with client.frame_condition:
                while (
                    client.frame_counter == last_frame_counter
                    and client.reader_error is None
                    and not client.stop_event.is_set()
                    and not stop_event.is_set()
                ):
                    client.frame_condition.wait(timeout=0.25)
                if client.reader_error is not None:
                    raise RuntimeError(
                        f"video reader failed: {client.reader_error}"
                    ) from client.reader_error
                if client.stop_event.is_set() or stop_event.is_set():
                    break
                frame = client.latest_frame
                last_frame_counter = client.frame_counter
            if frame is None:
                continue
            if stop_event.is_set():
                break
            now = time.monotonic()
            if now - last_sent_at < output_interval:
                continue
            source_height, source_width = frame.shape[:2]
            with render_size_lock:
                render_width, render_height = render_size
            output_frame = frame
            if render_width > 0 and render_height > 0:
                scale = min(
                    render_width / max(1, source_width),
                    render_height / max(1, source_height),
                    1.0,
                )
                target_width = max(1, round(source_width * scale))
                target_height = max(1, round(source_height * scale))
                if (target_width, target_height) != (source_width, source_height):
                    output_frame = cv2.resize(
                        frame,
                        (target_width, target_height),
                        interpolation=cv2.INTER_AREA,
                    )
            frame_height, frame_width = output_frame.shape[:2]
            rgb_frame = cv2.cvtColor(output_frame, cv2.COLOR_BGR2RGB)
            write_packet(
                memoryview(rgb_frame).cast("B"),
                source_width,
                source_height,
                frame_width,
                frame_height,
                output_lock,
            )
            last_sent_at = now
    except Exception as exc:
        try:
            write_error(str(exc) or exc.__class__.__name__, output_lock)
        except Exception:
            pass
    finally:
        stop_event.set()
        try:
            client.stop()
        except Exception:
            pass


if __name__ == "__main__":
    main()
