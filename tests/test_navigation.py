import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from pathlib import Path
from test_support import gui


async def wait_for_playback(condition):
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(.005)


class Navigation(unittest.IsolatedAsyncioTestCase):
    async def test_new_response_and_restart_begin_at_zero(self):
        sp = gui["Player"]()
        with patch.object(sp, "_start_engine"):
            for text, timestamp, restart in [("New response", 1, False), ("Sample", 2, False), ("Sample", 1, True)]:
                sp.start_playback("Sample", "A", 1)
                sp.seek_to(12000)
                sp.leave_source()
                if restart:
                    sp.forget_position("A")
                sp.start_playback(text, "A", timestamp)
                self.assertEqual(sp.playback_time(), (0, None))

    async def test_old_playback_does_not_consume_new_seek(self):
        sp = gui["Player"]()
        waiting = asyncio.Event()
        async def playlist(*args):
            waiting.set()
            await asyncio.sleep(5)
            yield Path("sample.mp3")
        sp._playlist = playlist
        finished = asyncio.get_running_loop().create_future()
        job = asyncio.create_task(sp._run_playback(0, None, finished, {}, None))
        await waiting.wait()
        with patch.object(sp, "_start_engine"):
            sp.start_playback("New response", "B", 2)
            sp.jump_by(10)
        await asyncio.wait_for(job, 1)
        self.assertEqual(sp._jump_ms, 10000)

    async def test_paused_skip_past_end_keeps_last_position_and_allows_rewind(self):
        for preparing in (False, True):
            with self.subTest(preparing=preparing), tempfile.TemporaryDirectory() as folder:
                sp = gui["Player"]()
                sp._state, sp._paused, sp._source = "playing", True, "A"
                clip = Path(folder) / "short.mp3"
                clip.write_bytes(bytes(48000))
                result = asyncio.get_running_loop().create_future()
                ready = asyncio.Event()
                result.add_done_callback(lambda _: ready.set())
                if not preparing:
                    result.set_result(clip)
                commands = []

                def mci(row):
                    commands.append(row)
                    if row.endswith(" length"):
                        return "8000"
                    if row.endswith(" position"):
                        return "0"
                    return ""

                with patch.object(gui["reader_hook"], "mci", mci):
                    request = gui["AudioRequest"]("A", 1, "Sample")
                    job = asyncio.create_task(sp._run_playback(0, request, result, {0: [clip]}, ready))
                    try:
                        await wait_for_playback(lambda: any(c.startswith("open ") for c in commands))
                        sp.jump_by(10)
                        if preparing:
                            await wait_for_playback(lambda: any(c.startswith("close ") for c in commands))
                            result.set_result(clip)
                        await wait_for_playback(lambda: job.done() or "seek reader0_0 to 7999" in commands)
                        self.assertEqual(sp.state, "paused")
                        self.assertEqual(sp.playback_time(), (7999, 8000))
                        sp.jump_by(-10)
                        await wait_for_playback(lambda: "seek reader0_0 to 0" in commands)
                        self.assertEqual(sp.playback_time(), (0, 8000))
                        self.assertFalse(any(c.startswith("play ") for c in commands))
                    finally:
                        sp.stop()
                        await job

    async def test_paused_timeline_across_clip_boundaries(self):
        sp = gui["Player"]()
        sp._state, sp._paused, sp._source = "playing", True, "A"
        commands = []
        def mci(row):
            commands.append(row)
            if row.endswith(" length"):
                return "8000"
            if row.endswith(" mode"):
                return "playing"
            if row.endswith(" position"):
                return "0"
            return ""
        with tempfile.TemporaryDirectory() as folder, patch.object(gui["reader_hook"], "mci", mci):
            file = Path(folder) / "clip.mp3"
            file.write_bytes(bytes(48000))
            combined = Path(folder) / "combined.mp3"
            combined.write_bytes(bytes(144000))
            finished = asyncio.get_running_loop().create_future()
            async def playlist(*args):
                for _ in range(3):
                    yield file
            sp._playlist = playlist
            job = asyncio.create_task(sp._run_playback(0, gui["AudioRequest"]("A", 1, "Sample"), finished, {}, None))
            try:
                await wait_for_playback(lambda: any(c.startswith("open ") for c in commands))
                self.assertEqual(sp.playback_time(), (0, None))
                finished.set_result(combined)
                await wait_for_playback(lambda: sp.playback_time()[1] is not None)
                self.assertEqual(sp.playback_time(), (0, 24000))
                sp.seek_to(18500)
                await wait_for_playback(lambda: "seek reader0_2 to 2500" in commands)
                self.assertIn("seek reader0_2 to 2500", commands)
                self.assertEqual(sp.playback_time(), (18500, 24000))
                sp.seek_to(3000)
                await wait_for_playback(lambda: "seek reader0_0 to 3000" in commands)
                self.assertIn("seek reader0_0 to 3000", commands)
                self.assertFalse(any(c.startswith("open ") and c.endswith("reader0_1") for c in commands))
                self.assertFalse(any(c.startswith("play ") for c in commands))
                self.assertEqual(sp.state, "paused")
            finally:
                sp.stop()
                await job
            self.assertEqual(sp.playback_time(), (0, None))

    async def test_seek_forward_and_backward_across_clip_boundary(self):
        sp=gui["Player"]()
        sp._state="playing"
        def mci(row):
            if row.endswith(" position"):
                return "3500"
            if row.endswith(" length"):
                return "8000"
            return ""
        with patch.object(gui["reader_hook"],"mci",mci):
            sp.jump_by(10)
            self.assertEqual(await sp._play_clip(0,Path("1.mp3"),0,None),(1,5500))
            sp.jump_by(-10)
            self.assertEqual(await sp._play_clip(0,Path("2.mp3"),1,None,5500),(-1,-4500))

    async def test_paused_seek_and_speed(self):
        sp=gui["Player"]()
        sp._state="playing"
        sp.toggle_pause()
        sp.jump_by(10)
        sp.set_speed(1.5)
        async def sample(*args):
            yield bytes(1920)

        with patch.object(gui["tempo_audio"], "pcm_blocks", sample), patch.object(gui["reader_hook"], "mci") as mci, patch.dict(
                gui, mp3_duration=lambda _: 20000), patch.object(gui["tempo_audio"], "WaveOutput") as output:
            path = Path("1.mp3")
            device = output.return_value.__enter__.return_value
            device.pump = AsyncMock()
            device.elapsed_ms.return_value = 0
            stream = gui["tempo_audio"].Playback()
            job = asyncio.create_task(sp._play_clip(0, path, 0, None, stream=stream))
            try:
                await wait_for_playback(lambda: sp._position == 10000)
                output.assert_not_called()
                sp.toggle_pause()
                self.assertTrue(await asyncio.wait_for(job, 2))
                device.pump.assert_awaited_once()
                self.assertEqual(sp.playback_time()[0], 10000)
                self.assertEqual(sp.speed, 1.5)
                mci.assert_not_called()
            finally:
                sp.stop()
                await asyncio.gather(job, return_exceptions=True)
                await stream.close()
