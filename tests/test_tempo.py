import asyncio
import subprocess
import tempfile
import unittest
import wave
from array import array
from contextlib import aclosing
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from test_support import gui
from test_navigation import wait_for_playback


class ClockOutput:
    def __init__(self):
        self.started = self.paused = False
        self.elapsed = 0
        self.calls = []
        self.closed = 0
        self.resets = 0

    def __enter__(self):
        self.started = self.paused = False
        self.elapsed = 0
        return self

    def __exit__(self, *exc):
        self.closed += 1

    def reset(self):
        self.started = self.paused = False
        self.elapsed = 0
        self.resets += 1

    async def pump(self, blocks):
        async with aclosing(blocks):
            await anext(blocks, None)
        self.started = True
        await asyncio.sleep(30)

    def elapsed_ms(self):
        return self.elapsed

    def pause(self, value):
        self.paused = value


class LiveTempo(unittest.IsolatedAsyncioTestCase):
    async def test_next_clip_is_primed_without_repeating_the_intro(self):
        p = self.player
        p.set_speed(1.5)
        req = gui["AudioRequest"]("A", 1, "Sample")
        ready = asyncio.get_running_loop().create_future()
        intro, tail, full = map(Path, ("start.mp3", "end.mp3", "full.mp3"))
        clips = {0: [intro], 1: [tail]}
        opened = []
        release = asyncio.Event()

        async def sample(path, start, speed):
            opened.append((path, start, speed))
            yield bytes(1920)

        async def pump(blocks):
            async with aclosing(blocks):
                await anext(blocks)
                self.device.started = True
                await release.wait()

        with patch.object(gui["tempo_audio"], "pcm_blocks", sample), patch.object(
                self.device, "pump", pump), patch.dict(gui, mp3_duration=lambda f: 12000 if f == full else 6000):
            job = asyncio.create_task(p._run_playback(0, req, ready, clips, asyncio.Event()))
            try:
                await wait_for_playback(lambda: p.state == "playing")
                ready.set_result(full)
                self.device.elapsed = 3500
                await asyncio.sleep(.2)
                self.assertEqual(opened, [(intro, 0, 1.5), (full, 6000, 1.5)])
                self.assertEqual(len(self.device.calls), 1)
                release.set()
                await asyncio.wait_for(job, 2)
                self.assertEqual(opened, self.device.calls)
                self.assertEqual(len(opened), 2)
                self.assertEqual(p.state, "idle")
            finally:
                release.set()
                p.stop()
                await job

    def setUp(self):
        self.player = gui["Player"]()
        self.player._state, self.player._source = "loading", "A"
        self.path = Path("sample.mp3")
        self.device = ClockOutput()
        self.commands = []
        self.enterContext(patch.object(gui["tempo_audio"], "WaveOutput", return_value=self.device))
        audio = gui["tempo_audio"]
        get_blocks = audio.Playback.blocks

        def capture(session, path, start, speed):
            self.device.calls.append((path, start, speed))
            return get_blocks(session, path, start, speed)

        async def sample(*args):
            yield bytes(1920)

        self.enterContext(patch.object(audio.Playback, "blocks", capture))
        self.enterContext(patch.object(audio, "pcm_blocks", sample))
        self.enterContext(patch.object(gui["reader_hook"], "mci", self.mci))
        self.enterContext(patch.dict(gui, mp3_duration=lambda _: 30000))

    def mci(self, command):
        self.commands.append(command)
        if command.endswith(" length"):
            return "30000"
        if command.endswith(" mode"):
            return "playing"
        if command.endswith(" position"):
            return "3500"
        return ""

    async def run_player(self):
        req = gui["AudioRequest"]("A", 1, "Sample")
        ready = asyncio.get_running_loop().create_future()
        ready.set_result(self.path)
        await self.player._run_playback(0, req, ready, {}, asyncio.Event())

    async def test_old_speed_keeps_playing_until_new_audio_is_ready(self):
        p, device = self.player, self.device
        gate = asyncio.Event()
        warming = asyncio.Event()

        async def blocks(path, start, speed):
            if speed == 1.75:
                warming.set()
                await gate.wait()
            yield bytes(1920)

        with patch.object(gui["tempo_audio"], "pcm_blocks", blocks):
            p.set_speed(1.25)
            job = asyncio.create_task(self.run_player())
            try:
                await wait_for_playback(lambda: p.state == "playing")
                device.elapsed = 1000
                p.set_speed(1.75)
                await wait_for_playback(lambda: warming.is_set() or device.resets)
                self.assertFalse(device.paused)
                self.assertEqual(device.resets, 0)
                device.elapsed = 1200
                await wait_for_playback(lambda: p.playback_time()[0] == 1500)
                gate.set()
                await wait_for_playback(lambda: len(device.calls) == 2)
                self.assertEqual(device.calls[-1], (self.path, 1500, 1.75))
            finally:
                gate.set()
                p.stop()
                await job

    async def test_live_speed_change_preserves_heard_position_pause_and_seek(self):
        p, device = self.player, self.device
        with patch.object(gui["reader_hook"], "synthesize") as synthesize:
            job = asyncio.create_task(self.run_player())
            try:
                await wait_for_playback(lambda: p.state == "playing")
                p.set_speed(2)
                await wait_for_playback(lambda: device.calls or any(" speed " in c for c in self.commands))
                self.assertFalse(any(" speed " in c for c in self.commands))
                self.assertEqual(device.calls, [(self.path, 3500, 2)])
                device.elapsed = 1000
                await wait_for_playback(lambda: p.playback_time()[0] > 3500)
                self.assertEqual(p.playback_time()[0], 5500)
                p.toggle_pause()
                await wait_for_playback(lambda: device.paused)
                p.set_speed(.75)
                await asyncio.sleep(.08)
                self.assertEqual(p.playback_time()[0], 5500)
                self.assertEqual(len(device.calls), 1)
                p.toggle_pause()
                await wait_for_playback(lambda: len(device.calls) == 2)
                self.assertEqual(device.calls[-1], (self.path, 5500, .75))
                device.elapsed = 2000
                await wait_for_playback(lambda: p.playback_time()[0] == 7000)
                p.jump_by(10)
                await wait_for_playback(lambda: len(device.calls) == 3)
                self.assertEqual(device.calls[-1], (self.path, 17000, .75))
                p.set_speed(1)
                await wait_for_playback(lambda: len(device.calls) == 4 or "seek reader0_0 to 17000" in self.commands)
                self.assertEqual(device.calls[-1], (self.path, 17000, 1))
                self.assertEqual(self.commands.count("play reader0_0"), 1)
                self.assertEqual(device.closed, 0)
                self.assertEqual(device.resets, 3)
                synthesize.assert_not_called()
            finally:
                p.stop()
                await job
            self.assertEqual(device.closed, 1)

    async def test_device_can_open_while_waiting_for_the_first_clip(self):
        req = gui["AudioRequest"]("A", 1, "Sample")
        ready = asyncio.get_running_loop().create_future()
        self.player.set_speed(1.5)
        with patch.object(gui["tempo_audio"], "WaveOutput", return_value=self.device) as create:
            job = asyncio.create_task(self.player._run_playback(0, req, ready, {}, asyncio.Event()))
            try:
                await asyncio.sleep(.1)
                create.assert_called_once()
                self.assertFalse(self.device.calls)
            finally:
                self.player.stop()
                await job
            self.assertEqual(self.device.closed, 1)

    async def test_unavailable_decoder_returns_to_normal_speed_at_the_same_position(self):
        self.player.set_speed(1.75)
        self.player.seek_to(4400)
        failure = gui["tempo_audio"].TempoUnavailable("Could not open device")
        with patch.object(self.device, "pump", side_effect=failure), patch.object(gui["reader_hook"], "log"):
            job = asyncio.create_task(self.run_player())
            try:
                await wait_for_playback(lambda: self.player.state != "loading" or job.done())
                self.assertEqual(self.player.state, "playing")
                self.assertEqual(self.player.speed, 1)
                self.assertIn("seek reader0_0 to 4400", self.commands)
                self.assertFalse(self.player._invalid_audio)
            finally:
                self.player.stop()
                await job



