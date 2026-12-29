"""Offline SDK-worker tests; skipped when the optional runtime is not staged."""
import asyncio
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import plistlib
import ssl
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

DESKTOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP / "python"))
import coredevice_control  # noqa: E402
VENDOR = DESKTOP / "artifacts/coredevice-runtime/site-packages"
AVAILABLE = VENDOR.is_dir()
if AVAILABLE:
    sys.path[:0] = [str(DESKTOP / "coredevice_helper"), str(VENDOR)]
    import worker
    import prepare


@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def controller(self):
        c = worker.Controller("unit-test-selected-phone")
        c.hid = SimpleNamespace(send_keyboard=mock.AsyncMock(), send_touchscreen=mock.AsyncMock(),
                                send_report=mock.AsyncMock())
        c.touch_id = 257
        # 按键改走按次临时键盘连接；这里用同样返回 101 的上下文替身，测试主 HID 不受影响。
        @contextlib.asynccontextmanager
        async def keyboard_session():
            try:
                yield c.hid, 101
            finally:
                c.keyboard_closed = True
        c._keyboard_session = keyboard_session
        return c

    def test_mcp_ops_supported_in_windows_video_mode(self):
        self.assertTrue(worker.mcp_ops_supported(True, "win32"))
        self.assertFalse(worker.mcp_ops_supported(True, "darwin"))
        self.assertTrue(worker.mcp_ops_supported(False, "darwin"))

    async def test_key_opens_and_closes_a_separate_keyboard_hid_per_call(self):
        class FakeKeyboardHID:
            def __init__(self):
                self.entered = 0
                self.exited = 0
                self.sent = []

            async def __aenter__(self):
                self.entered += 1
                return self

            async def __aexit__(self, *exc):
                self.exited += 1

            async def create_keyboard_service(self, **kwargs):
                self.created = kwargs
                return 0x70000001

            async def send_keyboard(self, service_id, usages):
                self.sent.append((service_id, tuple(usages)))

        hid = FakeKeyboardHID()
        c = worker.Controller("unit-test-selected-phone")
        c.rsd = object()
        with mock.patch.object(worker, "UniversalHIDServiceService", return_value=hid) as factory, \
             mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.key((0x28,))
            await c.key((0x2A,))
        self.assertEqual(factory.call_count, 2)
        self.assertEqual((hid.entered, hid.exited), (2, 2))
        self.assertEqual(hid.sent, [(0x70000001, (0x28,)), (0x70000001, ()),
                                    (0x70000001, (0x2A,)), (0x70000001, ())])
        self.assertEqual(hid.created.get("product"), "Phone Media USB Keyboard")

    async def test_key_failure_still_releases_keys_then_closes_keyboard_connection(self):
        class FakeKeyboardHID:
            def __init__(self):
                self.sent = []
                self.exited = 0

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                self.exited += 1

            async def create_keyboard_service(self, **kwargs):
                return 0x70000001

            async def send_keyboard(self, service_id, usages):
                self.sent.append((service_id, tuple(usages)))
                if len(self.sent) == 2:
                    raise OSError("send failed")

        hid = FakeKeyboardHID()
        c = worker.Controller("unit-test-selected-phone")
        c.rsd = object()
        with mock.patch.object(worker, "UniversalHIDServiceService", return_value=hid), \
             mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()), \
             self.assertRaises(OSError):
            await c.key((0xE3, 0x19))
        self.assertEqual(hid.exited, 1)
        self.assertEqual(hid.sent[-1], (0x70000001, ()))

    async def test_chords_stage_modifier_before_letter_and_release_all(self):
        c = self.controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.key((0xE3, 0x19))
        self.assertEqual(c.hid.send_keyboard.call_args_list,
                         [mock.call(101, (0xE3,)), mock.call(101, (0xE3, 0x19)),
                          mock.call(101, (0xE3,)), mock.call(101, ())])

    async def test_failed_chord_still_releases_modifier(self):
        c = self.controller()
        c.hid.send_keyboard.side_effect = [None, OSError(), None]
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()), self.assertRaises(OSError):
            await c.key((0xE3, 0x19))
        self.assertEqual(c.hid.send_keyboard.call_args_list[-1], mock.call(101, ()))

    async def test_key_finally_suppresses_cleanup_error_to_preserve_primary_exception(self):
        c = self.controller()
        c.hid.send_keyboard.side_effect = [None, RuntimeError("primary"), OSError("cleanup-broken")]
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()), self.assertRaisesRegex(RuntimeError, "primary"):
            await c.key((0xE3, 0x19))
        self.assertEqual(c.hid.send_keyboard.call_args_list[-1], mock.call(101, ()))

    async def test_continuous_moves_ignore_unpressed_and_cancel_uses_physical_point(self):
        c = self.controller()
        await c.input({"type": "touch", "action": "move", "x": .2, "y": .3})
        c.hid.send_touchscreen.assert_not_called()
        await c.input({"type": "touch", "action": "down", "x": .25, "y": .75}, landscape=True)
        await c.input({"type": "touch", "action": "cancel", "x": 0, "y": 0}, landscape=False)
        self.assertEqual(c.hid.send_touchscreen.call_args_list[-1], mock.call(worker.TOUCHSCREEN_STATE_RELEASE, 16384, 16384, service_id=257))
        self.assertFalse(c.pressed)

    async def test_invalid_swipe_endpoint_never_presses(self):
        c = self.controller()
        with self.assertRaises(ValueError):
            await c.input({"type": "swipe", "fromX": .5, "fromY": .7, "toX": 2, "toY": .2})
        c.hid.send_touchscreen.assert_not_called()

    async def test_mcp_down_expires_during_display_query(self):
        c = self.controller()
        clock = [1.0]

        async def check_display():
            clock[0] = 1.3

        c.mcp_display = check_display
        with mock.patch.object(worker, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            with self.assertRaisesRegex(ValueError, "timeout"):
                await c.mcp_touch("a" * 32, {"action": "down", "x": .2, "y": .3}, 1.2)
        c.hid.send_touchscreen.assert_not_awaited()
        self.assertIsNone(c.mcp_touch_owner)

    async def test_mcp_cancel_only_releases_own_touch_without_deadline(self):
        c = self.controller()
        c.pressed = True
        c.mcp_touch_owner = "a" * 32
        await c.mcp_touch("b" * 32, {"action": "cancel"}, None)
        c.hid.send_touchscreen.assert_not_awaited()
        self.assertTrue(c.pressed)
        await c.mcp_touch("a" * 32, {"action": "cancel"}, None)
        c.hid.send_touchscreen.assert_awaited_once_with(worker.TOUCHSCREEN_STATE_RELEASE, *c.position, service_id=257)
        self.assertFalse(c.pressed)
        self.assertIsNone(c.mcp_touch_owner)

    async def test_subframe_touch_burst_is_paced_but_cancel_is_immediate(self):
        c = self.controller()
        c.last_touch_at = 1.0
        with mock.patch.object(worker.time, "monotonic", return_value=1.0), \
             mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()) as pause:
            await c.touch(.2, .3, True)
            await c.touch(.24, .34, True)
            await c.release()
            self.assertEqual(pause.await_count, 3)
            self.assertTrue(all(abs(call.args[0] - 1/60) < .0001 for call in pause.call_args_list))
            pause.reset_mock()
            await c.release(force=True)
            pause.assert_not_called()

    async def test_failed_gesture_attempts_release(self):
        c = self.controller()
        c.hid.send_touchscreen.side_effect = [None, OSError(), None]
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()), self.assertRaises(OSError):
            await c.gesture((.2, .8), (.2, .2), 30, False)
        self.assertEqual(c.hid.send_touchscreen.call_args_list[-1].args[0], worker.TOUCHSCREEN_STATE_RELEASE)

    async def test_sparse_large_move_interpolates_a_bounded_continuous_path(self):
        c = self.controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.touch(.1, .5, True)
            c.hid.send_touchscreen.reset_mock()
            await c.touch(.9, .5, True)
        points = [call.args[1] for call in c.hid.send_touchscreen.call_args_list]
        self.assertEqual(len(points), 7)
        self.assertEqual(points[-1], round(.9 * 65535))
        self.assertEqual(points, sorted(points))
        self.assertTrue(all(call.args[0] == worker.TOUCHSCREEN_STATE_CONTACT for call in c.hid.send_touchscreen.call_args_list))

    async def test_up_flushes_unsent_endpoint_before_lifting(self):
        c = self.controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.touch(.2, .3, True)
            c.hid.send_touchscreen.reset_mock()
            await c.touch(.25, .3, False)
        self.assertEqual(c.hid.send_touchscreen.call_args_list,
                         [mock.call(worker.TOUCHSCREEN_STATE_CONTACT, 16384, 19660, service_id=257),
                          mock.call(worker.TOUCHSCREEN_STATE_RELEASE, 16384, 19660, service_id=257)])
        self.assertFalse(c.pressed)

    async def test_trackpad_late_first_frame_and_release_never_press(self):
        c = self.controller()
        with mock.patch.object(worker, "time", SimpleNamespace(monotonic=lambda: 1.0)), \
             mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()) as pause:
            await c.input({"type": "touch", "action": "move", "x": .9, "y": .3,
                           "scrollGesture": True, "scrollFrom": {"x": .8, "y": .3}, "_deadlineMonotonic": 1.002})
            for _ in range(2):
                await c.input({"type": "touch", "action": "up", "x": .9, "y": .3, "scrollGesture": True})
        pause.assert_not_awaited()
        c.hid.send_touchscreen.assert_not_called()
        self.assertFalse(c.pressed)

    async def test_trackpad_admitted_first_move_finishes_even_if_hid_write_uses_remaining_budget(self):
        c = self.controller()
        clock = [1.0]

        async def pause(seconds):
            clock[0] += seconds

        async def slow_report(*args, **kwargs):
            clock[0] += .016

        c.hid.send_touchscreen.side_effect = slow_report
        with mock.patch.object(worker, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
             mock.patch.object(worker.asyncio, "sleep", side_effect=pause):
            await c.input({"type": "touch", "action": "move", "x": .3125, "y": .4,
                           "scrollGesture": True, "scrollFrom": {"x": .25, "y": .4}, "_deadlineMonotonic": 1.032})
            self.assertGreater(clock[0], 1.032)
            await c.input({"type": "touch", "action": "move", "x": .4, "y": .4,
                           "scrollGesture": True, "scrollFrom": {"x": .3125, "y": .4}, "_deadlineMonotonic": 1.032})
            await c.input({"type": "touch", "action": "up", "x": .4, "y": .4, "scrollGesture": True})
        self.assertEqual(c.hid.send_touchscreen.call_args_list,
                         [mock.call(worker.TOUCHSCREEN_STATE_CONTACT, 16384, 26214, service_id=257),
                          mock.call(worker.TOUCHSCREEN_STATE_CONTACT, 20480, 26214, service_id=257),
                          mock.call(worker.TOUCHSCREEN_STATE_RELEASE, 20480, 26214, service_id=257)])
        self.assertFalse(c.pressed)

    async def test_trackpad_after_edge_first_fresh_frame_restarts_and_does_not_replay_old_distance(self):
        c = self.controller()
        clock = [1.0]

        async def pause(seconds):
            clock[0] += seconds

        async def move(at, origin_y, end_y):
            clock[0] = max(clock[0], 1 + at)
            await c.input({"type": "touch", "action": "move", "x": .5, "y": end_y,
                           "scrollGesture": True, "scrollFrom": {"x": .5, "y": origin_y}, "_deadlineMonotonic": 1 + at + .032})

        with mock.patch.object(worker, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
             mock.patch.object(worker.asyncio, "sleep", side_effect=pause):
            await move(0, .11, .085)
            await move(.016, .085, .08)
            await c.input({"type": "touch", "action": "up", "x": .5, "y": .08, "scrollGesture": True})
            self.assertFalse(c.pressed)
            await move(.048, .5, .475)
            self.assertTrue(c.pressed)
            self.assertAlmostEqual(c.position[1] / 65535, .475, delta=.0001)
            # If earlier samples were coalesced out, this one contributes only its own .025 distance.
            await move(.080, .3, .275)
        self.assertAlmostEqual(c.position[1] / 65535, .45, delta=.0001)
        self.assertEqual([call.args[0] for call in c.hid.send_touchscreen.call_args_list], [
            worker.TOUCHSCREEN_STATE_CONTACT, worker.TOUCHSCREEN_STATE_CONTACT,
            worker.TOUCHSCREEN_STATE_CONTACT, worker.TOUCHSCREEN_STATE_RELEASE,
            worker.TOUCHSCREEN_STATE_CONTACT, worker.TOUCHSCREEN_STATE_CONTACT, worker.TOUCHSCREEN_STATE_CONTACT,
        ])

    async def test_trackpad_does_not_release_an_unrelated_pressed_pointer(self):
        c = self.controller()
        await c.input({"type": "touch", "action": "down", "x": .2, "y": .4})
        await c.input({"type": "touch", "action": "cancel", "x": .5, "y": .4, "scrollGesture": True})
        self.assertTrue(c.pressed)
        c.hid.send_touchscreen.assert_awaited_once()

    def native_controller(self):
        c = self.controller()
        c.native_scroll_id = 1281
        c.native_scroll_supported = True
        return c

    @staticmethod
    def sent_reports(c):
        return [call.args[1] for call in c.hid.send_report.call_args_list]

    async def test_native_scroll_begin_preserves_contract_direction_and_device_hub_gaps(self):
        c = self.native_controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()) as pause, \
             mock.patch.object(worker.native_scroll, "mach_absolute_time", return_value=7):
            await c.input({"type": "native_scroll", "phase": "begin", "x": .5, "y": .5,
                           "deltaX": 5, "deltaY": -7})
        reports = self.sent_reports(c)
        self.assertEqual([report[0] for report in reports], [19, 7, 7])
        self.assertEqual([report[1] for report in reports[1:]], [0x80, 0x01])
        self.assertEqual(struct.unpack_from("<b", reports[2], 3)[0], 5)
        self.assertEqual(struct.unpack_from("<b", reports[2], 4)[0], -7)
        self.assertEqual([call.args[0] for call in pause.call_args_list], [.02, .02])
        self.assertTrue(c.native_scroll_active)

    async def test_native_scroll_change_and_momentum_sequence(self):
        c = self.native_controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()), \
             mock.patch.object(worker.native_scroll, "mach_absolute_time", return_value=1):
            await c.native_scroll({"phase": "begin", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1})
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "change", "x": .5, "y": .5, "deltaX": -3, "deltaY": 4})
            await c.native_scroll({"phase": "change", "x": .5, "y": .5, "deltaX": 8,
                                   "deltaY": 0, "momentum": True})
            await c.native_scroll({"phase": "change", "x": .5, "y": .5, "deltaX": 6,
                                   "deltaY": 0, "momentum": True})
        reports = self.sent_reports(c)
        self.assertEqual([(report[1], report[2]) for report in reports],
                         [(0x02, 0), (0x04, 0), (0x00, 2), (0x00, 1)])
        self.assertEqual(struct.unpack_from("<b", reports[0], 3)[0], -3)
        self.assertEqual(struct.unpack_from("<b", reports[0], 4)[0], 4)
        self.assertEqual(struct.unpack_from("<b", reports[2], 3)[0], 8)
        self.assertEqual(struct.unpack_from("<b", reports[3], 3)[0], 6)

    async def test_native_scroll_end_keeps_momentum_window_then_releases(self):
        c = self.native_controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.native_scroll({"phase": "begin", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1})
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "end", "x": .5, "y": .5})
            self.assertTrue(c.native_scroll_active)
            self.assertTrue(c.native_scroll_ended)
            self.assertEqual([report[1] for report in self.sent_reports(c)], [0x04])
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "end", "x": .5, "y": .5})
        self.assertFalse(c.native_scroll_active)
        self.assertFalse(c.native_scroll_ended)
        self.assertEqual([report[1] for report in self.sent_reports(c)], [0x04])

    async def test_native_scroll_end_accepts_null_deltas_and_releases(self):
        c = self.native_controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.native_scroll({"phase": "begin", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1})
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "end", "x": .5, "y": .5,
                                   "deltaX": None, "deltaY": None})
            self.assertTrue(c.native_scroll_active)
            self.assertTrue(c.native_scroll_ended)
            await c.native_scroll({"phase": "end", "x": .5, "y": .5,
                                   "deltaX": None, "deltaY": None})
        self.assertFalse(c.native_scroll_active)
        self.assertEqual([report[1] for report in self.sent_reports(c)], [0x04, 0x04]);

    async def test_native_scroll_end_after_momentum_releases_without_extra_phase(self):
        c = self.native_controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.native_scroll({"phase": "begin", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1})
            await c.native_scroll({"phase": "change", "x": .5, "y": .5, "deltaX": 2,
                                   "deltaY": 0, "momentum": True})
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "end", "x": .5, "y": .5})
        self.assertFalse(c.native_scroll_active)
        self.assertEqual([report[1] for report in self.sent_reports(c)], [0x04])

    async def test_native_scroll_cancel_always_sends_end_and_clears(self):
        c = self.native_controller()
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
            await c.native_scroll({"phase": "begin", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1})
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "cancel", "x": .5, "y": .5})
            self.assertFalse(c.native_scroll_active)
            self.assertEqual([report[1] for report in self.sent_reports(c)], [0x04])
            c.hid.send_report.reset_mock()
            await c.native_scroll({"phase": "cancel", "x": .5, "y": .5})
        self.assertEqual([report[1] for report in self.sent_reports(c)], [0x04])

    async def test_native_scroll_change_without_active_gesture_is_ignored(self):
        c = self.native_controller()
        await c.native_scroll({"phase": "change", "x": .5, "y": .5,
                               "deltaX": 3, "deltaY": 0})
        await c.native_scroll({"phase": "end", "x": .5, "y": .5})
        c.hid.send_report.assert_not_called()

    async def test_native_scroll_rejects_invalid_events_before_sending(self):
        c = self.native_controller()
        cases = [
            {"phase": "update", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1},
            {"phase": "begin", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1, "momentum": True},
            {"phase": "begin", "x": 1.2, "y": .5, "deltaX": 1, "deltaY": 1},
            {"phase": "begin", "x": .5, "y": .5, "deltaX": 1},
            {"phase": "change", "x": .5, "y": .5, "deltaX": 1, "deltaY": 1,
             "momentum": 1},
        ]
        for event in cases:
            with self.subTest(event=event), self.assertRaises(ValueError):
                await c.native_scroll(event)
        c.hid.send_report.assert_not_called()

    async def test_native_scroll_unsupported_raises_without_touching_hid(self):
        c = self.controller()
        with self.assertRaisesRegex(ValueError, "unsupported_input"):
            await c.input({"type": "native_scroll", "phase": "begin", "x": .5, "y": .5,
                           "deltaX": 1, "deltaY": 1})
        c.hid.send_report.assert_not_called()

    async def test_native_scroll_write_failure_attempts_end_and_resets(self):
        c = self.native_controller()
        c.hid.send_report.side_effect = [None, None, OSError(), None]
        with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()), \
             self.assertRaises(OSError):
            await c.native_scroll({"phase": "begin", "x": .5, "y": .5,
                                   "deltaX": 1, "deltaY": 1})
        reports = self.sent_reports(c)
        self.assertEqual(reports[-1][1], 0x04)
        self.assertFalse(c.native_scroll_active)
        self.assertFalse(c.native_scroll_ended)

    def test_native_scroll_surface_requires_0x501_trackpad_hint(self):
        display = {"displayId": 1, "uniqueId": "display"}
        c = worker.Controller("unit")
        c._apply_hid_services({"connectedServices": [
            {"_ServiceID": 257, "displayUUID": "display"},
            {"_ServiceID": 1281, "DeviceTypeHint": "Trackpad"},
        ]}, display)
        self.assertEqual(c.touch_id, 257)
        self.assertEqual(c.native_scroll_id, 1281)
        self.assertTrue(c.native_scroll_supported)
        for services in (
            [{"_ServiceID": 257, "displayUUID": "display"}],
            [{"_ServiceID": 257, "displayUUID": "display"},
             {"_ServiceID": 1281, "DeviceTypeHint": "Keyboard"}],
        ):
            with self.subTest(services=services):
                missing = worker.Controller("unit")
                missing._apply_hid_services({"connectedServices": services}, display)
                self.assertIsNone(missing.native_scroll_id)
                self.assertFalse(missing.native_scroll_supported)

    async def test_idle_static_video_is_not_a_disconnect(self):
        aux = worker.AuxiliaryMedia(mock.Mock(), 1)
        aux.last_packet = -100000
        aux.last_probe = -100000
        aux.tasks = [mock.Mock(done=lambda: False)]
        aux.svc = SimpleNamespace(get_media_stream_server_status=mock.AsyncMock(return_value={"sessions": [
            {"connection": {"options": {"avcMediaStreamOptionClientSessionID": {"uuid": aux.session_id}}}}
        ]}))
        await aux.check_alive()
        aux.svc.get_media_stream_server_status.assert_awaited_once()

    async def test_cleanup_without_tokens_never_calls_stop_all_or_guesses(self):
        aux = worker.AuxiliaryMedia(mock.Mock(), 1)
        aux.svc = SimpleNamespace(stop_media_stream=mock.AsyncMock(), close=mock.AsyncMock())
        aux.receiver = mock.Mock()
        await aux.close()
        aux.svc.stop_media_stream.assert_not_called()
        aux.receiver.close.assert_called_once()

    async def test_cleanup_with_explicit_tokens_is_targeted(self):
        aux = worker.AuxiliaryMedia(mock.Mock(), 1)
        aux.tokens = [21]
        aux.svc = SimpleNamespace(stop_media_stream=mock.AsyncMock(), close=mock.AsyncMock())
        await aux.close()
        aux.svc.stop_media_stream.assert_awaited_once_with(stop_all=False, identifiers=[21])

    async def test_start_does_not_replace_an_existing_developer_capture(self):
        aux = worker.AuxiliaryMedia(mock.Mock(), 1)
        aux.svc = SimpleNamespace(connect=mock.AsyncMock(),
                                  get_media_stream_server_status=mock.AsyncMock(return_value={"sessions": [{"connection": {}}]}),
                                  start_video_stream=mock.AsyncMock())
        with self.assertRaisesRegex(ValueError, "media_session_in_use"):
            await aux.open()
        aux.svc.start_video_stream.assert_not_called()
        self.assertIsNone(aux.receiver)

    async def test_read_metadata_first_and_never_pull_images(self):
        c = self.controller()
        c.clipboard, c.rsd = True, mock.Mock()
        pb = mock.AsyncMock()
        pb.get.return_value = {"pasteboard": {"items": [{"types": ["public.png"], "data": {}}]}}
        with mock.patch.object(worker, "BoundedPasteboard") as factory:
            factory.return_value.__aenter__.return_value = pb
            self.assertIsNone(await c.get_clipboard())
        pb.get.assert_awaited_once_with(data_policy=worker.POLICY_ALL_PROMISED)

    async def test_exact_readback_required_before_unicode_paste(self):
        c = self.controller()
        c.clipboard, c.rsd = True, mock.Mock()
        c.get_clipboard = mock.AsyncMock(return_value="wrong")
        c.key = mock.AsyncMock()
        with mock.patch.object(worker, "BoundedPasteboard") as factory:
            factory.return_value.__aenter__.return_value = mock.AsyncMock()
            with self.assertRaisesRegex(ValueError, "clipboard_not_confirmed"):
                await c.set_clipboard("中文🙂", paste=True)
        c.key.assert_not_called()

    async def test_xpc_frame_size_rejected_before_allocation(self):
        conn = SimpleNamespace(_recvall=mock.AsyncMock(), _receive_next_data_frame=mock.AsyncMock(),
                               _previous_frame_data=b"", connect=mock.AsyncMock())
        rsd = SimpleNamespace(start_remote_service=mock.Mock(return_value=conn))
        pb = worker.BoundedPasteboard(rsd)
        await pb.connect()
        with self.assertRaisesRegex(ValueError, "text_too_large"):
            await conn._recvall(256 * 1024 + 1)
        self.assertEqual(conn._recvall.__name__, "bounded_exact")


