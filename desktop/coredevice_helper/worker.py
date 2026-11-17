# SPDX-License-Identifier: GPL-3.0-or-later
"""Selected-device CoreDevice HID / plain-text clipboard worker. No HTTP server."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, suppress
import json
import logging
import math
import os
import re
import signal
import socket
import struct
import sys
import time
import uuid

from packaging.version import Version
from pymobiledevice3.remote.core_device.device_info import DeviceInfoService
from pymobiledevice3.remote.core_device.display_service import DisplayService
from pymobiledevice3.remote.core_device.hid_service import (
    HID_BUTTON_STATE_DOWN, HID_BUTTON_STATE_UP, IndigoHIDService,
    TOUCHSCREEN_STATE_CONTACT, TOUCHSCREEN_STATE_RELEASE, UniversalHIDServiceService,
)
from pymobiledevice3.remote.core_device.pasteboard_service import (
    PasteboardService, POLICY_ALL_PROMISED, POLICY_PROMISE_SECONDARY, snapshot_text, text_item,
)
from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel

from policy import MAX_LINE_BYTES, choose_display, number, owned_stream_tokens, pure_text_primary, text_value, touchscreen_id

KEYBOARD_KEYS = {"enter": (0x28,), "delete": (0x2A,), "copy": (0xE3, 0x06), "select_all": (0xE3, 0x04)}
BUTTONS = {"home": 0x40, "power": 0x30, "volume_up": 0xE9, "volume_down": 0xEA}
SERVICES = (DisplayService.SERVICE_NAME, UniversalHIDServiceService.SERVICE_NAME)
MIN_TOUCH_INTERVAL = 1 / 60
MAX_TOUCH_STEP = 0.12


def error_code(exc: BaseException) -> str:
    return str(exc) if isinstance(exc, (ValueError, RuntimeError)) and re.fullmatch(r"[a-z_]{1,80}", str(exc)) else type(exc).__name__


def emit(value: dict) -> None:
    raw = (json.dumps(value, ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw) > MAX_LINE_BYTES:
        raise ValueError("text_too_large")
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


class BoundedPasteboard(PasteboardService):
    """Pin-specific receive guard, scoped to this service, before XPC decoding.

    Metadata-first reads never resolve rich secondary data; the byte cap also
    protects against an unexpectedly huge primary text or malformed peer.
    """
    async def connect(self):
        connection = self.rsd.start_remote_service(self.service_name)
        self._service = connection
        read_exact = connection._recvall
        next_data = connection._receive_next_data_frame

        async def bounded_exact(size):
            if size > 256 * 1024:
                raise ValueError("text_too_large")
            return await read_exact(size)

        async def bounded_frame():
            frame = await next_data()
            if len(connection._previous_frame_data) + len(frame.data) > 256 * 1024:
                raise ValueError("text_too_large")
            return frame

        connection._recvall = bounded_exact
        connection._receive_next_data_frame = bounded_frame
        await connection.connect()


class KernelReceiver:
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
        self.sock.bind(("::", 0))
        self.port = self.sock.getsockname()[1]

    async def recv(self):
        return await asyncio.get_running_loop().sock_recv(self.sock, 65535)

    async def sendto(self, data, ip, port):
        await asyncio.get_running_loop().sock_sendto(self.sock, data, (ip, port, 0, 0))

    def close(self):
        self.sock.close()


class AuxiliaryMedia:
    """Private HID-auth stream: discard RTP, send RTCP, never stopAll.

    Some DDIs omit numeric stop tokens. In that case close only our sockets;
    the device reclaims this session at its negotiated RTCP timeout. Never
    guess a token from SSRC/UDP ports or touch someone else's video session.
    """
    def __init__(self, rsd, display_id):
        self.rsd, self.display_id = rsd, display_id
        self.session_id = uuid.uuid4()
        self.svc = DisplayService(rsd)
        self.receiver = None
        self.tasks = []
        self.tokens = []
        self.first_packet = asyncio.Event()
        self.last_packet = time.monotonic()
        self.highest_seq = 0
        self.last_seq = None
        self.seq_cycles = 0
        self.cfg = {}
        self.last_probe = time.monotonic()

    async def open(self):
        await self.svc.connect()
        existing = await self.svc.get_media_stream_server_status()
        if existing.get("sessions"):
            # Starting a competing stream can make some DDIs replace a capture.
            # Refuse known existing sessions instead of disturbing Xcode/others.
            raise ValueError("media_session_in_use")
        from pymobiledevice3.remote import userspace_tunnel
        if userspace_tunnel.USERSPACE_ACTIVE:
            self.receiver = userspace_tunnel.UserspaceUdp()
            ip = self.receiver.local_ip
        else:
            self.receiver = KernelReceiver()
            ip = self.svc.service.local_address[0]
        self.tasks.append(asyncio.create_task(self.drain()))
        answer = await self.svc.start_video_stream(
            receiver_ip=ip, receiver_port=self.receiver.port,
            sender_ip=self.rsd.service.address[0], display_id=self.display_id,
            client_session_id=self.session_id,
        )
        connection = answer.get("connection", {})
        echoed = connection.get("options", {}).get("avcMediaStreamOptionClientSessionID", {}).get("uuid")
        if str(echoed).lower() != str(self.session_id):
            raise ValueError("stream_owner_unconfirmed")
        self.cfg = connection.get("streamConfig", {})
        if not all(isinstance(self.cfg.get(k), int) and self.cfg[k] > 0 for k in ("SourcePort", "RemoteSSRC", "LocalSSRC")):
            raise ValueError("stream_owner_unconfirmed")
        self.tokens = owned_stream_tokens(await self.svc.get_media_stream_server_status(), self.session_id)
        self.tasks.append(asyncio.create_task(self.feedback()))
        await asyncio.wait_for(self.first_packet.wait(), 5)
        await asyncio.sleep(0.3)

    async def drain(self):
        while True:
            data = await self.receiver.recv()
            if len(data) < 12 or data[0] >> 6 != 2 or 192 <= data[1] <= 223:
                continue
            seq = struct.unpack_from("!H", data, 2)[0]
            if self.last_seq is not None and seq < self.last_seq and self.last_seq - seq > 32768:
                self.seq_cycles += 65536
            # A delayed packet from the previous cycle must not advance the RR.
            if self.last_seq is None or (seq - self.last_seq) % 65536 < 32768:
                self.last_seq = seq
                self.highest_seq = self.seq_cycles + seq
            self.last_packet = time.monotonic()
            self.first_packet.set()

    def receiver_report(self):
        own, peer = int(self.cfg["RemoteSSRC"]), int(self.cfg["LocalSSRC"])
        rr = struct.pack("!BBHII4B4I", 0x81, 201, 7, own, peer, 0, 0, 0, 0,
                         self.highest_seq & 0xFFFFFFFF, 0, 0, 0)
        return rr + struct.pack("!BBHI4B", 0x81, 202, 2, own, 1, 0, 0, 0)

    async def feedback(self):
        while True:
            await asyncio.sleep(1)
            await self.receiver.sendto(self.receiver_report(), self.rsd.service.address[0], int(self.cfg["SourcePort"]))

    async def check_alive(self):
        if any(task.done() for task in self.tasks):
            raise ValueError("stream_stalled")
        # A static screen legitimately sends no RTP for seconds. Probe actual
        # session ownership instead of equating "no new pixels" with disconnect.
        if time.monotonic() - self.last_probe >= 10:
            status = await asyncio.wait_for(self.svc.get_media_stream_server_status(), 2)
            own = [s for s in status.get("sessions", [])
                   if str(s.get("connection", {}).get("options", {}).get("avcMediaStreamOptionClientSessionID", {}).get("uuid")).lower() == str(self.session_id)]
            if len(own) != 1:
                raise ValueError("stream_stalled")
            self.last_probe = time.monotonic()

    async def close(self):
        # Only explicitly owned numeric tokens are eligible for targeted stop.
        if self.tokens:
            with suppress(Exception):
                await asyncio.wait_for(self.svc.stop_media_stream(stop_all=False, identifiers=self.tokens), 1.5)
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.receiver:
            self.receiver.close()
        with suppress(Exception):
            await asyncio.wait_for(self.svc.close(), 1)


class Controller:
    def __init__(self, identifier: str):
        self.identifier = identifier
        self.stack = AsyncExitStack()
        self.aux = None
        self.hid = self.buttons = None
        self.keyboard_id = None
        self.touch_id = None
        self.point = (0.5, 0.5)
        self.position = (32768, 32768)
        self.last_touch_at = 0.0
        self.pressed = False
        self.clipboard = False
        self.ready = False

    async def connect(self, prepare_image=False):
        if not self.identifier:
            raise ValueError("invalid_input")
        if prepare_image:
            from prepare import DEFAULT_RESTORE, prepare
            def progress(_stage):
                emit({"event": "state", "phase": "starting", "ready": False})
            result = await prepare(self.identifier, DEFAULT_RESTORE, progress)
            if not result.get("prepared"):
                raise ValueError(result.get("code", "services_unavailable"))
        rsd = await self.stack.enter_async_context(PreferredRsdTunnel(serial=self.identifier, autopair=False))
        if Version(rsd.product_version) < Version("27.0"):
            raise ValueError("unsupported_ios")
        services = (rsd.peer_info or {}).get("Services", {})
        if not all(name in services for name in SERVICES):
            raise ValueError("services_unavailable")
        async with DeviceInfoService(rsd) as info:
            display = choose_display(await info.get_display_info())
        self.aux = AuxiliaryMedia(rsd, display["displayId"])
        # Register cleanup BEFORE open so a partial start cannot leak its receiver.
        self.stack.push_async_callback(self.aux.close)
        await self.aux.open()
        self.hid = await self.stack.enter_async_context(UniversalHIDServiceService(rsd))
        self.touch_id = touchscreen_id(await self.hid.list_connected_services(), display)
        self.keyboard_id = await self.hid.create_keyboard_service(
            service_id=0x70000000 | (uuid.uuid4().int & 0xFFFFFF),
            product="Phone Media USB Keyboard", manufacturer="Phone Media",
        )
        self.buttons = await self.stack.enter_async_context(IndigoHIDService(rsd)) if IndigoHIDService.SERVICE_NAME in services else None
        self.rsd = rsd
        self.clipboard = PasteboardService.SERVICE_NAME in services
        self.ready = True
        emit({"event": "state", "phase": "connected", "ready": True,
              "supportedKeys": list(KEYBOARD_KEYS) + (list(BUTTONS) if self.buttons else []),
              "clipboard": self.clipboard, "textInput": self.clipboard})

    async def touch(self, x, y, down, landscape=False):
        x, y = number(x, 0, 1), number(y, 0, 1)
        self.point = (x, y)
        if landscape:
            x, y = 1 - y, x
        target = (round(x * 65535), round(y * 65535))
        if self.pressed:
            # Sparse pointer sources (or a coalesced renderer queue) can jump
            # across half the display in one MOVE. SpringBoard may reject that
            # as a discontinuity although a scrolling list accepts it. Preserve
            # a short, bounded path, including a final position carried by UP.
            origin = self.position
            distance = max(abs(target[i] - origin[i]) for i in (0, 1)) / 65535
            steps = min(9, max(1, math.ceil(distance / MAX_TOUCH_STEP)))
            for step in range(1, steps):
                self.position = tuple(round(origin[i] + (target[i] - origin[i]) * step / steps) for i in (0, 1))
                await self.touch_report(TOUCHSCREEN_STATE_CONTACT)
            if not down and target != origin:
                self.position = target
                await self.touch_report(TOUCHSCREEN_STATE_CONTACT)
        # Mark pressed before the write, so even an ambiguous write failure gets
        # a release attempt during cleanup. A release failure must stay pressed.
        if down:
            self.pressed = True
        self.position = target
        await self.touch_report(TOUCHSCREEN_STATE_CONTACT if down else TOUCHSCREEN_STATE_RELEASE)
        self.pressed = down

    async def touch_report(self, state, *, force=False):
        # A sub-frame down/move/up burst can be coalesced by backboardd into
        # one event. Preserve 60 Hz sample boundaries without slowing normal
        # mouse moves, which the renderer already limits to this cadence.
        delay = MIN_TOUCH_INTERVAL - (time.monotonic() - self.last_touch_at)
        if not force and delay > 0:
            await asyncio.sleep(delay)
        await self.hid.send_touchscreen(state, *self.position, service_id=self.touch_id)
        self.last_touch_at = time.monotonic()

    async def release(self, *, force=False):
        await self.touch_report(TOUCHSCREEN_STATE_RELEASE, force=force)
        self.pressed = False

    async def key(self, usages):
        modifiers = tuple(code for code in usages if 0xE0 <= code <= 0xE7)
        try:
            # dtuhidd expands a bitmap in usage order: sending Cmd+V in one
            # frame can deliver V before Cmd. Stage modifiers separately.
            if modifiers:
                await self.hid.send_keyboard(self.keyboard_id, modifiers)
                await asyncio.sleep(0.04)
            await self.hid.send_keyboard(self.keyboard_id, usages)
            await asyncio.sleep(0.04)
            if modifiers:
                await self.hid.send_keyboard(self.keyboard_id, modifiers)
                await asyncio.sleep(0.02)
        finally:
            await self.hid.send_keyboard(self.keyboard_id, ())

    async def get_clipboard(self, copy=False):
        if not self.clipboard:
            raise ValueError("clipboard_unavailable")
        if copy:
            await self.key(KEYBOARD_KEYS["copy"])
            await asyncio.sleep(0.12)
        async with BoundedPasteboard(self.rsd) as service:
            metadata = await service.get(data_policy=POLICY_ALL_PROMISED)
            if not pure_text_primary(metadata):
                return None
            snapshot = await service.get(data_policy=POLICY_PROMISE_SECONDARY)
        before = metadata.get("pasteboard", {}).get("metadata")
        after = snapshot.get("pasteboard", {}).get("metadata")
        if before != after:
            raise ValueError("clipboard_changed")
        value = snapshot_text(snapshot)
        return text_value(value) if value is not None else None

    async def set_clipboard(self, text, paste=False):
        text = text_value(text)
        if not self.clipboard:
            raise ValueError("clipboard_unavailable")
        async with BoundedPasteboard(self.rsd) as service:
            await service.set([text_item(text, utis=["public.utf8-plain-text"])])
        if await self.get_clipboard() != text:
            raise ValueError("clipboard_not_confirmed")
        if paste:
            await self.key((0xE3, 0x19))  # UIKit paste: Unicode never enters a shell.

    async def gesture(self, start, end, duration, landscape):
        for value in (*start, *end):
            number(value, 0, 1)
        number(duration, 20, 2000)
        await self.touch(*start, True, landscape)
        try:
            steps = max(1, min(120, int(duration / 16)))
            began = time.monotonic()
            for step in range(1, steps + 1):
                await asyncio.sleep(max(0, began + duration / 1000 * step / steps - time.monotonic()))
                await self.touch(start[0] + (end[0] - start[0]) * step / steps,
                                 start[1] + (end[1] - start[1]) * step / steps, True, landscape)
        finally:
            await self.release()

    async def input(self, event, landscape=False):
        if not isinstance(event, dict) or not isinstance(landscape, bool):
            raise ValueError("invalid_input")
        kind = event.get("type")
        if kind == "touch":
            action = event.get("action")
            if action not in {"down", "move", "up", "cancel"}:
                raise ValueError("invalid_input")
            if action == "move" and not self.pressed:
                return
            if action == "cancel":
                await self.release(force=True)
                return
            x, y = self.point if action == "cancel" else (event.get("x"), event.get("y"))
            await self.touch(x, y, action in {"down", "move"}, landscape)
        elif kind in {"tap", "long_press"}:
            duration = 30 if kind == "tap" else number(event.get("durationMs", 600), 500, 2000)
            point = (event.get("x"), event.get("y"))
            await self.gesture(point, point, duration, landscape)
        elif kind == "swipe":
            await self.gesture((event.get("fromX"), event.get("fromY")), (event.get("toX"), event.get("toY")),
                               number(event.get("durationMs", 180), 40, 2000), landscape)
        elif kind == "scroll":
            dx = max(-0.4, min(0.4, number(event.get("deltaX", 0), -10000, 10000) / 500))
            dy = max(-0.4, min(0.4, number(event.get("deltaY", 0), -10000, 10000) / 500))
            if dx or dy:
                await self.gesture((.5 + dx/2, .5 + dy/2), (.5 - dx/2, .5 - dy/2), 160, landscape)
        elif kind == "key" and event.get("key") in KEYBOARD_KEYS:
            await self.key(KEYBOARD_KEYS[event["key"]])
        elif kind == "key" and event.get("key") in BUTTONS and self.buttons:
            usage = BUTTONS[event["key"]]
            try:
                await self.buttons.send_button(0x0C, usage, HID_BUTTON_STATE_DOWN)
                await asyncio.sleep(0.025)
            finally:
                await self.buttons.send_button(0x0C, usage, HID_BUTTON_STATE_UP)
        elif kind == "text":
            await self.set_clipboard(event.get("text"), paste=True)
        else:
            raise ValueError("unsupported_input")

    async def close(self):
        self.ready = False
        if self.hid:
            if self.pressed:
                with suppress(Exception):
                    await asyncio.wait_for(self.release(force=True), 0.8)
            if self.keyboard_id:
                with suppress(Exception):
                    await asyncio.wait_for(self.hid.send_keyboard(self.keyboard_id, ()), 0.8)
        with suppress(Exception):
            await asyncio.wait_for(self.stack.aclose(), 3)


async def serve():
    stop = asyncio.Event()
    queue = asyncio.Queue(maxsize=8)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    reader = asyncio.StreamReader(limit=MAX_LINE_BYTES)
    protocol = asyncio.StreamReaderProtocol(reader)
    transport, _ = await loop.connect_read_pipe(lambda: protocol, sys.stdin.buffer)

    async def consume():
        try:
            while line := await reader.readline():
                if len(line) > MAX_LINE_BYTES:
                    raise ValueError("invalid_input")
                request = json.loads(line)
                if not isinstance(request, dict) or not isinstance(request.get("id"), int):
                    raise ValueError("invalid_input")
                if request.get("op") == "close":
                    stop.set()
                    break
                await queue.put(request)
        finally:
            stop.set()

    reader_task = asyncio.create_task(consume())
    controller = Controller(os.environ.get("PMD_COREDEVICE_ID", ""))
    init = asyncio.create_task(asyncio.wait_for(controller.connect("--confirm-apple-personalization" in sys.argv), 105 if "--confirm-apple-personalization" in sys.argv else 25))
    stopping = asyncio.create_task(stop.wait())
    current = None
    emit({"event": "state", "phase": "starting", "ready": False})
    try:
        done, _ = await asyncio.wait((init, stopping), return_when=asyncio.FIRST_COMPLETED)
        if stopping in done:
            return
        try:
            await init
        except Exception as exc:
            emit({"event": "state", "phase": "error", "ready": False, "code": error_code(exc)})
            await controller.close()
            await stop.wait()  # Keep the safe error state visible until explicit retry/close.
            return
        while not stop.is_set():
            current = asyncio.create_task(queue.get())
            done, _ = await asyncio.wait((current, stopping), timeout=1, return_when=asyncio.FIRST_COMPLETED)
            if stopping in done:
                return
            if current not in done:
                current.cancel()
                await asyncio.gather(current, return_exceptions=True)
                await controller.aux.check_alive()
                continue
            request = current.result()
            current = None
            try:
                op = request.get("op")
                async with asyncio.timeout(3):
                    if op == "input":
                        await controller.input(request.get("event"), request.get("landscape", False))
                        result = {}
                    elif op == "clipboard_get" and isinstance(request.get("copy", False), bool):
                        result = {"text": await controller.get_clipboard(request.get("copy", False))}
                    elif op == "clipboard_set" and isinstance(request.get("paste", False), bool):
                        await controller.set_clipboard(request.get("text"), request.get("paste", False))
                        result = {}
                    else:
                        raise ValueError("invalid_input")
                emit({"id": request["id"], "ok": True, **result})
            except Exception as exc:
                emit({"id": request["id"], "ok": False, "code": error_code(exc)})
                # Timeout is ambiguous: release and retire, never replay.
                if isinstance(exc, TimeoutError):
                    raise
    except Exception as exc:
        emit({"event": "state", "phase": "error", "ready": False, "code": error_code(exc)})
        await controller.close()
        await stop.wait()
    finally:
        for task in (reader_task, init, stopping, current):
            if task:
                task.cancel()
        await asyncio.gather(*(t for t in (reader_task, init, stopping, current) if t), return_exceptions=True)
        await controller.close()
        transport.close()


def main():
    logging.disable(logging.CRITICAL)
    asyncio.run(serve())


if __name__ == "__main__":
    main()