class FFmpegLocation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Read on Cue"
        self.enterContext(patch.object(gui["reader_paths"], "DATA_DIR", root))
        self.exe = root / "tools" / "ffmpeg.exe"
        self.exe.parent.mkdir(parents=True)
        self.clip = root / "sample.mp3"
        self.spawn = self.enterContext(patch.object(asyncio, "create_subprocess_exec", side_effect=OSError()))

    def test_existing_installs_fall_back_to_path_without_a_binary(self):
        resolve = gui["reader_paths"].ffmpeg_executable
        self.assertEqual(resolve(), "ffmpeg")
        self.exe.mkdir()
        self.assertEqual(resolve(), "ffmpeg")

    async def test_piper_encodes_with_installed_ffmpeg(self):
        self.exe.touch()
        session = gui["reader_hook"].PiperSession()
        session.process = Mock()
        session.process.stdin.drain = AsyncMock()
        session.process.stdout.readline = AsyncMock(return_value=b"ready")
        self.clip.with_suffix(".wav").write_bytes(b"sample")
        with self.assertRaises(OSError):
            await session.write_clip("Sample", self.clip)
        self.assertEqual(self.spawn.await_args.args[0], str(self.exe))

    async def test_tempo_decodes_with_installed_ffmpeg(self):
        self.exe.touch()
        audio = gui["tempo_audio"]
        with self.assertRaises(audio.TempoUnavailable):
            await anext(audio.pcm_blocks(self.clip, 0, 1.5))
        self.assertEqual(self.spawn.await_args.args[0], str(self.exe))