@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class SigningTests(unittest.TestCase):
    def response(self, content, status=200, url=None):
        response = mock.Mock(status=status, url=url or prepare.APPLE_TSS_URL)
        response.read.return_value = content
        opener = mock.MagicMock()
        opener.open.return_value.__enter__.return_value = response
        return opener, response

    def ticket(self, prefix=b"STATUS=0&MESSAGE=SUCCESS&"):
        return prefix + b"REQUEST_STRING=" + plistlib.dumps({"Cryptex1,Ticket": b"test-ticket"})

    def test_verified_system_tls_and_bounded_reply(self):
        opener, response = self.response(self.ticket())
        with mock.patch.object(prepare.urllib.request, "build_opener", return_value=opener) as build:
            self.assertEqual(prepare.sign_personalization({"test": 1}), b"test-ticket")
        context = build.call_args.args[1]._context
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, prepare.APPLE_TSS_URL)
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 25)
        response.read.assert_called_once_with(prepare.MAX_TSS_REPLY + 1)

    def test_redirect_status_failure_and_oversize_are_rejected(self):
        cases = [(self.ticket(), 200, "https://not-apple.invalid/"),
                 (self.ticket(), 302, None), (self.ticket(b"STATUS=9&MESSAGE=SUCCESS&"), 200, None),
                 (b"x" * (prepare.MAX_TSS_REPLY + 1), 200, None)]
        for body, status, url in cases:
            opener, _ = self.response(body, status, url)
            with self.subTest(status=status), mock.patch.object(prepare.urllib.request, "build_opener", return_value=opener), self.assertRaises(RuntimeError):
                prepare.sign_personalization({"test": 1})

    def test_http_redirect_handler_never_forwards_hardware_parameters(self):
        with self.assertRaisesRegex(RuntimeError, "redirect_refused"):
            prepare.NoRedirect().redirect_request(None, None, None, None, None, None)

    def test_ddi_cache_reuses_valid_files_and_stages_verified_downloads(self):
        import tempfile

        manifest_bytes = plistlib.dumps({"BuildIdentities": [{"Info": {"Variant": "Cryptex1"}}]})
        blobs = {
            "BuildManifest.plist": manifest_bytes,
            "Image.dmg": b"dmg-payload",
            "Image.dmg.trustcache": b"trustcache",
            "Image.dmg.cryptex_info": b"cryptex-info",
            "Image.dmg.root_hash": b"root-hash",
        }
        logs: list[str] = []
        stages: list[str] = []

        def open_url(req, timeout=60):
            name = req.full_url.rsplit("/", 1)[-1]
            data = blobs[name]
            resp = io.BytesIO(data)
            resp.status = 200
            resp.url = req.full_url
            return resp

        opener = SimpleNamespace(open=mock.Mock(side_effect=open_url))
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "Restore"
            with mock.patch.object(prepare.urllib.request, "build_opener", return_value=opener):
                resolved = prepare.ensure_cached_ddi(cache_dir, stages.append, logs.append)
            self.assertEqual(resolved, cache_dir)
            self.assertEqual(stages, ["downloading_ddi"])
            self.assertTrue(any("ddi_source=download" in line for line in logs))
            self.assertEqual(opener.open.call_count, 5)

            # Second call hits local cache with zero network requests.
            opener.open.reset_mock()
            logs.clear()
            with mock.patch.object(prepare.urllib.request, "build_opener", return_value=opener):
                resolved2 = prepare.ensure_cached_ddi(cache_dir, stages.append, logs.append)
            self.assertEqual(resolved2, cache_dir)
            opener.open.assert_not_called()
            self.assertEqual(logs, ["prepare ddi_source=cache files=5"])


