"""mirror_control 单元测试：不连接真机，adb 全部用注入 runner 替代。"""
from __future__ import annotations

import math
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parents[1] / "python"
if str(PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_DIR))

import mirror_control as mc


def completed(argv, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


class ScriptedRunner:
    """记录调用并按 handler 返回结果；handler 可以抛异常。"""

    def __init__(self, handler=None):
        self.calls = []
        self._handler = handler

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), dict(kwargs)))
        if self._handler is None:
            return completed(argv)
        return self._handler(argv, kwargs)

    def commands(self):
        return [argv[4:] for argv, _kwargs in self.calls]


def make_runner(size_output="Physical size: 1200x2670\n", rotation="0\n"):
    def handler(argv, kwargs):
        command = argv[4:]
        if command == ["wm", "size"]:
            return completed(argv, stdout=size_output)
        if command == ["settings", "get", "system", "user_rotation"]:
            return completed(argv, stdout=rotation)
        return completed(argv)

    return ScriptedRunner(handler)


def make_controller(runner=None, **kwargs):
    if runner is None:
        runner = make_runner()
    return mc.AndroidInputController("/usr/local/bin/adb", "test-device", runner=runner, **kwargs)


class ParseAndroidSizeTests(unittest.TestCase):
    def test_physical_size(self):
        self.assertEqual(
            mc.parse_android_size("Physical size: 1200x2670\n"),
            (1200, 2670),
        )

    def test_override_size_wins(self):
        output = "Physical size: 1200x2670\nOverride size: 1080x2400\n"
        self.assertEqual(mc.parse_android_size(output), (1080, 2400))

    def test_override_before_physical(self):
        output = "Override size: 720x1280\nPhysical size: 1080x1920\n"
        self.assertEqual(mc.parse_android_size(output), (720, 1280))

    def test_case_and_spacing_and_unicode_separator(self):
        output = "  physical SIZE:  1080×2400  \n"
        self.assertEqual(mc.parse_android_size(output), (1080, 2400))

    def test_ignores_unrelated_lines(self):
        output = "foo\nPhysical size: 300x400\nbar\n"
        self.assertEqual(mc.parse_android_size(output), (300, 400))

    def test_invalid_outputs(self):
        for output in ("", "garbage", "Physical size: 1200", "Physical size: 0x100"):
            with self.subTest(output=output):
                with self.assertRaisesRegex(mc.MirrorControlError, "无法读取设备屏幕尺寸"):
                    mc.parse_android_size(output)

    def test_non_string_output(self):
        with self.assertRaisesRegex(mc.MirrorControlError, "无法读取设备屏幕尺寸"):
            mc.parse_android_size(None)


class TapCoordinateTests(unittest.TestCase):
    def test_center_rounds_half_up(self):
        commands = mc.build_input_commands({"type": "tap", "x": 0.5, "y": 0.5}, 1200, 2670)
        self.assertEqual(commands, [["input", "tap", "600", "1335"]])

    def test_origin_and_bottom_right(self):
        origin = mc.build_input_commands({"type": "tap", "x": 0, "y": 0}, 1200, 2670)
        bottom = mc.build_input_commands({"type": "tap", "x": 1, "y": 1}, 1200, 2670)
        self.assertEqual(origin, [["input", "tap", "0", "0"]])
        self.assertEqual(bottom, [["input", "tap", "1199", "2669"]])

    def test_out_of_range_coordinates_are_clamped(self):
        commands = mc.build_input_commands({"type": "tap", "x": -3, "y": 5}, 101, 101)
        self.assertEqual(commands, [["input", "tap", "0", "100"]])

    def test_half_pixel_rounds_up(self):
        commands = mc.build_input_commands({"type": "tap", "x": 0.5, "y": 0.5}, 100, 100)
        self.assertEqual(commands, [["input", "tap", "50", "50"]])

    def test_invalid_coordinates(self):
        bad_values = ("0.5", True, None, float("nan"), float("inf"))
        for value in bad_values:
            with self.subTest(value=value):
                with self.assertRaisesRegex(mc.MirrorControlError, "坐标参数不正确"):
                    mc.build_input_commands({"type": "tap", "x": value, "y": 0.5}, 10, 10)
        with self.assertRaisesRegex(mc.MirrorControlError, "坐标参数不正确"):
            mc.build_input_commands({"type": "tap", "y": 0.5}, 10, 10)

    def test_invalid_screen_size(self):
        for width, height in ((0, 10), (-1, 10), (10.5, 10), (True, 10), (10, None)):
            with self.subTest(width=width, height=height):
                with self.assertRaisesRegex(mc.MirrorControlError, "屏幕尺寸参数不正确"):
                    mc.build_input_commands({"type": "tap", "x": 0.5, "y": 0.5}, width, height)