class TempoAudio(unittest.IsolatedAsyncioTestCase):
    async def test_seek_during_startup_does_not_decode_minutes_of_skipped_audio(self):
        audio = gui["tempo_audio"]
        session = audio.Playback()
        path = Path("sample.mp3")
        offsets = []

        async def blocks(file, start, speed):
            offsets.append(start)
            yield bytes(1920)

        with patch.object(audio, "WaveOutput"), patch.object(audio, "pcm_blocks", blocks):
            try:
                await session.prime(path, 0, 1.5)
                await asyncio.sleep(.01)
                await session.prime(path, 120000, 1.5)
                data = [block async for block in session.blocks(path, 120000, 1.5)]
                self.assertEqual(offsets, [0, 120000])
                self.assertEqual(data, [bytes(1920)])
            finally:
                await session.close()

    async def test_warm_decoder_skips_audio_already_heard_at_the_previous_speed(self):
        audio = gui["tempo_audio"]
        session = audio.Playback()
        path = Path("sample.mp3")
        raw = bytes(range(250)) * 30

        async def blocks(*args):
            for n in range(0, len(raw), 1920):
                yield raw[n:n+1920]

        with patch.object(audio, "WaveOutput"), patch.object(audio, "pcm_blocks", blocks):
            try:
                await session.prime(path, 3000, 1.5)
                data = b"".join([b async for b in session.blocks(path, 3100, 1.5)])
                self.assertEqual(data, raw[3200:])  # 100 ms / 1.5 at 24 kHz, 16-bit mono.
            finally:
                await session.close()

    async def test_output_limits_pending_audio_and_releases_it_on_stop(self):
        audio = gui["tempo_audio"]
        winmm = Mock()
        for name in ("Open", "PrepareHeader", "Write", "UnprepareHeader", "Reset", "Close", "Pause", "Restart"):
            getattr(winmm, "waveOut" + name).return_value = 0

        def position(device, ptr, size):
            ptr._obj.value = 2400
            return 0

        async def blocks(*args):
            for _ in range(50):
                yield bytes(audio.BLOCK_BYTES)

        winmm.waveOutGetPosition.side_effect = position
        with patch.object(audio, "_winmm", winmm), patch.object(audio, "pcm_blocks", blocks):
            with audio.WaveOutput() as output:
                task = asyncio.create_task(output.pump(blocks()))
                try:
                    await asyncio.sleep(.05)
                    self.assertEqual(winmm.waveOutWrite.call_count, 6)
                    self.assertEqual(output.elapsed_ms(), 100)
                    output.pause(True)
                    output.pause(False)
                    winmm.waveOutPause.assert_called_once()
                    winmm.waveOutRestart.assert_called_once()
                    winmm.waveOutWrite.call_args_list[0].args[1]._obj.flags |= 1
                    await asyncio.sleep(.05)
                    self.assertEqual(winmm.waveOutWrite.call_count, 7)
                    winmm.waveOutUnprepareHeader.assert_called_once()
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            winmm.waveOutReset.assert_called_once()
            self.assertEqual(winmm.waveOutUnprepareHeader.call_count, 7)
            winmm.waveOutClose.assert_called_once()

    async def test_real_audio_keeps_pitch_at_every_speed_and_after_seeking(self):
        # Use the same MP3 format as the local voices, with a known pitch.
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test tone.mp3"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:sample_rate=24000:duration=4", "-b:a", "48k",
                            "-write_xing", "0", "-id3v2_version", "0", str(path)],
                           check=True, creationflags=subprocess.CREATE_NO_WINDOW)
            for speed in gui["SPEEDS"]:
                with self.subTest(speed=speed):
                    audio = gui["tempo_audio"]
                    samples = array("h")
                    async for block in audio.pcm_blocks(path, 1000, speed):
                        samples.frombytes(block)
                    self.assertAlmostEqual(len(samples) / 24000, 3 / speed, delta=.11)
                    middle = samples[6000:-6000]
                    cycles = sum(a < 0 <= b for a, b in zip(middle, middle[1:]))
                    self.assertAlmostEqual(cycles * 24000 / len(middle), 440, delta=3)

    async def test_stopping_a_long_recording_terminates_the_decoder(self):
        audio = gui["tempo_audio"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "long.wav"
            with wave.open(str(path), "wb") as file:
                file.setparams((1, 2, 24000, 0, "NONE", ""))
                file.writeframes(bytes(24000 * 2 * 60))
            launch = asyncio.create_subprocess_exec
            processes = []

            async def capture(*args, **kwargs):
                proc = await launch(*args, **kwargs)
                processes.append(proc)
                return proc

            with patch.object(asyncio, "create_subprocess_exec", capture):
                async with asyncio.timeout(5), aclosing(audio.pcm_blocks(path, 0, .75)) as blocks:
                    self.assertTrue(await anext(blocks))
                    self.assertIsNone(processes[0].returncode)
                    await asyncio.sleep(.1)
            self.assertIsNotNone(processes[0].returncode)