@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class VideoWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_video_mode_depacketizes_rtp_hevc_strips_trailer_sends_rctl_and_recovers_on_gap(self):
        import struct
        from policy import _DISPLAYSERVICE_NAL_TRAILER

        vps = b"\x40\x01\x0c\x01\xff\xff"
        sps = (
            b"\x42\x01\x01\x01\x60\x00\x00\x03\x00\xb0\x00\x00\x03\x00\x00\x03\x00\x96"
            b"\xa0\x02\x80\x80"
        )
        pps = b"\x44\x01\xc1\x73\xd1\x89"
        idr = b"\x26\x01\x11\x22\x33\x44"

        def rtp_packet(seq: int, ts: int, marker: int, payload: bytes) -> bytes:
            b1 = ((marker & 1) << 7) | 100
            return struct.pack("!BBHII", 0x80, b1, seq & 0xFFFF, ts & 0xFFFFFFFF, 0x12345678) + payload

        # Packet 1: AP (type 48 -> byte0 = 48<<1 = 0x60) carrying VPS + SPS + PPS
        ap_payload = (
            b"\x60\x01"
            + len(vps).to_bytes(2, "big") + vps
            + len(sps).to_bytes(2, "big") + sps
            + len(pps).to_bytes(2, "big") + pps
        )
        # Packet 2 & 3: FU (type 49 -> 0x62) carrying IDR slice + Apple's 14-byte DisplayService trailer
        idr_with_trailer = idr + _DISPLAYSERVICE_NAL_TRAILER
        fu_start = bytes([0x62, 0x01, 0x80 | 19]) + idr_with_trailer[2:5]
        fu_end = bytes([0x62, 0x01, 0x40 | 19]) + idr_with_trailer[5:]
        # Packet 5 (seq=5 skips seq=4 -> RTP gap!): triggers PLI and drops corrupt AU
        corrupt_delta = b"\x02\x01\x99\x88"

        packets = [
            rtp_packet(1, 24000, 0, ap_payload),
            rtp_packet(2, 24000, 0, fu_start),
            rtp_packet(3, 24000, 1, fu_end),
            rtp_packet(5, 24400, 1, corrupt_delta),
        ]
        sent_udp: list[bytes] = []

        class FakeUdp:
            def __init__(self):
                self._items = list(packets)

            async def recv(self):
                if self._items:
                    return self._items.pop(0)
                await asyncio.sleep(3600)

            async def sendto(self, data, _ip, _port):
                sent_udp.append(data)

            def close(self):
                pass

        configs: list[bytes] = []
        frames: list[tuple[int, bytes, bool]] = []
        sink = SimpleNamespace(
            needs_key=True,
            queue_drops=0,
            closed=False,
            send_config=lambda cfg: configs.append(cfg),
            send_frame=lambda pts, data, key: (frames.append((pts, data, key)), True)[1],
        )
        rsd = SimpleNamespace(service=SimpleNamespace(address=("fd00::1", 58783)))
        logs: list[str] = []
        aux = worker.AuxiliaryMedia(rsd, 1, video_sink=sink, log_cb=logs.append)
        aux.cfg = {"SourcePort": 5000, "RemoteSSRC": 0x11112222, "LocalSSRC": 0x33334444}
        aux.receiver = FakeUdp()

        task = asyncio.create_task(aux.drain())
        for _ in range(40):
            if aux.total_plis >= 1:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

        self.assertEqual(len(configs), 1)
        self.assertEqual(configs[0], b"\x00\x00\x00\x01" + vps + b"\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01" + pps)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0], (0, b"\x00\x00\x00\x01" + idr, True))
        # Verify per-frame RCTL receipt (PT=204 / 0xCC) AND recovery PLI (PT=206 / 0xCE) were sent!
        pts_sent = [pkt[1] for pkt in sent_udp]
        self.assertIn(0xCC, pts_sent)
        self.assertIn(0xCE, pts_sent)
        self.assertTrue(any("codec=hev1.1.6.L150.B0" in line for line in logs))

    async def test_cross_platform_stdin_reader_handles_requests_and_eof(self):
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()
        q: asyncio.Queue[dict] = asyncio.Queue(maxsize=8)
        stream = io.BytesIO(
            b'{"id": 1, "op": "input", "event": {"type": "key", "key": "home"}}\n'
            b'{"id": 2, "op": "close"}\n'
        )
        worker._start_stdin_reader(loop, q, stop, stdin_stream=stream)
        await asyncio.wait_for(stop.wait(), 2.0)
        item = q.get_nowait()
        self.assertEqual(item["id"], 1)
        self.assertEqual(item["op"], "input")
        self.assertTrue(q.empty())

    async def test_resolve_usb_serial_matches_uppercase_usbmux_from_lowercased_wpd_and_blocks_pre_ios_27(self):
        from policy import hevc_codec_string_from_sps

        # Verify P2-1 fix: profile_space=1 maps to 'A', not 'B'.
        sps_space_a = (
            b"\x42\x01\x01"
            + bytes([0x41, 0x60, 0x00, 0x00, 0x00, 0xB0, 0x00, 0x00, 0x00, 0x00, 0x00, 150])
            + b"\xa0\x02\x80\x80"
        )
        self.assertEqual(hevc_codec_string_from_sps(sps_space_a), "hev1.A1.6.L150.B0")

        # Verify P0-1 & P0-3 fix: lowercased unhyphenated serial matches uppercase hyphenated usbmux serial,
        # and iOS 18.2 is rejected BEFORE DDI download or tunnel establishment.
        fake_usb_dev = SimpleNamespace(serial="00008130-001A2B3C4D5E6F70", connection_type="USB")
        fake_lockdown = SimpleNamespace(
            paired=True,
            product_version="18.2",
            all_values={"ProductVersion": "18.2"},
            get_developer_mode_status=mock.AsyncMock(return_value=True),
            close=mock.AsyncMock(),
        )
        logs: list[str] = []
        with mock.patch("pymobiledevice3.usbmux.select_devices_by_connection_type", new=mock.AsyncMock(return_value=[fake_usb_dev])), \
             mock.patch("pymobiledevice3.lockdown.create_using_usbmux", new=mock.AsyncMock(return_value=fake_lockdown)) as create_ld, \
             mock.patch.object(prepare, "ensure_cached_ddi") as ddi_dl:
            resolved = await prepare.resolve_usb_serial("00008130001a2b3c4d5e6f70")
            self.assertEqual(resolved, "00008130-001A2B3C4D5E6F70")

            with self.assertRaises(prepare.UnsupportedIOSVersionError) as ctx:
                await prepare.prepare(
                    "00008130001a2b3c4d5e6f70",
                    Path("/nonexistent/ddi"),
                    allow_download=True,
                    log_cb=logs.append,
                )
            self.assertEqual(ctx.exception.ios_version, "18.2")
            create_ld.assert_awaited_once_with(
                serial="00008130-001A2B3C4D5E6F70",
                connection_type="USB",
                autopair=False,
            )
            ddi_dl.assert_not_called()
            self.assertTrue(any("result=unsupported_ios ios=18.2" in line for line in logs))

    async def test_windows_checks_trust_and_developer_mode_before_tunnel_or_preparation(self):
        for paired, reason in ((False, "not_paired"), (True, "developer_mode_required")):
            client = SimpleNamespace(
                product_version="27.0", paired=paired, close=mock.AsyncMock(),
                get_developer_mode_status=mock.AsyncMock(return_value=False),
            )
            with self.subTest(paired=paired), mock.patch.object(prepare.sys, "platform", "win32"), \
                    mock.patch.object(prepare, "resolve_usb_serial", return_value="selected"), \
                    mock.patch("pymobiledevice3.lockdown.create_using_usbmux", return_value=client) as connect, \
                    mock.patch.object(prepare, "open_usb_rsd_tunnel") as tunnel, \
                    mock.patch.object(prepare, "prepare") as prepare_ddi:
                with self.assertRaisesRegex(RuntimeError, reason):
                    await worker.Controller("selected", log_cb=lambda _: None).connect()
                connect.assert_awaited_once_with(serial="selected", connection_type="USB", autopair=False)
                self.assertEqual(client.get_developer_mode_status.await_count, int(paired))
                client.close.assert_awaited_once()
                tunnel.assert_not_called()
                prepare_ddi.assert_not_called()

    async def test_connect_classifies_missing_services_without_extra_tunnel(self):
        class Tunnel:
            async def __aenter__(self):
                return SimpleNamespace(
                    product_version="27.3",
                    peer_info={"Services": {"com.apple.internal.devicecompute.CoreDeviceProxy": {}}},
                )

            async def __aexit__(self, *exc_info):
                return False

        cases = (
            (False, False, "developer_mode_required", "devmode=false", "ddi_installed=unknown"),
            (True, False, "developer_image_required", "devmode=true", "ddi_installed=false"),
            (True, True, "ddi_installed_services_unavailable", "devmode=true", "ddi_installed=true"),
            (None, None, "developer_image_required", "devmode=unknown", "ddi_installed=unknown"),
        )
        for dev_mode, ddi_installed, expected, dev_log, ddi_log in cases:
            logs: list[str] = []
            errors = [RuntimeError("probe_unavailable")] if dev_mode is None else None
            with self.subTest(expected=expected, dev_mode=dev_mode), \
                    mock.patch.object(worker.sys, "platform", "darwin"), \
                    mock.patch.object(prepare, "check_usb_lockdown", new=mock.AsyncMock(return_value=("selected", "27.3"))), \
                    mock.patch.object(prepare, "open_usb_rsd_tunnel", return_value=Tunnel()), \
                    mock.patch.object(prepare, "read_developer_mode",
                                      new=(mock.AsyncMock(side_effect=errors) if errors is not None
                                           else mock.AsyncMock(return_value=dev_mode))), \
                    mock.patch.object(prepare, "has_installed_ddi_cryptex",
                                      new=mock.AsyncMock(return_value=ddi_installed)) as probe_ddi:
                controller = worker.Controller("selected", log_cb=logs.append)
                with self.assertRaisesRegex(ValueError, expected):
                    await controller.connect()
                await controller.close()
                self.assertTrue(any("services_missing=display,hid " + dev_log + " " + ddi_log in line for line in logs), logs)
                self.assertNotIn("selected", "\n".join(logs))
                if dev_mode is False:
                    probe_ddi.assert_not_awaited()
                else:
                    probe_ddi.assert_awaited_once()

    async def test_developer_mode_and_ddi_probes(self):
        from pymobiledevice3.services import cryptexd
        lockdown = SimpleNamespace(get_developer_mode_status=mock.AsyncMock(return_value=True),
                                   close=mock.AsyncMock())
        with mock.patch("pymobiledevice3.lockdown.create_using_usbmux", new=mock.AsyncMock(return_value=lockdown)) as create:
            self.assertTrue(await prepare.read_developer_mode("selected"))
        create.assert_awaited_once_with(serial="selected", connection_type="USB", autopair=False)
        lockdown.close.assert_awaited_once()

        with mock.patch.object(cryptexd, "CryptexdService") as service:
            service.return_value.copy_installed = mock.AsyncMock(
                return_value=[SimpleNamespace(identifier=cryptexd.DDI_CRYPTEX_IDENTIFIER)]
            )
            self.assertTrue(await prepare.has_installed_ddi_cryptex(object()))
            service.return_value.copy_installed = mock.AsyncMock(return_value=[])
            self.assertFalse(await prepare.has_installed_ddi_cryptex(object()))
            service.return_value.copy_installed = mock.AsyncMock(side_effect=RuntimeError("unavailable"))
            self.assertIsNone(await prepare.has_installed_ddi_cryptex(object()))

    async def test_resolve_usb_serial_waits_for_transient_usb_reenumeration(self):
        # 投屏采集启动时 iOS 会短暂重枚举 USB；helper 首次查不到不能直接失败。
        usb = mock.AsyncMock(side_effect=[
            [],
            [SimpleNamespace(serial="00008130-001A2B3C4D5E6F70", connection_type="USB")],
        ])
        logs: list[str] = []
        with mock.patch("pymobiledevice3.usbmux.select_devices_by_connection_type", new=usb), \
             mock.patch.object(prepare.asyncio, "sleep", new=mock.AsyncMock()):
            resolved = await prepare.resolve_usb_serial(
                "00008130001a2b3c4d5e6f70", log_cb=logs.append
            )
        self.assertEqual(resolved, "00008130-001A2B3C4D5E6F70")
        self.assertEqual(usb.await_count, 2)
        self.assertTrue(any("usb_waiting" in line for line in logs))
        self.assertTrue(any("usb_recovered attempts=2" in line for line in logs))

    async def test_resolve_usb_serial_reports_not_found_after_wait_window(self):
        usb = mock.AsyncMock(return_value=[])
        clock = [0.0]

        def monotonic() -> float:
            clock[0] += prepare.USB_DISCOVERY_WAIT_SECONDS
            return clock[0]

        sleep = mock.AsyncMock()
        with mock.patch("pymobiledevice3.usbmux.select_devices_by_connection_type", new=usb), \
             mock.patch.object(prepare, "time", SimpleNamespace(monotonic=monotonic)), \
             mock.patch.object(prepare.asyncio, "sleep", new=sleep):
            with self.assertRaisesRegex(RuntimeError, "usb_device_not_found"):
                await prepare.resolve_usb_serial("00008130001a2b3c4d5e6f70")
        self.assertEqual(usb.await_count, 1)
        sleep.assert_not_awaited()



