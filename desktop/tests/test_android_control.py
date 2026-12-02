"""固定协议的真实 socket 回归，不连接/操作手机。"""
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from android_control import AndroidControlChannel, AndroidSocketController, FINGER_ID, MAX_TEXT_BYTES, SCROLL_CONTENT_RATIO, SCROLL_PENDING_MAX, SCROLL_STEP_MAX, SCROLL_MAX_PENDING_AGE_SECONDS, text_bytes
from mirror_control import MirrorControlError


class DevicePeer:
    def __init__(self, stream):
        self.stream = stream
        self.packets = []
        self.timestamps = []
        self.text = "原有文字"
        self.ignore_set = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def read(self, size):
        data = bytearray()
        while len(data) < size:
            chunk = self.stream.recv(size - len(data))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return bytes(data)

    def run(self):
        try:
            while True:
                kind = self.read(1)[0]
                if kind in (0, 2, 3):
                    self.packets.append(bytes([kind]) + self.read({0: 13, 2: 31, 3: 20}[kind]))
                    self.timestamps.append(time.monotonic())
                elif kind == 8:
                    self.packets.append(bytes([kind]) + self.read(1))
                    if self.text is not None:
                        data = self.text.encode("utf-8")
                        self.stream.sendall(b"\0" + struct.pack(">I", len(data)) + data)
                elif kind == 9:
                    header = self.read(13)
                    sequence, paste, size = struct.unpack(">QBI", header)
                    data = self.read(size)
                    self.packets.append(bytes([kind]) + header + data)
                    if not self.ignore_set:
                        self.text = data.decode("utf-8")
                    self.stream.sendall(b"\1" + struct.pack(">Q", sequence))
                elif kind in (5, 6, 11):
                    self.packets.append(bytes([kind]))
                else:
                    raise ValueError(kind)
        except (OSError, EOFError):
            pass

    def close(self):
        self.stream.close()
        self.thread.join(1)


