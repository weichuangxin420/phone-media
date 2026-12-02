"""HID 报文与控制生命周期回归；替身只存在于测试，不向手机注入输入。"""
from __future__ import annotations

import math
import io
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop/python"))
sys.path.insert(0, str(ROOT / "desktop/tests"))
sys.path.insert(0, str(ROOT))

from iphone_control import IOSInputController, touch_report, read_bluetooth_address
from mirror_control import MirrorControlError
import sidecar
from test_sidecar_mirror_input import FakeMirrorManager, _active_status, _snapshot, _payload


class TouchReportTests(unittest.TestCase):
    def test_wire_coordinates_and_release(self):
        self.assertEqual(touch_report(0, 0, True), [0xA1, 3, 0x13, 0, 0, 0])
        self.assertEqual(touch_report(1, 0, True), [0xA1, 3, 0x13, 255, 15, 0])
        self.assertEqual(touch_report(0, 1, False), [0xA1, 3, 0x12, 0, 240, 255])
        self.assertEqual(touch_report(.5, .5, True), [0xA1, 3, 0x13, 255, 247, 127])

    def test_landscape_rotates_into_digitizer_space(self):
        self.assertEqual(touch_report(.25, .75, True, landscape=True),
                         [0xA1, 3, 0x13, 255, 243, 63])

    def test_reject_invalid_coordinates_before_touch(self):
        for value in [True, None, "0.5", math.nan, math.inf, -.01, 1.01]:
            with self.subTest(value=value), self.assertRaises(MirrorControlError):
                touch_report(value, .5, True)

    def controller(self):
        controller = object.__new__(IOSInputController)
        controller._lock = threading.RLock()
        controller._landscape = False
        controller._point = (.5, .5)
        controller._pressed = False
        controller._trackpad_pressed = False
        controller._request = mock.Mock()
        return controller

    def test_continuous_drag_and_cancel_releases_last_point(self):
        controller = self.controller()
        controller.send({"type": "touch", "action": "move", "x": .1, "y": .2})
        controller._request.assert_not_called()
        controller.send({"type": "touch", "action": "down", "x": .2, "y": .3})
        controller.send({"type": "touch", "action": "move", "x": .4, "y": .7})
        controller.send({"type": "touch", "action": "cancel", "x": 0, "y": 0})
        self.assertEqual(controller._request.call_args_list[-1], mock.call(touch_report(.4, .7, False)))
        self.assertFalse(controller._pressed)

    def test_trackpad_hid_start_uses_one_live_frame_and_releases_at_real_point(self):
        controller = self.controller()
        move = {"type": "touch", "action": "move", "scrollGesture": True,
                "scrollFrom": {"x": .25, "y": .4}, "x": .3125, "y": .4}
        with mock.patch("iphone_control.time.monotonic", return_value=1.0), mock.patch("iphone_control.time.sleep"):
            controller.send({**move, "_deadlineMonotonic": 1.01})
            controller._request.assert_not_called()
            controller.send({**move, "_deadlineMonotonic": 1.032})
            controller.send({"type": "touch", "action": "up", "x": .9, "y": .9, "scrollGesture": True})
        self.assertEqual(controller._request.call_args_list, [mock.call(touch_report(.25, .4, True)),
                         mock.call(touch_report(.3125, .4, True)), mock.call(touch_report(.3125, .4, False))])
        self.assertFalse(controller._pressed)

    def test_failed_swipe_still_releases(self):
        controller = self.controller()
        reports = []
        def write(report):
            reports.append(report)
            if len(reports) == 2:
                raise MirrorControlError("测试发送失败")
        controller._request = write
        with mock.patch("iphone_control.time.sleep"), self.assertRaises(MirrorControlError):
            controller.send({"type": "swipe", "fromX": .2, "fromY": .8, "toX": .2, "toY": .2})
        self.assertEqual(reports[-1][2], 0x12)
        self.assertFalse(controller._pressed)

    def test_invalid_swipe_endpoint_never_presses(self):
        controller = self.controller()
        with self.assertRaises(MirrorControlError):
            controller.send({"type": "swipe", "fromX": .2, "fromY": .8, "toX": 3, "toY": .2})
        controller._request.assert_not_called()

    def test_home_consumer_key_is_released(self):
        controller = self.controller()
        with mock.patch("iphone_control.time.sleep"):
            controller.send({"type": "key", "key": "home"})
        self.assertEqual(controller._request.call_args_list,
                         [mock.call([0xA1, 4, 4, 0]), mock.call([0xA1, 4, 0, 0])])

    def test_address_lookup_is_bound_to_usb_identifier(self):
        with mock.patch("afc_backend._find_idevice_tool", return_value="/tool/ideviceinfo"), \
             mock.patch("iphone_control.subprocess.run", return_value=mock.Mock(returncode=0, stdout="01:23:45:67:89:AB\n")) as run:
            self.assertEqual(read_bluetooth_address("chosen-usb-phone"), "01:23:45:67:89:AB")
        self.assertEqual(run.call_args.args[0], ["/tool/ideviceinfo", "-u", "chosen-usb-phone", "-k", "BluetoothAddress"])

    def test_dead_helper_is_not_reused_on_reconnect(self):
        controller = self.controller()
        controller._closed = False
        controller._process = mock.Mock()
        controller._process.poll.return_value = None
        self.assertFalse(controller.closed)
        controller._process.poll.return_value = 1
        self.assertTrue(controller.closed)

    def test_native_startup_error_keeps_actionable_message(self):
        controller = self.controller()
        controller._closed = False
        controller._pending = {}
        controller._state = {"phase": "starting", "ready": False}
        controller._state_seen = threading.Event()
        controller._process = mock.Mock(stdout=io.BytesIO(
            '{"event":"state","phase":"error","ready":false,"message":"请先打开 Mac 蓝牙。"}\n'.encode()))
        controller._read()
        self.assertEqual(controller.status()["message"], "请先打开 Mac 蓝牙。")