@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class WorkerNoAuxConnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_no_aux_skips_media_stream_but_keeps_hid_clipboard_and_capture_caps(self):
        services = {
            worker.DisplayService.SERVICE_NAME: {},
            worker.UniversalHIDServiceService.SERVICE_NAME: {},
            worker.ScreenCaptureService.SERVICE_NAME: {},
            worker.PasteboardService.SERVICE_NAME: {},
        }
        fake_rsd = SimpleNamespace(product_version="27.3", peer_info={"Services": services})
        hid_obj = SimpleNamespace(
            send_keyboard=mock.AsyncMock(),
            list_connected_services=mock.AsyncMock(return_value={"connectedServices": [
                {"_ServiceID": 257, "PrimaryUsagePage": 13, "PrimaryUsage": 4},
            ]}),
            create_keyboard_service=mock.AsyncMock(return_value=0x70000001),
        )
        emitted = []

        @contextlib.asynccontextmanager
        async def fake_tunnel(serial):
            yield fake_rsd

        @contextlib.asynccontextmanager
        async def fake_hid_cm(rsd):
            yield hid_obj

        @contextlib.asynccontextmanager
        async def fake_info_cm(rsd):
            yield SimpleNamespace(get_display_info=mock.AsyncMock(return_value={
                "displays": [{"displayId": 1, "active": True, "uniqueId": "u1", "currentOrientation": "rot0"}],
            }))

        aux_cls = mock.Mock(side_effect=AssertionError("AuxiliaryMedia must not be created in no_aux mode"))
        with mock.patch("prepare.check_usb_lockdown", new=mock.AsyncMock(return_value=("SER-1", "27.3"))), \
             mock.patch("prepare.open_usb_rsd_tunnel", new=fake_tunnel), \
             mock.patch.object(worker, "UniversalHIDServiceService") as hid_cls, \
             mock.patch.object(worker, "DeviceInfoService", new=fake_info_cm), \
             mock.patch.object(worker, "AuxiliaryMedia", aux_cls), \
             mock.patch.object(worker, "emit", side_effect=emitted.append):
            hid_cls.return_value = fake_hid_cm(None)
            # UniversalHIDServiceService.SERVICE_NAME 仍在模块级 SERVICES 常量中；
            # 这里保留真实名字供 services 查询。
            hid_cls.SERVICE_NAME = services and list(worker.SERVICES)[1]
            # fake_hid_cm 的实例即 async CM
            c = worker.Controller("unit-test-no-aux", log_cb=lambda m: None)
            try:
                # UniversalHIDServiceService(rsd) 会被当作 async CM 传给 enter_async_context，
                # 直接让 hid_cls 的每次调用返回独立 fake CM。
                def make_hid(rsd):
                    return fake_hid_cm(None)
                hid_cls.side_effect = make_hid
                await c.connect(no_aux=True)
                self.assertIs(c.aux, None)
                self.assertTrue(c.ready)
                self.assertTrue(c.clipboard)
                self.assertTrue(c.mcp_capture_supported)
                # 连接阶段不再注册键盘（否则 iOS 立即把手机当成接了硬件键盘并隐藏软键盘）。
                hid_obj.create_keyboard_service.assert_not_awaited()
                self.assertFalse(hasattr(c, "keyboard_id"))
                self.assertEqual(c.mcp_display_identity, (1, "u1"))
                self.assertTrue(any(e.get("phase") == "connected" and e.get("ready") is True and e.get("clipboard") is True for e in emitted))
                # 真正按键时才另开一条临时 HID 连接注册键盘，用完即关。
                connect_calls = hid_cls.call_count
                with mock.patch.object(worker.asyncio, "sleep", new=mock.AsyncMock()):
                    await c.key((0xE3, 0x19))
                self.assertEqual(hid_cls.call_count, connect_calls + 1)
                hid_obj.create_keyboard_service.assert_awaited_once()
                self.assertIn("product", hid_obj.create_keyboard_service.await_args.kwargs)
                self.assertEqual(hid_obj.send_keyboard.call_args_list,
                                 [mock.call(0x70000001, (0xE3,)), mock.call(0x70000001, (0xE3, 0x19)),
                                  mock.call(0x70000001, (0xE3,)), mock.call(0x70000001, ())])
            finally:
                await c.close()

    async def test_connect_default_still_opens_aux_media_stream(self):
        # 默认 no_aux=False 的投屏/镜像控制路径保持原有 aux 打开行为。
        import inspect as pyinspect
        sig = pyinspect.signature(worker.Controller.connect)
        self.assertIn("no_aux", sig.parameters)
        self.assertIs(sig.parameters["no_aux"].default, False)