class SwipeTests(unittest.TestCase):
    def test_swipe_command(self):
        commands = mc.build_input_commands(
            {"type": "swipe", "fromX": 0.25, "fromY": 0.25, "toX": 0.75, "toY": 0.75},
            101,
            101,
        )
        self.assertEqual(commands, [["input", "swipe", "25", "25", "75", "75", "180"]])

    def test_duration_default_and_clamps(self):
        base = {"type": "swipe", "fromX": 0, "fromY": 0, "toX": 1, "toY": 1}
        self.assertEqual(mc.build_input_commands(dict(base), 101, 101)[0][-1], "180")
        self.assertEqual(
            mc.build_input_commands(dict(base, durationMs=1), 101, 101)[0][-1], "40"
        )
        self.assertEqual(
            mc.build_input_commands(dict(base, durationMs=99999), 101, 101)[0][-1], "2000"
        )
        self.assertEqual(
            mc.build_input_commands(dict(base, durationMs=100.6), 101, 101)[0][-1], "101"
        )

    def test_invalid_duration(self):
        for value in ("100", True, float("nan")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(mc.MirrorControlError, "滑动时长不正确"):
                    mc.build_input_commands(
                        {
                            "type": "swipe",
                            "fromX": 0,
                            "fromY": 0,
                            "toX": 1,
                            "toY": 1,
                            "durationMs": value,
                        },
                        101,
                        101,
                    )

    def test_missing_swipe_coordinate(self):
        with self.assertRaisesRegex(mc.MirrorControlError, "坐标参数不正确"):
            mc.build_input_commands(
                {"type": "swipe", "fromX": 0, "fromY": 0, "toX": 1}, 101, 101
            )


class LongPressTests(unittest.TestCase):
    def test_default_duration_and_identical_endpoints(self):
        commands = mc.build_input_commands(
            {"type": "long_press", "x": 0.5, "y": 0.5}, 101, 101
        )
        self.assertEqual(
            commands, [["input", "swipe", "50", "50", "50", "50", "600"]]
        )

    def test_explicit_duration_and_clamps(self):
        base = {"type": "long_press", "x": 0, "y": 0}
        for value, expected in (
            (1, "500"),
            (500.4, "500"),
            (750, "750"),
            (1999.6, "2000"),
            (99999, "2000"),
        ):
            with self.subTest(value=value):
                commands = mc.build_input_commands(
                    dict(base, durationMs=value), 101, 101
                )
                self.assertEqual(commands[0][-1], expected)

    def test_invalid_duration(self):
        for value in ("600", True, float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(mc.MirrorControlError, "长按时长不正确"):
                    mc.build_input_commands(
                        {
                            "type": "long_press",
                            "x": 0.5,
                            "y": 0.5,
                            "durationMs": value,
                        },
                        101,
                        101,
                    )

    def test_missing_coordinate(self):
        with self.assertRaisesRegex(mc.MirrorControlError, "坐标参数不正确"):
            mc.build_input_commands({"type": "long_press", "y": 0.5}, 101, 101)

    def test_controller_queries_size_before_long_press(self):
        runner = make_runner()
        controller = make_controller(runner)
        controller.send(
            {"type": "long_press", "x": 0.5, "y": 0.5, "durationMs": 750}
        )
        self.assertEqual(runner.commands()[0], ["wm", "size"])
        self.assertEqual(
            runner.commands()[1], ["settings", "get", "system", "user_rotation"]
        )
        self.assertEqual(
            runner.commands()[2],
            ["input", "swipe", "600", "1335", "600", "1335", "750"],
        )


class ScrollTests(unittest.TestCase):
    SIZE = 101

    def scroll(self, **event):
        payload = {"type": "scroll"}
        payload.update(event)
        return mc.build_input_commands(payload, self.SIZE, self.SIZE)[0]

    def test_vertical_directions(self):
        self.assertEqual(
            self.scroll(deltaY=1),
            ["input", "swipe", "50", "50", "50", "5", "120"],
        )
        self.assertEqual(
            self.scroll(deltaY=-1),
            ["input", "swipe", "50", "50", "50", "95", "120"],
        )

    def test_horizontal_directions(self):
        self.assertEqual(
            self.scroll(deltaX=1),
            ["input", "swipe", "50", "50", "5", "50", "120"],
        )
        self.assertEqual(
            self.scroll(deltaX=-1),
            ["input", "swipe", "50", "50", "95", "50", "120"],
        )

    def test_partial_delta_and_combined(self):
        self.assertEqual(
            self.scroll(deltaY=0.5),
            ["input", "swipe", "50", "50", "50", "27", "120"],
        )
        self.assertEqual(
            self.scroll(deltaX=1, deltaY=1),
            ["input", "swipe", "50", "50", "5", "5", "120"],
        )

    def test_delta_clamped(self):
        self.assertEqual(self.scroll(deltaY=9), self.scroll(deltaY=1))
        self.assertEqual(self.scroll(deltaX=-9), self.scroll(deltaX=-1))

    def test_zero_and_missing_delta_centered(self):
        expected = ["input", "swipe", "50", "50", "50", "50", "120"]
        self.assertEqual(self.scroll(deltaX=0, deltaY=0), expected)
        self.assertEqual(self.scroll(), expected)

    def test_invalid_delta(self):
        for value in ("1", True, float("nan")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(mc.MirrorControlError, "滚动参数不正确"):
                    self.scroll(deltaY=value)


class KeyTests(unittest.TestCase):
    def test_all_supported_keys(self):
        for key, keycode in mc.SUPPORTED_KEYS.items():
            with self.subTest(key=key):
                commands = mc.build_input_commands({"type": "key", "key": key}, 1, 1)
                if key in mc.STATUS_BAR_ACTIONS:
                    self.assertEqual(commands, [list(mc.STATUS_BAR_ACTIONS[key])])
                else:
                    self.assertEqual(commands, [["input", "keyevent", keycode]])

    def test_status_bar_actions(self):
        self.assertEqual(
            mc.build_input_commands({"type": "key", "key": "notification"}, 1, 1),
            [["cmd", "statusbar", "expand-notifications"]],
        )
        self.assertEqual(
            mc.build_input_commands({"type": "key", "key": "quick_settings"}, 1, 1),
            [["cmd", "statusbar", "expand-settings"]],
        )

    def test_unknown_and_invalid_key(self):
        for key in ("menu", "", None, 3):
            with self.subTest(key=key):
                with self.assertRaisesRegex(mc.MirrorControlError, "不支持的按键"):
                    mc.build_input_commands({"type": "key", "key": key}, 1, 1)


class TextTests(unittest.TestCase):
    def test_plain_text(self):
        self.assertEqual(
            mc.build_input_commands({"type": "text", "text": "hello"}, 1, 1),
            [["input", "text", "hello"]],
        )

    def test_spaces_become_percent_s(self):
        self.assertEqual(
            mc.build_input_commands({"type": "text", "text": "a b  c"}, 1, 1),
            [["input", "text", "a%sb%s%sc"]],
        )
        self.assertEqual(
            mc.build_input_commands({"type": "text", "text": "50%"}, 1, 1),
            [["input", "text", "50%"]],
        )

    def test_allowed_punctuation(self):
        text = "abc!@#%^_-+=,.:"
        self.assertEqual(
            mc.build_input_commands({"type": "text", "text": text}, 1, 1),
            [["input", "text", text]],
        )

    def test_length_boundary(self):
        accepted = "a" * mc.MAX_TEXT_LENGTH
        commands = mc.build_input_commands({"type": "text", "text": accepted}, 1, 1)
        self.assertEqual(commands[0][2], accepted)
        with self.assertRaisesRegex(mc.MirrorControlError, "不能超过 256"):
            mc.build_input_commands(
                {"type": "text", "text": "a" * (mc.MAX_TEXT_LENGTH + 1)}, 1, 1
            )

    def test_empty_and_non_string(self):
        with self.assertRaisesRegex(mc.MirrorControlError, "请输入要发送的文字"):
            mc.build_input_commands({"type": "text", "text": ""}, 1, 1)
        for text in (None, 3, ["a"]):
            with self.subTest(text=text):
                with self.assertRaisesRegex(mc.MirrorControlError, "文字参数不正确"):
                    mc.build_input_commands({"type": "text", "text": text}, 1, 1)

    def test_chinese_rejected(self):
        with self.assertRaisesRegex(mc.MirrorControlError, "暂不支持中文输入"):
            mc.build_input_commands({"type": "text", "text": "你好"}, 1, 1)
        with self.assertRaisesRegex(mc.MirrorControlError, "暂不支持中文输入"):
            mc.build_input_commands({"type": "text", "text": "🙂"}, 1, 1)

    def test_control_characters_rejected(self):
        for text in ("a\nb", "a\tb", "a\rb", "a\x7fb"):
            with self.subTest(text=repr(text)):
                with self.assertRaisesRegex(mc.MirrorControlError, "换行或控制字符"):
                    mc.build_input_commands({"type": "text", "text": text}, 1, 1)

    def test_shell_special_characters_rejected(self):
        special_characters = [
            "'", '"', ";", "$", "&", "|", "<", ">", "(", ")", "*", "?", "[", "]", "{", "}", "~", "\\",
        ]
        for char in special_characters:
            with self.subTest(char=char):
                with self.assertRaisesRegex(mc.MirrorControlError, "特殊字符"):
                    mc.build_input_commands({"type": "text", "text": "a" + char + "b"}, 1, 1)


class RotateTests(unittest.TestCase):
    def test_next_rotation_cycle(self):
        for current, expected in ((0, 1), (1, 2), (2, 3), (3, 0)):
            with self.subTest(current=current):
                commands = mc.build_input_commands(
                    {"type": "rotate"}, 1, 1, rotation=current
                )
                self.assertEqual(
                    commands,
                    [
                        ["settings", "put", "system", "accelerometer_rotation", "0"],
                        ["settings", "put", "system", "user_rotation", str(expected)],
                    ],
                )

    def test_event_rotation_fallback(self):
        commands = mc.build_input_commands({"type": "rotate", "rotation": 2}, 1, 1)
        self.assertEqual(commands[-1][-1], "3")

    def test_invalid_rotation(self):
        for value in (-1, 4, "1", True, 1.5):
            with self.subTest(value=value):
                with self.assertRaisesRegex(mc.MirrorControlError, "旋转参数不正确"):
                    mc.build_input_commands({"type": "rotate"}, 1, 1, rotation=value)


class EventValidationTests(unittest.TestCase):
    def test_invalid_event_shapes(self):
        for event in (None, [], "tap", {}, {"type": ""}, {"type": 3}):
            with self.subTest(event=event):
                with self.assertRaisesRegex(mc.MirrorControlError, "设备输入事件不正确"):
                    mc.build_input_commands(event, 10, 10)

    def test_unknown_event_type(self):
        with self.assertRaisesRegex(mc.MirrorControlError, "不支持的输入事件"):
            mc.build_input_commands({"type": "pinch"}, 10, 10)

    def test_commands_do_not_include_adb_or_identifier(self):
        commands = mc.build_input_commands({"type": "tap", "x": 0.5, "y": 0.5}, 10, 10)
        flattened = " ".join(token for command in commands for token in command)
        self.assertNotIn("adb", flattened)
        self.assertNotIn("test-device", flattened)


class ControllerConstructorTests(unittest.TestCase):
    def test_valid_and_default_timeout(self):
        controller = make_controller()
        self.assertFalse(controller.closed)

    def test_invalid_adb_path_and_identifier(self):
        for adb_path, identifier in (("", "x"), ("  ", "x"), ("/adb", ""), ("/adb", "  "), (None, "x")):
            with self.subTest(adb_path=adb_path, identifier=identifier):
                with self.assertRaises(mc.MirrorControlError):
                    mc.AndroidInputController(adb_path, identifier)

    def test_invalid_timeout(self):
        for timeout in (0, -1, float("nan"), "8", True):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(mc.MirrorControlError, "超时参数不正确"):
                    make_controller(timeout=timeout)


class ControllerCommandTests(unittest.TestCase):
    def test_tap_queries_size_and_builds_exact_argv(self):
        runner = make_runner()
        controller = make_controller(runner)
        controller.send({"type": "tap", "x": 0.5, "y": 0.5})
        commands = runner.commands()
        self.assertEqual(commands[0], ["wm", "size"])
        self.assertEqual(commands[1], ["settings", "get", "system", "user_rotation"])
        self.assertEqual(commands[2], ["input", "tap", "600", "1335"])
        kwargs = runner.calls[2][1]
        self.assertEqual(kwargs["timeout"], mc.DEFAULT_TIMEOUT_SECONDS)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])

    def test_screen_size_cached_between_events(self):
        runner = make_runner()
        controller = make_controller(runner)
        controller.send({"type": "tap", "x": 0.1, "y": 0.1})
        controller.send({"type": "tap", "x": 0.9, "y": 0.9})
        self.assertEqual(runner.commands().count(["wm", "size"]), 1)
        self.assertEqual(
            runner.commands().count(["settings", "get", "system", "user_rotation"]),
            1,
        )
        self.assertEqual(controller.screen_size(), (1200, 2670))

    def test_landscape_swaps_physical_size(self):
        runner = make_runner(rotation="1\n")
        controller = make_controller(runner)
        self.assertEqual(controller.screen_size(), (2670, 1200))
        controller.send({"type": "tap", "x": 0.75, "y": 0.25})
        self.assertEqual(runner.commands()[-1], ["input", "tap", "2002", "300"])

    def test_tap_after_rotate_uses_landscape_mapping(self):
        runner = make_runner(rotation="0\n")
        controller = make_controller(runner)
        controller.send({"type": "tap", "x": 0.5, "y": 0.5})
        self.assertEqual(runner.commands()[-1], ["input", "tap", "600", "1335"])
        controller.send({"type": "rotate"})
        controller.send({"type": "tap", "x": 0.75, "y": 0.25})
        self.assertEqual(runner.commands()[-1], ["input", "tap", "2002", "300"])

    def test_key_and_text_do_not_query_size(self):
        runner = make_runner()
        controller = make_controller(runner)
        controller.send({"type": "key", "key": "back"})
        controller.send({"type": "text", "text": "hello world"})
        self.assertNotIn(["wm", "size"], runner.commands())
        self.assertEqual(
            runner.commands(),
            [
                ["input", "keyevent", "KEYCODE_BACK"],
                ["input", "text", "hello%sworld"],
            ],
        )

    def test_swipe_uses_parsed_size(self):
        runner = make_runner(size_output="Physical size: 101x101\n")
        controller = make_controller(runner)
        controller.send(
            {"type": "swipe", "fromX": 0.25, "fromY": 0.25, "toX": 0.75, "toY": 0.75}
        )
        self.assertEqual(
            runner.commands()[-1],
            ["input", "swipe", "25", "25", "75", "75", "180"],
        )

    def test_rotate_reads_rotation_then_writes_next(self):
        runner = make_runner(rotation="2\n")
        controller = make_controller(runner)
        controller.send({"type": "rotate"})
        self.assertEqual(
            runner.commands(),
            [
                ["settings", "get", "system", "user_rotation"],
                ["settings", "put", "system", "accelerometer_rotation", "0"],
                ["settings", "put", "system", "user_rotation", "3"],
            ],
        )

    def test_rotate_falls_back_to_zero_when_read_fails(self):
        def handler(argv, kwargs):
            command = argv[4:]
            if command == ["settings", "get", "system", "user_rotation"]:
                return completed(argv, returncode=1, stderr="offline")
            return completed(argv)

        runner = ScriptedRunner(handler)
        controller = make_controller(runner)
        controller.send({"type": "rotate"})
        self.assertEqual(
            runner.commands()[-1],
            ["settings", "put", "system", "user_rotation", "1"],
        )

    def test_current_rotation_reading(self):
        for stdout, expected in (("0\n", 0), ("3\n", 3), ("bogus\n", 0), ("\n", 0)):
            with self.subTest(stdout=stdout):
                controller = make_controller(make_runner(rotation=stdout))
                self.assertEqual(controller.current_rotation(), expected)

    def test_screen_size_parse_error(self):
        controller = make_controller(make_runner(size_output="not a size\n"))
        with self.assertRaisesRegex(mc.MirrorControlError, "无法读取设备屏幕尺寸"):
            controller.screen_size()


class ControllerFailureTests(unittest.TestCase):
    def test_command_failure_is_chinese_and_redacted(self):
        def handler(argv, kwargs):
            return completed(argv, returncode=1, stderr="device test-device offline")

        controller = make_controller(ScriptedRunner(handler))
        with self.assertRaisesRegex(mc.MirrorControlError, "设备输入执行失败") as caught:
            controller.send({"type": "key", "key": "home"})
        message = str(caught.exception)
        self.assertNotIn("test-device", message)
        self.assertNotIn("offline", message)

    def test_timeout_maps_to_chinese_error(self):
        def handler(argv, kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 8))

        controller = make_controller(ScriptedRunner(handler))
        with self.assertRaisesRegex(mc.MirrorControlError, "设备输入执行超时"):
            controller.send({"type": "key", "key": "home"})

    def test_oserror_maps_to_adb_error(self):
        def handler(argv, kwargs):
            raise FileNotFoundError("adb missing")

        controller = make_controller(ScriptedRunner(handler))
        with self.assertRaisesRegex(mc.MirrorControlError, "无法执行 ADB 命令"):
            controller.send({"type": "key", "key": "home"})

    def test_invalid_event_does_not_touch_device(self):
        runner = make_runner()
        controller = make_controller(runner)
        for event in (None, {"type": "pinch"}, {"type": "tap", "x": "0.5", "y": 0.5}):
            with self.subTest(event=event):
                with self.assertRaises(mc.MirrorControlError):
                    controller.send(event)
        self.assertEqual(runner.calls, [])

    def test_close_is_idempotent_and_blocks_further_calls(self):
        controller = make_controller()
        controller.close()
        controller.close()
        self.assertTrue(controller.closed)
        for action in (
            lambda: controller.send({"type": "key", "key": "home"}),
            controller.screen_size,
            controller.current_rotation,
        ):
            with self.assertRaisesRegex(mc.MirrorControlError, "输入控制器已关闭"):
                action()

    def test_missing_returncode_treated_as_failure(self):
        class Weird:
            stdout = ""

        controller = make_controller(ScriptedRunner(lambda argv, kwargs: Weird()))
        with self.assertRaisesRegex(mc.MirrorControlError, "设备输入执行失败"):
            controller.send({"type": "key", "key": "home"})