class FakeIOSController:
    instances = []
    during_create = None

    def __init__(self, identifier, name):
        self.identifier, self.name = identifier, name
        self.closed = False
        self.ready = False
        self.instances.append(self)
        if type(self).during_create:
            type(self).during_create()

    def status(self):
        return {"supported": True, "ready": self.ready, "phase": "connected" if self.ready else "pairing",
                "transport": "bluetooth_hid", "message": "等待测试配对", "hostName": "测试主机", "supportedKeys": ["home"]}

    def close(self):
        self.closed = True


class IOSSidecarControlTests(unittest.TestCase):
    def setUp(self):
        sidecar._invalidate_mirror_input_queue()
        sidecar._close_mirror_control()
        FakeIOSController.instances = []
        FakeIOSController.during_create = None
        self.manager = FakeMirrorManager(_active_status(key="iphone:udid", kind="iphone"))
        self.context = {"deviceKey": "iphone:udid", "sessionId": "session-1", "transport": "bluetooth_hid"}
        self.patch = mock.patch.multiple(sidecar, _MIRROR=self.manager, _devices_snapshot=_snapshot,
                                        IOSInputController=FakeIOSController, _ensure_mirror_input_worker=lambda: None)
        self.patch.start()

    def tearDown(self):
        sidecar._invalidate_mirror_input_queue()
        sidecar._close_mirror_control()
        self.patch.stop()

    def test_input_does_not_implicitly_publish_bluetooth(self):
        with self.assertRaisesRegex(RuntimeError, "先连接"):
            sidecar.handle_mirror_input(_payload({"type": "tap", "x": .5, "y": .5}, key="iphone:udid"))
        self.assertEqual(FakeIOSController.instances, [])

    def test_pairing_state_then_ready_and_reuse(self):
        self.assertEqual(sidecar.handle_mirror_control_start(self.context)["phase"], "pairing")
        controller = FakeIOSController.instances[0]
        self.assertEqual(controller.identifier, "UDID")
        controller.ready = True
        self.assertTrue(sidecar.handle_mirror_status({})["control"]["ready"])
        sidecar.handle_mirror_control_start(self.context)
        self.assertEqual(len(FakeIOSController.instances), 1)

    def test_stop_cleans_control_and_preserves_capture(self):
        sidecar.handle_mirror_control_start(self.context)
        sidecar.handle_mirror_control_stop(self.context)
        self.assertTrue(FakeIOSController.instances[0].closed)
        self.assertEqual(self.manager.stopped, 0)
        self.assertTrue(sidecar.handle_mirror_status({})["active"])

    def test_stale_stop_does_not_close_current_controller(self):
        sidecar.handle_mirror_control_start(self.context)
        with self.assertRaises(RuntimeError):
            sidecar.handle_mirror_control_stop({**self.context, "sessionId": "old-session"})
        self.assertFalse(FakeIOSController.instances[0].closed)

    def test_constructor_interrupted_by_stop_cannot_restore_old_owner(self):
        FakeIOSController.during_create = sidecar._invalidate_mirror_input_queue
        with self.assertRaisesRegex(RuntimeError, "会话已变化"):
            sidecar.handle_mirror_control_start(self.context)
        self.assertTrue(FakeIOSController.instances[0].closed)
        self.assertIsNone(sidecar._MIRROR_CONTROL)

    def test_touch_up_has_priority_over_full_movement_queue(self):
        sidecar.handle_mirror_control_start(self.context)
        with mock.patch.object(sidecar, "_MIRROR_INPUT_QUEUE", sidecar._MirrorInputQueue(8)):
            for seq in range(1, 9):
                sidecar.handle_mirror_input(_payload({"type": "touch", "action": "move", "x": .3, "y": .4},
                                                    key="iphone:udid", seq=seq))
            sidecar.handle_mirror_input(_payload({"type": "touch", "action": "up", "x": .3, "y": .4},
                                                key="iphone:udid", seq=9))
            self.assertEqual(sidecar._MIRROR_INPUT_QUEUE.qsize(), 1)
            self.assertEqual(sidecar._MIRROR_INPUT_QUEUE.get_nowait()["event"]["action"], "up")


if __name__ == "__main__":
    unittest.main()