@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class WorkerF3ScreenshotTests(unittest.IsolatedAsyncioTestCase):
    UID = "uid-1"

    @staticmethod
    def _png(width=1206, height=2622):
        return (
            b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"
            + width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00" + b"\x00" * 20
        )

    def _controller(self, display_extra=None, shot_reply=None, supported=True):
        c = worker.Controller("unit-test-selected-phone")
        c.rsd = SimpleNamespace()
        c.mcp_capture_supported = supported
        display = {
            "displayId": 1, "uniqueId": self.UID,
            "currentOrientation": "rot0", "backlightState": "on",
        }
        if display_extra:
            display.update(display_extra)
        c.mcp_display_identity = (display["displayId"], display["uniqueId"])
        calls = []
        png = self._png(display.get("_w", 1206), display.get("_h", 2622)) if display_extra is None or "displayUniqueID" not in display_extra else None
        if shot_reply is None:
            shot_reply = {"displayUniqueID": self.UID, "image": png if png is not None else self._png()}

        @contextlib.asynccontextmanager
        async def fake_remote(service, timeout):
            if service == "info":
                yield SimpleNamespace(get_display_info=mock.AsyncMock(return_value={"displays": [display]}))
            elif service == "shot":
                calls.append("shot")
                if isinstance(shot_reply, BaseException):
                    raise shot_reply
                yield SimpleNamespace(capture_screenshot=mock.AsyncMock(return_value=shot_reply))
            else:
                raise AssertionError(f"unexpected service {service!r}")

        return c, calls, fake_remote

    def _patches(self, fake_remote):
        return [
            mock.patch.object(worker, "_mcp_remote_service", new=fake_remote),
            mock.patch.object(worker, "DeviceInfoService", new=lambda rsd: "info"),
            mock.patch.object(worker, "ScreenCaptureService", new=lambda rsd: "shot"),
        ]

    async def test_screenshot_capture_portrait_writes_bounded_png(self):
        c, calls, fake_remote = self._controller()
        patches = self._patches(fake_remote)
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            for p in patches:
                p.start()
            try:
                target = str(Path(directory) / "capture.png")
                result = await c.screenshot_capture(target)
                written = Path(target).read_bytes()
                mode = Path(target).stat().st_mode & 0o777
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertEqual(calls, ["shot"])
        self.assertEqual(result["width"], 1206)
        self.assertEqual(result["height"], 2622)
        self.assertEqual(result["size"], len(written))
        self.assertTrue(written.startswith(b"\x89PNG\r\n\x1a\n"))
        if sys.platform != "win32":
            self.assertEqual(mode, 0o600)

    async def test_f3_screenshot_allows_landscape_while_mcp_still_requires_portrait(self):
        c, calls, fake_remote = self._controller({"currentOrientation": "rot90"})
        patches = self._patches(fake_remote)
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            for p in patches:
                p.start()
            try:
                target = str(Path(directory) / "capture.png")
                result = await c.screenshot_capture(target)
                self.assertEqual(result["width"], 1206)
                # MCP 的 mcp_display 方向限制保持不变：横屏仍拒绝 MCP 坐标类截图。
                with self.assertRaisesRegex(ValueError, "orientation_unavailable"):
                    await c.mcp_screenshot(str(Path(directory) / "capture.png"))
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertEqual(result["height"], 2622)

    async def test_screenshot_capture_rejects_backlight_off_without_calling_capture(self):
        c, calls, fake_remote = self._controller({"backlightState": "off"})
        patches = self._patches(fake_remote)
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            for p in patches:
                p.start()
            try:
                with self.assertRaisesRegex(ValueError, "backlight_off"):
                    await c.screenshot_capture(str(Path(directory) / "capture.png"))
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertEqual(calls, [])

    async def test_screenshot_capture_rejects_bad_payload_and_disabled_service(self):
        with self.assertRaisesRegex(ValueError, "invalid_image"):
            c, calls, fake_remote = self._controller(shot_reply={"displayUniqueID": "other", "image": self._png()})
            patches = self._patches(fake_remote)
            for p in patches: p.start()
            try:
                await c.screenshot_capture(str(Path(os.getcwd()) / "capture.png"))
            finally:
                for p in reversed(patches): p.stop()

        with self.assertRaisesRegex(ValueError, "invalid_image"):
            c, calls, fake_remote = self._controller(shot_reply={"displayUniqueID": self.UID, "image": b"not-a-png"})
            patches = self._patches(fake_remote)
            for p in patches: p.start()
            try:
                await c.screenshot_capture(str(Path(os.getcwd()) / "capture.png"))
            finally:
                for p in reversed(patches): p.stop()

        c, calls, fake_remote = self._controller(supported=False)
        with self.assertRaisesRegex(ValueError, "ios_capture_unavailable"):
            await c.screenshot_capture(str(Path(os.getcwd()) / "capture.png"))
        self.assertFalse(c.session_broken)

    async def test_screenshot_capture_marks_session_broken_only_for_service_failures(self):
        import tempfile

        c_off, _, fake_off = self._controller({"backlightState": "off"})
        patches = self._patches(fake_off)
        with tempfile.TemporaryDirectory() as directory:
            for p in patches:
                p.start()
            try:
                with self.assertRaisesRegex(ValueError, "backlight_off"):
                    await c_off.screenshot_capture(str(Path(directory) / "capture.png"))
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertFalse(c_off.session_broken)

        @contextlib.asynccontextmanager
        async def info_oserror(service, timeout):
            if service == "info":
                raise OSError("broken pipe")
            yield SimpleNamespace(capture_screenshot=mock.AsyncMock())

        @contextlib.asynccontextmanager
        async def info_timeout(service, timeout):
            if service == "info":
                raise TimeoutError()
            yield SimpleNamespace(capture_screenshot=mock.AsyncMock())

        for label, remote_fn, expected in (
            ("info_oserror", info_oserror, "ios_capture_unavailable"),
            ("info_timeout", info_timeout, "timeout"),
        ):
            with self.subTest(case=label):
                c, _, _ = self._controller()
                patches = self._patches(remote_fn)
                with tempfile.TemporaryDirectory() as directory:
                    for p in patches:
                        p.start()
                    try:
                        with self.assertRaisesRegex(ValueError, expected):
                            await c.screenshot_capture(str(Path(directory) / "capture.png"))
                    finally:
                        for p in reversed(patches):
                            p.stop()
                self.assertTrue(c.session_broken)

        for label, exc, expected in (
            ("shot_oserror", OSError("reset"), "ios_capture_unavailable"),
            ("shot_timeout", TimeoutError(), "timeout"),
        ):
            with self.subTest(case=label):
                c, _, fake_remote = self._controller(shot_reply=exc)
                patches = self._patches(fake_remote)
                with tempfile.TemporaryDirectory() as directory:
                    for p in patches:
                        p.start()
                    try:
                        with self.assertRaisesRegex(ValueError, expected):
                            await c.screenshot_capture(str(Path(directory) / "capture.png"))
                    finally:
                        for p in reversed(patches):
                            p.stop()
                self.assertTrue(c.session_broken)

    async def test_screenshot_capture_choose_display_error_keeps_session_healthy(self):
        import tempfile

        c, _, fake_remote = self._controller()
        patches = [
            *self._patches(fake_remote),
            mock.patch.object(worker, "choose_display", side_effect=ValueError("ambiguous_display")),
        ]
        with tempfile.TemporaryDirectory() as directory:
            for p in patches:
                p.start()
            try:
                with self.assertRaisesRegex(ValueError, "ios_capture_unavailable"):
                    await c.screenshot_capture(str(Path(directory) / "capture.png"))
            finally:
                for p in reversed(patches):
                    p.stop()
        self.assertFalse(c.session_broken)

    async def test_mcp_display_and_screenshot_mark_session_broken_on_transport_error(self):
        import tempfile

        @contextlib.asynccontextmanager
        async def info_oserror(service, timeout):
            if service == "info":
                raise OSError("reset")
            yield SimpleNamespace(capture_screenshot=mock.AsyncMock())

        c1, _, _ = self._controller()
        patches = self._patches(info_oserror)
        for p in patches:
            p.start()
        try:
            with self.assertRaisesRegex(ValueError, "orientation_unavailable"):
                await c1.mcp_display()
        finally:
            for p in reversed(patches):
                p.stop()
        self.assertTrue(c1.session_broken)

        c2, _, fake_remote = self._controller(shot_reply=OSError("reset"))
        patches2 = self._patches(fake_remote)
        with tempfile.TemporaryDirectory() as directory:
            for p in patches2:
                p.start()
            try:
                with self.assertRaisesRegex(ValueError, "ios_capture_unavailable"):
                    await c2.mcp_screenshot(str(Path(directory) / "capture.png"))
            finally:
                for p in reversed(patches2):
                    p.stop()
        self.assertTrue(c2.session_broken)

    async def test_serve_no_aux_retires_and_exits_on_stream_closed_error(self):
        from pymobiledevice3.exceptions import StreamClosedError

        emitted = []
        fake_ctrl = SimpleNamespace(
            aux=None,
            session_broken=False,
            input_errors=0,
            connect=mock.AsyncMock(return_value=None),
            close=mock.AsyncMock(return_value=None),
            set_clipboard=mock.AsyncMock(side_effect=StreamClosedError()),
        )

        def fake_stdin_reader(loop, queue, stop, stdin_stream=None):
            loop.call_soon(queue.put_nowait, {"id": 42, "op": "clipboard_set", "text": "hi", "paste": False})
            return None

        with (
            mock.patch.object(worker.sys, "argv", ["worker.py", "--no-aux"]),
            mock.patch.object(worker, "Controller", return_value=fake_ctrl),
            mock.patch.object(worker, "_install_stop_signals"),
            mock.patch.object(worker, "_start_stdin_reader", side_effect=fake_stdin_reader),
            mock.patch.object(worker, "emit", side_effect=emitted.append),
            mock.patch.object(worker, "emit_log"),
        ):
            await asyncio.wait_for(worker.serve(), timeout=2.0)

        replies = [item for item in emitted if item.get("id") == 42]
        self.assertEqual(len(replies), 1)
        self.assertFalse(replies[0]["ok"])
        self.assertTrue(replies[0]["retire"])
        self.assertEqual(replies[0]["code"], "StreamClosedError")
        fake_ctrl.close.assert_awaited()