class ControllerSerializationTests(unittest.TestCase):
    def test_concurrent_sends_execute_one_at_a_time(self):
        state = {"active": 0, "max_active": 0}
        guard = threading.Lock()

        def handler(argv, kwargs):
            command = argv[4:]
            if command == ["wm", "size"]:
                return completed(argv, stdout="Physical size: 101x101\n")
            with guard:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
            time.sleep(0.05)
            with guard:
                state["active"] -= 1
            return completed(argv)

        runner = ScriptedRunner(handler)
        controller = make_controller(runner)
        errors = []

        def worker(x):
            try:
                controller.send({"type": "tap", "x": x, "y": 0.5})
            except Exception as exc:  # pragma: no cover - 失败时打印诊断
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(0.1 * index,)) for index in (1, 2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(state["max_active"], 1)
        self.assertEqual(len([cmd for cmd in runner.commands() if cmd[:2] == ["input", "tap"]]), 2)


class PersistentAdbShellTests(unittest.TestCase):
    def _make_fake_shell_popen(self, replies: list[tuple[int, str]], *, drop_on_call: int | None = None):
        """用纯内存管道模拟 `adb shell`，不依赖外部进程，跨 macOS / Windows 一致。"""
        import queue as _queue

        spawn_count = {"n": 0}
        executed: list[str] = []

        class _FakeStdin:
            def __init__(self, out_q, state):
                self._out_q = out_q
                self._state = state
                self.closed = False

            def write(self, data: bytes) -> int:
                if self.closed or self._state["dead"]:
                    raise BrokenPipeError("broken pipe")
                text = data.decode("utf-8")
                self._state["buf"] += text
                while "\n" in self._state["buf"]:
                    line, self._state["buf"] = self._state["buf"].split("\n", 1)
                    if line == "exit":
                        self._state["dead"] = True
                        self._out_q.put(b"")
                    elif line.startswith("echo __PMD_INIT_"):
                        self._out_q.put((line.split(" ", 1)[1] + "\n").encode("utf-8"))
                    else:
                        executed.append(line)
                        idx = len(executed) - 1
                        if drop_on_call is not None and idx == drop_on_call:
                            self._state["dead"] = True
                            self._out_q.put(b"")
                            continue
                        rc, out = replies[min(idx, len(replies) - 1)]
                        marker_start = line.find("__PMD_RC_")
                        marker_end = line.find("__:", marker_start) + 3
                        prefix = line[marker_start:marker_end]
                        if out:
                            self._out_q.put((out + "\n").encode("utf-8"))
                        self._out_q.put(b"\n")
                        self._out_q.put(f"{prefix}{rc}\n".encode("utf-8"))
                return len(data)

            def flush(self) -> None:
                pass

            def close(self) -> None:
                self.closed = True

        class _FakeStdout:
            def __init__(self, out_q):
                self._out_q = out_q

            def readline(self) -> bytes:
                return self._out_q.get()

        class _FakeProc:
            def __init__(self):
                self._out_q: _queue.Queue[bytes] = _queue.Queue()
                self._state = {"buf": "", "dead": False}
                self.stdin = _FakeStdin(self._out_q, self._state)
                self.stdout = _FakeStdout(self._out_q)
                self.terminated = False

            def poll(self):
                return 0 if self._state["dead"] else None

            def terminate(self):
                self.terminated = True
                self._state["dead"] = True
                self._out_q.put(b"")

            def kill(self):
                self.terminate()

            def wait(self, timeout=None):
                return 0

        procs: list[_FakeProc] = []

        def factory(argv, **kwargs):
            spawn_count["n"] += 1
            proc = _FakeProc()
            procs.append(proc)
            return proc

        return factory, spawn_count, executed, procs

    def test_persistent_shell_reuses_single_process_across_commands(self):
        factory, spawn_count, executed, procs = self._make_fake_shell_popen(
            [
                (0, "Physical size: 1200x2670"),
                (0, "0"),
                (0, ""),
                (0, ""),
            ]
        )
        shell = mc._PersistentAdbShell("/usr/bin/adb", "dev-1", popen_factory=factory)
        r1 = shell.run(["wm", "size"], timeout=2.0)
        r2 = shell.run(["settings", "get", "system", "user_rotation"], timeout=2.0)
        r3 = shell.run(["input", "tap", "100", "200"], timeout=2.0)
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "Physical size: 1200x2670")
        self.assertEqual(r2.stdout, "0")
        self.assertEqual(r3.returncode, 0)
        self.assertEqual(spawn_count["n"], 1)
        self.assertEqual(len(executed), 3)
        shell.close()
        self.assertEqual(procs[0].poll(), 0)

    def test_persistent_shell_propagates_nonzero_rc_and_recovers_once_on_eof(self):
        factory, spawn_count, executed, _procs = self._make_fake_shell_popen(
            [
                (1, "error text"),
                (0, "ok-after-respawn"),
            ],
            drop_on_call=0,
        )
        shell = mc._PersistentAdbShell("/usr/bin/adb", "dev-1", popen_factory=factory)
        # 第一次 EOF 后自动重建并重试一次成功
        res = shell.run(["input", "keyevent", "KEYCODE_HOME"], timeout=2.0)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "ok-after-respawn")
        self.assertEqual(spawn_count["n"], 2)
        shell.close()

        factory2, _, _, _ = self._make_fake_shell_popen([(127, "not found")])
        shell2 = mc._PersistentAdbShell("/usr/bin/adb", "dev-1", popen_factory=factory2)
        res2 = shell2.run(["badcmd"], timeout=2.0)
        self.assertEqual(res2.returncode, 127)
        shell2.close()


if __name__ == "__main__":
    unittest.main()
