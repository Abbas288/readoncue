"""Stream pitch-preserving playback from the original recording."""

import asyncio
import ctypes as ct
import subprocess
from collections import deque
from contextlib import ExitStack, aclosing, asynccontextmanager

from reader_paths import ffmpeg_executable


RATE = 24_000
BLOCK_BYTES = RATE * 2 * 40 // 1000  # 40 ms of signed 16-bit mono audio


class TempoUnavailable(RuntimeError):
    """Regular playback can continue without regenerating the recording."""


async def pcm_blocks(path, start_ms, speed):
    """Seek in source time and adjust tempo before sending PCM to Windows."""
    # Decode a short lead-in to restore the MP3 bit reservoir at a seek.
    seek = max(0, start_ms - 300)
    trim = (start_ms - seek) * RATE // 1000
    filters = f"aresample={RATE},atrim=start_sample={trim},asetpts=PTS-STARTPTS"
    if speed != 1:
        filters += f",atempo={speed:g}"
    try:
        proc = await asyncio.create_subprocess_exec(
            ffmpeg_executable(), "-nostdin", "-v", "error", "-ss", f"{seek / 1000:.3f}", "-i", str(path),
            "-vn", "-af", filters, "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=subprocess.DEVNULL,
            limit=BLOCK_BYTES * 6, creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError as error:
        raise TempoUnavailable("FFmpeg could not start") from error
    try:
        while True:
            try:
                block = await asyncio.wait_for(proc.stdout.readexactly(BLOCK_BYTES), timeout=5)
            except asyncio.IncompleteReadError as end:
                if end.partial:
                    yield end.partial
                break
            except TimeoutError as error:
                raise TempoUnavailable("FFmpeg stopped producing audio") from error
            yield block
        if await proc.wait():
            raise TempoUnavailable("FFmpeg could not process the recording")
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        # A full pipe can block wait() even after the child has exited.
        await proc.stdout.read()
        await proc.wait()


class _Format(ct.Structure):
    _pack_ = 1
    _fields_ = [("tag", ct.c_ushort), ("channels", ct.c_ushort), ("rate", ct.c_uint),
                ("bytes_per_second", ct.c_uint), ("alignment", ct.c_ushort),
                ("bits", ct.c_ushort), ("extra", ct.c_ushort)]


class _Header(ct.Structure):
    _fields_ = [("data", ct.c_void_p), ("length", ct.c_uint), ("recorded", ct.c_uint),
                ("user", ct.c_size_t), ("flags", ct.c_uint), ("loops", ct.c_uint),
                ("next", ct.c_void_p), ("reserved", ct.c_size_t)]


class _Time(ct.Structure):
    _fields_ = [("unit", ct.c_uint), ("value", ct.c_uint), ("unused", ct.c_uint)]


_winmm = ct.WinDLL("winmm")
_winmm.waveOutOpen.argtypes = [ct.POINTER(ct.c_void_p), ct.c_uint, ct.POINTER(_Format),
                               ct.c_size_t, ct.c_size_t, ct.c_uint]
_winmm.waveOutGetPosition.argtypes = [ct.c_void_p, ct.POINTER(_Time), ct.c_uint]
for _name in ("waveOutWrite", "waveOutPrepareHeader", "waveOutUnprepareHeader"):
    getattr(_winmm, _name).argtypes = [ct.c_void_p, ct.POINTER(_Header), ct.c_uint]
for _name in ("waveOutPause", "waveOutRestart", "waveOutReset", "waveOutClose"):
    getattr(_winmm, _name).argtypes = [ct.c_void_p]


def _check(result):
    if result:
        raise TempoUnavailable(f"Windows audio error {result}")


class WaveOutput:
    """Keep the Windows device and its pending buffers on the playback loop."""

    def __init__(self):
        self.device = ct.c_void_p()
        self.pending = deque()
        self.started = False

    def __enter__(self):
        fmt = _Format(1, 1, RATE, RATE * 2, 2, 16, 0)
        _check(_winmm.waveOutOpen(ct.byref(self.device), 0xFFFFFFFF, ct.byref(fmt), 0, 0, 0))
        return self

    def elapsed_ms(self):
        if not self.started:
            return 0
        stamp = _Time(2)  # Request TIME_SAMPLES. Drivers may return milliseconds or bytes.
        _check(_winmm.waveOutGetPosition(self.device, ct.byref(stamp), ct.sizeof(stamp)))
        units_per_second = {1: 1000, 2: RATE, 4: RATE * 2}.get(stamp.unit)
        if units_per_second is None:
            raise TempoUnavailable("Unknown playback clock")
        return stamp.value * 1000 / units_per_second

    def pause(self, paused):
        command = _winmm.waveOutPause if paused else _winmm.waveOutRestart
        _check(command(self.device))

    def _write(self, data):
        buf = ct.create_string_buffer(data, len(data))
        header = _Header(ct.addressof(buf), len(data))
        _check(_winmm.waveOutPrepareHeader(self.device, ct.byref(header), ct.sizeof(header)))
        self.pending.append((header, buf))  # Keep both objects alive until WHDR_DONE.
        _check(_winmm.waveOutWrite(self.device, ct.byref(header), ct.sizeof(header)))
        self.started = True

    def _drain(self, reset=False):
        while self.pending:
            header = self.pending[0][0]
            if not reset and not header.flags & 1:
                break
            _check(_winmm.waveOutUnprepareHeader(self.device, ct.byref(header), ct.sizeof(header)))
            self.pending.popleft()
        return len(self.pending)

    async def pump(self, blocks):
        async with aclosing(blocks):
            async for block in blocks:
                while self._drain() >= 6:
                    await asyncio.sleep(.01)
                self._write(block)
        while self._drain():
            await asyncio.sleep(.01)

    def reset(self):
        _check(_winmm.waveOutReset(self.device))
        self._drain(reset=True)
        self.started = False

    def __exit__(self, *exc):
        try:
            if self.pending:
                self.reset()
        finally:
            _check(_winmm.waveOutClose(self.device))


class Playback:
    """Share one Windows output across the clips and seeks in a recording."""

    def __init__(self):
        self.stack = ExitStack()
        self.opening = None
        self.staged = None
        self.active = False
        self.recording = None

    def start_opening(self):
        if self.opening is None:
            self.opening = asyncio.create_task(asyncio.to_thread(self.stack.enter_context, WaveOutput()))

    async def discard(self):
        if self.staged is not None:
            _, _, blocks, first = self.staged
            self.staged = None
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            await blocks.aclose()

    def _matches(self, path, position, speed):
        # A long seek while the device is opening should seek the MP3 directly.
        key, origin, _, _ = self.staged
        return key == (path, speed) and 0 <= position - origin <= 3000

    async def prime(self, path, position, speed):
        """Start the incoming decoder while the previous speed is still playing."""
        self.start_opening()
        if self.staged and not self._matches(path, position, speed):
            await self.discard()
        if self.staged is None:
            blocks = pcm_blocks(path, position, speed)
            first = asyncio.create_task(anext(blocks, b""))
            self.staged = (path, speed), position, blocks, first
        return self.opening.done() and self.staged[3].done()

    async def blocks(self, path, position, speed):
        if self.staged and not self._matches(path, position, speed):
            await self.discard()
        if not self.staged:
            async with aclosing(pcm_blocks(path, position, speed)) as rest:
                async for block in rest:
                    yield block
            return
        _, origin, rest, first = self.staged
        self.staged = None
        # Convert only the overlap into output samples, leaving navigation in source time.
        skip = 2 * round((position - origin) * RATE / (1000 * speed))
        async with aclosing(rest):
            block = await first
            while block:
                if skip < len(block):
                    yield block[skip:]
                skip = max(0, skip - len(block))
                block = await anext(rest, b"")

    @asynccontextmanager
    async def output(self):
        self.start_opening()
        device = await asyncio.shield(self.opening)
        self.active = True
        try:
            yield device
        finally:
            device.reset()

    async def close(self):
        await self.discard()
        if self.opening is not None:
            # Opening can finish after the user has already switched sources.
            await asyncio.gather(self.opening, return_exceptions=True)
            self.stack.close()