class ScreenshotFileFlagTests(unittest.TestCase):
    @staticmethod
    def controller_with_png(png: bytes, *, mode: int = 0o600, reported_size: int | None = None):
        controller = coredevice_control.IOSCoreDeviceController.__new__(
            coredevice_control.IOSCoreDeviceController
        )

        def request(_op, *, timeout=4, **values):
            target = Path(values["target"])
            target.write_bytes(png)
            os.chmod(target, mode)
            return {"size": len(png) if reported_size is None else reported_size}

        controller._request = mock.Mock(side_effect=request)
        return controller

    def test_coredevice_screenshot_reads_regular_file_and_size(self):
        png = b"x" * 33
        controller = self.controller_with_png(png)
        self.assertEqual(controller.mcp_screenshot(), png)
        with self.assertRaisesRegex(coredevice_control.CoreDeviceMcpError, "invalid_image"):
            self.controller_with_png(png, reported_size=34).mcp_screenshot()

    def test_coredevice_screenshot_rejects_posix_group_bits_but_not_windows(self):
        png = b"x" * 33
        with self.assertRaisesRegex(coredevice_control.CoreDeviceMcpError, "invalid_image"):
            self.controller_with_png(png, mode=0o644).mcp_screenshot()
        with mock.patch.object(coredevice_control.sys, "platform", "win32"):
            self.assertEqual(self.controller_with_png(png, mode=0o644).mcp_screenshot(), png)

    def test_bridge_screenshot_capture_validates_and_forwards(self):
        png = (
            b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"
            + (1206).to_bytes(4, "big") + (2622).to_bytes(4, "big") + b"\x00" * 20
        )
        controller = self.controller_with_png(png)
        self.assertEqual(controller.screenshot_capture(), png)
        op, kwargs = controller._request.call_args.args[0], controller._request.call_args.kwargs
        self.assertEqual(op, "screenshot_capture")
        self.assertEqual(kwargs["timeout"], 10)
        self.assertEqual(Path(kwargs["target"]).name, "capture.png")
        with self.assertRaisesRegex(coredevice_control.CoreDeviceMcpError, "invalid_image"):
            self.controller_with_png(b"\x89PNG\r\n\x1a\n" + b"x" * 10).screenshot_capture()
        with self.assertRaisesRegex(coredevice_control.CoreDeviceMcpError, "invalid_image"):
            self.controller_with_png(png, mode=0o644).screenshot_capture()
        self.assertIn("点亮 iPhone 屏幕", coredevice_control.error_message_for_code("backlight_off"))
        self.assertIn("开发者镜像", coredevice_control.error_message_for_code("ios_capture_unavailable"))

    def test_coredevice_screenshot_flags_survive_missing_windows_flags(self):
        fake_os = SimpleNamespace(O_RDONLY=os.O_RDONLY)
        with mock.patch.object(coredevice_control, "os", fake_os):
            self.assertEqual(coredevice_control._screenshot_open_flags(), os.O_RDONLY)
        self.assertTrue(coredevice_control._screenshot_mode_ok(0o100644, platform="win32"))
        self.assertFalse(coredevice_control._screenshot_mode_ok(0o100644, platform="darwin"))
        self.assertTrue(coredevice_control._screenshot_mode_ok(0o100600, platform="darwin"))

    def test_request_retire_flag_marks_state_not_ready(self):
        import json
        import threading

        controller = coredevice_control.IOSCoreDeviceController.__new__(
            coredevice_control.IOSCoreDeviceController
        )
        controller._write_lock = threading.Lock()
        controller._lock = threading.Lock()
        controller._closed = False
        controller._next_id = 0
        controller._pending = {}
        controller._state = {
            "ready": True,
            "phase": "connected",
            "textInput": True,
            "clipboard": True,
            "nativeScroll": True,
        }
        controller._emit_log = mock.Mock()

        class FakeStdin:
            def write(self, payload: bytes) -> int:
                req = json.loads(payload.decode("utf-8"))
                event, response = controller._pending[req["id"]]
                response.update({"id": req["id"], "ok": False, "code": "ios_capture_unavailable", "retire": True})
                event.set()
                return len(payload)

            def close(self) -> None:
                pass

        controller._process = SimpleNamespace(stdin=FakeStdin())
        with self.assertRaises(coredevice_control.CoreDeviceMcpError) as ctx:
            controller._request("screenshot_capture", timeout=2, target="/tmp/capture.png")
        self.assertEqual(ctx.exception.code, "ios_capture_unavailable")
        self.assertFalse(controller._state["ready"])
        self.assertEqual(controller._state["phase"], "error")
        self.assertEqual(controller._last_error_code, "ios_capture_unavailable")
        self.assertIn("开发者镜像", controller._state["message"])
        self.assertFalse(controller._state["clipboard"])
        self.assertIn("超时", coredevice_control.error_message_for_code("timeout"))

        # closed=True 时直接抛 not_ready，保持 phase="stopped" 不变。
        controller._closed = True
        controller._state.update(ready=False, phase="stopped", message="iPhone USB 控制已停止。")
        with self.assertRaises(coredevice_control.MirrorControlError):
            controller._request("screenshot_capture", timeout=2, target="/tmp/capture.png")
        self.assertEqual(controller._state["phase"], "stopped")

        # 模拟 close() 在 event.wait() 返回前将 _closed 置为 True 的竞态。
        controller._closed = False
        controller._state.update(ready=True, phase="connected", message="iPhone USB 控制已连接。")

        class ClosingFakeStdin:
            def write(self, payload: bytes) -> int:
                req = json.loads(payload.decode("utf-8"))
                event, response = controller._pending[req["id"]]
                controller._closed = True
                controller._state.update(ready=False, phase="stopped", message="iPhone USB 控制已停止。")
                response.update({"id": req["id"], "ok": False, "code": "ios_capture_unavailable", "retire": True})
                event.set()
                return len(payload)

            def close(self) -> None:
                pass

        controller._process = SimpleNamespace(stdin=ClosingFakeStdin())
        with self.assertRaises(coredevice_control.CoreDeviceMcpError):
            controller._request("screenshot_capture", timeout=2, target="/tmp/capture.png")
        self.assertEqual(controller._state["phase"], "stopped")

    def test_request_backlight_off_raises_mcp_error_without_retiring(self):
        import json
        import threading

        controller = coredevice_control.IOSCoreDeviceController.__new__(
            coredevice_control.IOSCoreDeviceController
        )
        controller._write_lock = threading.Lock()
        controller._lock = threading.Lock()
        controller._closed = False
        controller._next_id = 0
        controller._pending = {}
        controller._state = {
            "ready": True,
            "phase": "connected",
            "textInput": True,
            "clipboard": True,
            "nativeScroll": True,
        }
        controller._emit_log = mock.Mock()

        class FakeStdin:
            def write(self, payload: bytes) -> int:
                req = json.loads(payload.decode("utf-8"))
                event, response = controller._pending[req["id"]]
                response.update({"id": req["id"], "ok": False, "code": "backlight_off"})
                event.set()
                return len(payload)

            def close(self) -> None:
                pass

        controller._process = SimpleNamespace(stdin=FakeStdin())
        with self.assertRaises(coredevice_control.CoreDeviceMcpError) as ctx:
            controller._request("screenshot_capture", timeout=2, target="/tmp/capture.png")
        self.assertEqual(ctx.exception.code, "backlight_off")
        self.assertTrue(controller._state["ready"])
        self.assertEqual(controller._state["phase"], "connected")