class AndroidControlTests(unittest.TestCase):
    def setUp(self):
        client, peer = socket.socketpair()
        client.settimeout(0.1)
        self.geometry = (1080, 2400)
        self.peer = DevicePeer(peer)
        self.channel = AndroidControlChannel(client, lambda: self.geometry)
        self.controller = AndroidSocketController(self.channel)

    def tearDown(self):
        self.controller.close()
        self.channel.close()
        self.peer.close()
        self.assertFalse(self.channel._reader.is_alive())
        if self.controller._scroll_thread:
            self.assertFalse(self.controller._scroll_thread.is_alive())

    def barrier(self):
        self.channel.get_clipboard()

    def scroll_packets(self):
        return [p for p in self.peer.packets if p[0] == 2]

    def pointer_y(self, packet):
        return struct.unpack(">I", packet[14:18])[0] / (self.geometry[1] - 1)

    def pointer_x(self, packet):
        return struct.unpack(">I", packet[10:14])[0] / (self.geometry[0] - 1)

    def scroll_displacement(self):
        positions = [self.pointer_y(p) for p in self.scroll_packets()]
        return sum(abs(b - a) for a, b in zip(positions, positions[1:]))

    def wait_for_scroll(self, timeout=3.0):
        """等到拖动线程把排队的位移发完并抬手。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.controller._scroll_lock:
                idle = not any(abs(v) > 1e-6 for v in self.controller._scroll_pending)
            packets = self.scroll_packets()
            if idle and packets and packets[-1][1] == 1:
                return
            time.sleep(0.01)
        self.fail("拖动手势未在限定时间内结束")

    def test_continuous_finger_down_moves_up_without_adb(self):
        with patch("subprocess.run", side_effect=AssertionError("must not spawn adb")):
            for action, x in [("down", .1), ("move", .3), ("move", .5), ("up", .8)]:
                self.controller.send({"type": "touch", "action": action, "x": x, "y": .5})
            self.barrier()
        packets = [p for p in self.peer.packets if p[0] == 2]
        self.assertEqual([p[1] for p in packets], [0, 2, 2, 1])
        for p in packets:
            self.assertEqual(len(p), 32)
            self.assertEqual(struct.unpack(">Q", p[2:10])[0], FINGER_ID)
            self.assertEqual(struct.unpack(">HH", p[18:22]), (1080, 2400))
        self.assertEqual(struct.unpack(">H", packets[-1][22:24])[0], 0)

    def test_cancel_and_blur_release_pointer(self):
        self.controller.send({"type": "touch", "action": "down", "x": .2, "y": .4})
        self.controller.send({"type": "touch", "action": "cancel", "x": .2, "y": .4})
        self.barrier()
        self.assertEqual([p[1] for p in self.peer.packets if p[0] == 2], [0, 1])

    def test_move_and_up_without_down_are_ignored(self):
        for action in ("move", "up"):
            self.controller.send({"type": "touch", "action": action, "x": .2, "y": .3})
        self.barrier()
        self.assertFalse(any(p[0] == 2 for p in self.peer.packets))

    def test_closing_old_lease_cannot_release_new_finger(self):
        self.controller.send({"type": "touch", "action": "down", "x": .2, "y": .3})
        other = AndroidSocketController(self.channel)
        other.send({"type": "touch", "action": "down", "x": .4, "y": .5})
        self.controller.close()
        other.send({"type": "touch", "action": "up", "x": .4, "y": .5})
        self.barrier()
        self.assertEqual([p[1] for p in self.peer.packets if p[0] == 2], [0, 1, 0, 1])

    def test_rotated_geometry_releases_touch_in_current_coordinates(self):
        self.controller.send({"type": "touch", "action": "down", "x": .1, "y": .2})
        self.geometry = (2400, 1080)
        self.channel.cancel_touch()
        self.barrier()
        packets = [p for p in self.peer.packets if p[0] == 2]
        self.assertEqual(struct.unpack(">HH", packets[-1][18:22]), (2400, 1080))

    def test_unicode_paste_has_sequence_ack_and_readback(self):
        text = "中文输入🙂 ' $ & \n第二行"
        self.controller.send({"type": "text", "text": text})
        packet = next(p for p in self.peer.packets if p[0] == 9)
        self.assertEqual(packet[9], 1)
        self.assertEqual(packet[14:].decode("utf-8"), text)
        self.assertEqual(struct.unpack(">I", packet[10:14])[0], len(text.encode("utf-8")))
        self.assertEqual(self.peer.text, text)

    def test_ack_alone_does_not_prove_clipboard_success(self):
        self.peer.ignore_set = True
        with self.assertRaisesRegex(MirrorControlError, "未能写入"):
            self.channel.set_clipboard("新文字", paste=True)

    def test_explicit_clipboard_get_copy_and_no_autosync(self):
        self.assertEqual(self.peer.packets, [])
        self.assertEqual(self.channel.get_clipboard(copy=True), "原有文字")
        self.assertEqual(self.peer.packets, [b"\x08\x01"])

    def test_empty_device_response_does_not_reuse_old_clipboard(self):
        self.assertEqual(self.channel.get_clipboard(), "原有文字")
        self.peer.text = None
        self.assertIsNone(self.channel.get_clipboard(timeout=.03))

    def test_oversized_phone_clipboard_is_not_returned(self):
        self.peer.text = "字" * (MAX_TEXT_BYTES // 3 + 1)
        self.assertIsNone(self.channel.get_clipboard())

    def test_utf8_byte_limit_not_character_count(self):
        self.assertEqual(len(text_bytes("a" * MAX_TEXT_BYTES)), MAX_TEXT_BYTES)
        for value in ("字" * 22000, "a\0b", "\ud800", 123):
            with self.assertRaises(MirrorControlError):
                text_bytes(value)

    def test_invalid_touch_coordinates_send_nothing(self):
        for x in (True, -1, 2, float("nan"), "1"):
            with self.assertRaises(MirrorControlError):
                self.controller.send({"type": "touch", "action": "down", "x": x, "y": .3})
        self.barrier()
        self.assertFalse(any(p[0] == 2 for p in self.peer.packets))

    def test_keys_and_rotation_use_same_socket(self):
        self.controller.send({"type": "key", "key": "home"})
        self.controller.send({"type": "rotate"})
        self.barrier()
        self.assertEqual([p[0] for p in self.peer.packets], [0, 0, 11, 8])

    def test_scroll_drag_sends_incremental_small_moves(self):
        self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": 0.5})
        self.wait_for_scroll()
        packets = self.scroll_packets()
        self.assertEqual(packets[0][1], 0)
        self.assertEqual(packets[-1][1], 1)
        self.assertEqual(packets[-2][1], 3, "滚轮收尾先 CANCEL，不能再触发 Android fling")
        positions = [self.pointer_y(p) for p in packets]
        steps = [abs(b - a) for a, b in zip(positions, positions[1:])]
        self.assertGreaterEqual(len([p for p in packets if p[1] == 2]), 3)
        self.assertLessEqual(max(steps), SCROLL_STEP_MAX + 1e-3)
        self.assertAlmostEqual(self.scroll_displacement(), 0.5 * SCROLL_CONTENT_RATIO, delta=0.05)

    def test_scroll_pending_waits_for_the_drag_thread_instead_of_blocking(self):
        # 本项隔离验证排队不阻塞与正常总量；不把 CI 的调度暂停当成距离丢失。
        # 生产 60ms 过期语义由 test_stale_scroll_* 单独覆盖，不能取消该预算。
        with patch("android_control.SCROLL_MAX_PENDING_AGE_SECONDS", 1.0):
            started = time.monotonic()
            for _ in range(3):
                self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": 0.2})
            self.assertLess(time.monotonic() - started, 0.1)
            with self.controller._scroll_lock:
                self.assertGreater(self.controller._scroll_pending[1], 0)
            self.wait_for_scroll()
        self.assertAlmostEqual(self.scroll_displacement(), 0.6 * SCROLL_CONTENT_RATIO, delta=0.05)

    def test_horizontal_scroll_both_directions_finishes_paging_instead_of_cancelling_it(self):
        for direction in (-1, 1):
            with self.subTest(direction=direction):
                self.peer.packets.clear()
                with patch("android_control.SCROLL_MAX_PENDING_AGE_SECONDS", 1.0):
                    self.controller.send({"type": "scroll", "deltaX": direction * .5, "deltaY": 0})
                    self.wait_for_scroll()
                packets = self.scroll_packets()
                self.assertEqual(packets[0][1], 0)
                self.assertEqual(packets[-1][1], 1)
                self.assertNotIn(3, [p[1] for p in packets], "横向 CANCEL 会让部分轮播弹回原图")
                self.assertAlmostEqual(self.pointer_x(packets[-1]) - self.pointer_x(packets[0]),
                                       -direction * .5 * SCROLL_CONTENT_RATIO, delta=.002)
                self.assertTrue(all(abs(self.pointer_y(p) - .5) < .001 for p in packets))

    def test_horizontal_scroll_starts_under_cursor_not_at_screen_center(self):
        self.controller.send({"type": "scroll", "deltaX": .2, "deltaY": 0, "x": .6, "y": .2})
        self.wait_for_scroll()
        packets = self.scroll_packets()
        self.assertAlmostEqual(self.pointer_x(packets[0]), .6, delta=.001)
        self.assertTrue(all(abs(self.pointer_y(p) - .2) < .001 for p in packets))
        self.assertNotIn(3, [p[1] for p in packets])

    def test_tiny_horizontal_drift_is_cancelled_instead_of_becoming_a_click(self):
        self.controller.send({"type": "scroll", "deltaX": .01, "deltaY": 0, "x": .6, "y": .2})
        self.wait_for_scroll()
        self.assertEqual([p[1] for p in self.scroll_packets()[-2:]], [3, 1])

    def test_invalid_scroll_anchor_never_presses(self):
        for value in (True, None, -1, 2, float("nan"), float("inf"), "0.5"):
            with self.assertRaises(MirrorControlError):
                self.controller.send({"type": "scroll", "deltaX": .2, "deltaY": 0, "x": value, "y": .2})
        self.barrier()
        self.assertFalse(self.scroll_packets())

    def test_scroll_pending_is_capped(self):
        self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": 50})
        with self.controller._scroll_lock:
            self.assertLessEqual(self.controller._scroll_pending[1], SCROLL_PENDING_MAX)
        self.wait_for_scroll()
        self.assertGreater(self.scroll_displacement(), 0)
        self.assertLessEqual(self.scroll_displacement(), SCROLL_PENDING_MAX + 1e-3)

    def test_stale_scroll_is_discarded_instead_of_played_after_a_stall(self):
        # Block the first physical write, then make its queued distance old.
        original = self.controller._scroll_step
        started, resume = threading.Event(), threading.Event()
        def delayed(*args):
            started.set()
            resume.wait(1)
            original(*args)
        with patch.object(self.controller, "_scroll_step", side_effect=delayed):
            self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": 50})
            self.assertTrue(started.wait(1))
            with self.controller._scroll_lock:
                self.controller._scroll_last_input_at = time.monotonic() - SCROLL_MAX_PENDING_AGE_SECONDS - .1
            resume.set()
            self.wait_for_scroll()
        self.assertLessEqual(self.scroll_displacement(), SCROLL_STEP_MAX + 1e-3)

    def test_live_release_invalidates_inflight_step_and_keeps_horizontal_commit(self):
        for axis, expected in (("deltaX", [0, 2, 1]), ("deltaY", [0, 2, 3, 1])):
            with self.subTest(axis=axis):
                self.peer.packets.clear()
                original = self.controller._scroll_step
                waiting, resume, done = threading.Event(), threading.Event(), threading.Event()
                count = 0

                def pause_after_first(*args):
                    nonlocal count
                    count += 1
                    if count == 1:
                        original(*args)
                        return
                    waiting.set()
                    try:
                        resume.wait(1)
                        original(*args)
                    finally:
                        done.set()

                # Longer budget in this test isolates the release/epoch check from timer scheduling.
                with patch("android_control.SCROLL_LIVE_MAX_AGE_MS", 500), \
                     patch.object(self.controller, "_scroll_step", side_effect=pause_after_first):
                    try:
                        self.controller.send({"type": "scroll", axis: .5, "budgetMs": 300})
                        self.assertTrue(waiting.wait(1))
                        self.controller.send({"type": "scroll", "finish": "end"})
                    finally:
                        resume.set()
                    self.assertTrue(done.wait(1))
                    self.wait_for_scroll()
                self.assertEqual([packet[1] for packet in self.scroll_packets()], expected)

    def test_live_expired_step_never_presses_the_screen(self):
        original = self.controller._scroll_step
        finished = threading.Event()

        def delayed(dx, dy, epoch, deadline):
            time.sleep(max(0, deadline - time.monotonic()) + .002)
            original(dx, dy, epoch, deadline)
            finished.set()

        with patch.object(self.controller, "_scroll_step", side_effect=delayed):
            self.controller.send({"type": "scroll", "deltaY": .5, "budgetMs": 32})
            self.assertTrue(finished.wait(1))
            drained = False
            timeout = time.monotonic() + 1
            while not drained and time.monotonic() < timeout:
                with self.controller._scroll_lock:
                    drained = not any(self.controller._scroll_pending) and not self.controller._scroll_active
                if not drained:
                    time.sleep(.005)
            self.assertTrue(drained)
        self.barrier()
        self.assertFalse(self.scroll_packets())

    def test_blur_cancels_a_scroll_without_releasing_a_different_lease(self):
        self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": 3})
        time.sleep(.025)
        self.controller.send({"type": "touch", "action": "cancel", "x": .5, "y": .5})
        self.barrier()
        self.assertEqual([p[1] for p in self.scroll_packets()[-2:]], [3, 1])
        with self.controller._scroll_lock:
            self.assertEqual(self.controller._scroll_pending, [0.0, 0.0])
        other = AndroidSocketController(self.channel)
        other.send({"type": "touch", "action": "down", "x": .2, "y": .4})
        self.controller.close()
        other.send({"type": "touch", "action": "up", "x": .2, "y": .4})
        other.close()
        self.barrier()
        self.assertEqual([p[1] for p in self.scroll_packets()[-2:]], [0, 1])

    def test_direction_reversal_drops_old_pending_instead_of_cancelling_new_delta(self):
        # No worker is needed to check atomic accumulation semantics.
        with patch.object(threading.Thread, "start"):
            self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": .5})
            self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": -.1})
        with self.controller._scroll_lock:
            self.assertAlmostEqual(self.controller._scroll_pending[1], -.1 * SCROLL_CONTENT_RATIO)
        self.controller._scroll_thread = None

    def test_reversal_invalidates_a_whole_step_already_extracted_by_scroll_thread(self):
        original = self.controller._scroll_step
        extracted, resume = threading.Event(), threading.Event()

        def pause_first(*args):
            if not extracted.is_set():
                extracted.set()
                resume.wait(1)
            return original(*args)

        with patch("android_control.SCROLL_LIVE_MAX_AGE_MS", 500), \
             patch.object(self.controller, "_scroll_step", side_effect=pause_first):
            try:
                self.controller.send({"type": "scroll", "deltaY": .08, "budgetMs": 500})
                self.assertTrue(extracted.wait(1))
                with self.controller._scroll_lock:
                    self.assertEqual(self.controller._scroll_pending, [0.0, 0.0])
                self.controller.send({"type": "scroll", "deltaY": -.08, "budgetMs": 500})
            finally:
                resume.set()
            self.wait_for_scroll()
        moves = [self.pointer_y(packet) for packet in self.scroll_packets() if packet[1] == 2]
        self.assertEqual(len(moves), 1)
        self.assertAlmostEqual(moves[0], .536, delta=.001)

    def test_release_during_initial_touch_wait_sends_no_old_move(self):
        started, resume = threading.Event(), threading.Event()

        def pause(_seconds):
            started.set()
            resume.wait(1)

        with patch("android_control.time", SimpleNamespace(monotonic=time.monotonic, sleep=pause)), \
             patch("android_control.SCROLL_LIVE_MAX_AGE_MS", 500):
            try:
                self.controller.send({"type": "scroll", "deltaY": .08, "budgetMs": 500})
                self.assertTrue(started.wait(1))
                self.controller.send({"type": "scroll", "finish": "end"})
            finally:
                resume.set()
            self.wait_for_scroll()
            self.controller.close()
        self.assertEqual([packet[1] for packet in self.scroll_packets()], [0, 3, 1])

    def test_user_touch_discards_pending_scroll(self):
        self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": 4})
        time.sleep(0.05)
        self.controller.send({"type": "touch", "action": "down", "x": .5, "y": .5})
        with self.controller._scroll_lock:
            self.assertEqual(self.controller._scroll_pending, [0.0, 0.0])
        self.controller.send({"type": "touch", "action": "up", "x": .5, "y": .5})
        time.sleep(0.15)
        settled = len(self.peer.packets)
        time.sleep(0.3)
        self.assertEqual(len(self.peer.packets), settled)
        self.assertEqual([p[1] for p in self.scroll_packets()[-2:]], [0, 1])

    def test_invalid_scroll_arguments_are_rejected(self):
        for value in (True, float("nan"), "1"):
            with self.assertRaisesRegex(MirrorControlError, "滚动参数不正确。"):
                self.controller.send({"type": "scroll", "deltaX": 0, "deltaY": value})
        self.barrier()
        self.assertFalse(self.scroll_packets())

    def test_closed_lease_cannot_send_or_close_the_video_channel(self):
        self.controller.close()
        self.assertFalse(self.channel.closed)
        with self.assertRaises(MirrorControlError):
            self.controller.send({"type": "key", "key": "home"})


if __name__ == "__main__":
    unittest.main()
