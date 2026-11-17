"""Offline SDK-worker tests; skipped when the optional runtime is not staged."""
import asyncio
import importlib.util
import io
from pathlib import Path
import plistlib
import ssl
import sys
from types import SimpleNamespace
import unittest
from unittest import mock
import uuid

DESKTOP = Path(__file__).resolve().parents[1]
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
        c.hid = SimpleNamespace(send_keyboard=mock.AsyncMock(), send_touchscreen=mock.AsyncMock())
        c.keyboard_id, c.touch_id = 101, 257
        return c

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


if __name__ == "__main__":
    unittest.main()