@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class WorkerScreenshotFileFlagTests(unittest.TestCase):
    def test_worker_screenshot_flags_survive_missing_windows_o_nofollow(self):
        fake_os = SimpleNamespace(
            O_WRONLY=os.O_WRONLY, O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL,
        )
        with mock.patch.object(worker, "os", fake_os):
            self.assertEqual(
                worker._screenshot_open_flags(),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            )


@unittest.skipUnless(AVAILABLE, "optional CoreDevice SDK runtime not staged")
class WorkerAudioTransportTests(unittest.TestCase):
    @staticmethod
    def rtp(payload=b"AU", *, seq=7, ts=480, pt=101, cc=0, extension=None):
        first = 0x80 | cc
        if extension is not None:
            first |= 0x10
        header = struct.pack("!BBHII", first, pt, seq, ts, 0x01020304)
        if cc:
            header += b"\x00" * (4 * cc)
        if extension is not None:
            words = len(extension) // 4
            header += struct.pack("!HH", 0xBEDE, words) + extension
        return header + payload

    def test_parse_audio_rtp_strips_csrc_and_extension(self):
        payload, seq, ts = worker.parse_audio_rtp(self.rtp(b"AU", cc=2, extension=b"\x01\x02\x03\x04"))
        self.assertEqual(payload, b"AU")
        self.assertEqual((seq, ts), (7, 480))

    def test_parse_audio_rtp_ignores_rtcp_and_other_payload_types(self):
        self.assertIsNone(worker.parse_audio_rtp(self.rtp(pt=200)))
        self.assertIsNone(worker.parse_audio_rtp(self.rtp(pt=96)))
        self.assertIsNone(worker.parse_audio_rtp(b"short"))
        self.assertIsNone(worker.parse_audio_rtp(self.rtp(b"")))

    def test_audio_flag_and_packet_layout(self):
        self.assertFalse(worker.AUDIO_FLAG & (worker.CONFIG_FLAG | worker.KEY_FLAG))
        sink = worker.VideoPacketSink(1234, "a" * 32)
        self.assertTrue(sink.send_audio(1234, b"AU"))
        packet = sink._audio_queue.get_nowait()
        flags, size = struct.unpack(">QI", packet[:12])
        self.assertTrue(flags & worker.AUDIO_FLAG)
        self.assertEqual(flags & worker.AUDIO_PTS_MASK, 1234)
        self.assertEqual((size, packet[12:]), (2, b"AU"))
        self.assertEqual(sink.audio_packets, 1)
        self.assertEqual(sink.audio_bytes, 2)

    def test_infer_audio_samples_from_rtp_deltas(self):
        self.assertEqual(worker.infer_audio_samples([480]), 480)
        self.assertEqual(worker.infer_audio_samples([512]), 512)
        self.assertEqual(worker.infer_audio_samples([960]), 480)
        self.assertEqual(worker.infer_audio_samples([1024]), 512)
        self.assertIsNone(worker.infer_audio_samples([7680]))
        self.assertIsNone(worker.infer_audio_samples([0]))

    def test_audio_config_packet_uses_dedicated_flag(self):
        sink = worker.VideoPacketSink(1234, "a" * 32)
        self.assertTrue(sink.send_audio_config(512))
        packet = sink._audio_queue.get_nowait()
        flags, size = struct.unpack(">QI", packet[:12])
        self.assertEqual(flags, worker.AUDIO_CONFIG_FLAG)
        self.assertEqual((size, packet[12:]), (11, b"samples=512"))
        self.assertEqual(sink.audio_config_sent, 1)
        self.assertEqual(sink.audio_packets, 0)
        self.assertFalse(sink.send_audio_config(441))

    def test_forward_audio_waits_for_frame_length_then_flushes(self):
        class FakeSink:
            def __init__(self):
                self.configs = []
                self.aus = []

            def send_audio_config(self, samples):
                self.configs.append(samples)
                return True

            def send_audio(self, pts, au):
                self.aus.append((pts, au))
                return True

        for delta, expected in ((10000, 480), (10666, 512)):
            with self.subTest(delta=delta):
                aux = worker.AuxiliaryMedia.__new__(worker.AuxiliaryMedia)
                aux.video_sink = FakeSink()
                aux.audio_samples_per_frame = None
                aux.audio_pending = []
                aux.audio_au_count = 0
                aux.audio_window_aus = 0
                aux.log = lambda *args: None
                aux._forward_audio(0, b"A")
                self.assertEqual(aux.video_sink.aus, [])
                aux._forward_audio(delta, b"B")
                self.assertEqual(aux.video_sink.configs, [expected])
                self.assertEqual(
                    [au for _pts, au in aux.video_sink.aus], [b"A", b"B"]
                )

    def test_audio_error_packet_uses_dedicated_flag(self):
        self.assertFalse(worker.AUDIO_ERROR_FLAG & (worker.CONFIG_FLAG | worker.KEY_FLAG | worker.AUDIO_FLAG))
        sink = worker.VideoPacketSink(1234, "a" * 32)
        sink.send_audio_error("usb_disconnected")
        packet = sink._audio_queue.get_nowait()
        flags, size = struct.unpack(">QI", packet[:12])
        self.assertEqual(flags, worker.AUDIO_ERROR_FLAG)
        self.assertEqual(packet[12:], b"usb_disconnected")
        self.assertEqual(size, len(b"usb_disconnected"))

    def test_audio_rtcp_rr_uses_audio_ssrcs_and_highest_seq(self):
        aux = worker.AuxiliaryMedia.__new__(worker.AuxiliaryMedia)
        aux.audio_cfg = {"RemoteSSRC": 0x11111111, "LocalSSRC": 0x22222222}
        aux.audio_highest_seq = 0x1234
        packet = aux._build_audio_rr()
        self.assertEqual((packet[0], packet[1]), (0x81, 201))
        self.assertEqual(struct.unpack("!I", packet[4:8])[0], 0x11111111)
        self.assertEqual(struct.unpack("!I", packet[8:12])[0], 0x22222222)
        self.assertEqual(struct.unpack("!I", packet[16:20])[0], 0x1234)
        self.assertEqual((packet[32], packet[33]), (0x81, 202))


if __name__ == "__main__":
    unittest.main()
