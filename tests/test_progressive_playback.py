import asyncio
import gc
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from audio_fakes import FakeAudio, gui, hook, audio_request, wait_until


class ProgressivePlayback(unittest.TestCase):
    def test_seek_range_follows_partially_prefetched_recording(self):
        gc.collect()
        audio = FakeAudio()
        release = [threading.Event(), threading.Event()]
        commands = []

        async def synthesize(text, path):
            if text != "one":
                gate = release[0 if text == "two" else 1]
                while not gate.is_set():
                    await asyncio.sleep(.01)
            path.write_bytes(bytes(48000))

        def mci(command):
            commands.append(command)
            if command.endswith(" length"):
                return "8000"
            if command.endswith(" position"):
                return "0"
            return audio.mci(command)

        with tempfile.TemporaryDirectory() as root, patch.dict(gui, AUDIO_CACHE=Path(root)/"cache"), patch.multiple(
                hook, TMP=Path(root), LOG_FILE=Path(root)/"log", synthesize=synthesize, split_text=str.split, mci=mci):
            player = gui["Player"]()
            request = audio_request("A", 1, "one two three")
            try:
                player.prefetch({"A": request})
                wait_until(lambda: player.prefetch_state(request) == "playable")
                player.start_playback(request.text, "A", 1)
                wait_until(lambda: player.state == "playing")
                player.toggle_pause()
                wait_until(lambda: audio.state == "paused")
                self.assertEqual(player.seek_range(), (0, 8000, False))
                release[0].set()
                wait_until(lambda: player.seek_range() == (0, 16000, False))
                player.seek_to(12000)
                wait_until(lambda: any(c.startswith("seek ") and c.endswith("_1 to 4000") for c in commands))
                self.assertEqual(player.state, "paused")
                release[1].set()
                wait_until(lambda: player.seek_range() == (12000, 24000, True))
                player.stop()
                self.assertEqual(player.seek_range(), (0, None, False))
            finally:
                for event in release:
                    event.set()
                player.shutdown()

    def test_play_preempts_queued_prefetch_without_waiting_for_other_tabs(self):
        gc.collect()
        started = []
        release = threading.Event()
        audio = FakeAudio()
        async def synthesize(text, path):
            started.append(text)
            if text != "D":
                while not release.is_set():
                    await asyncio.sleep(.01)
            path.write_bytes(text.encode())

        with tempfile.TemporaryDirectory() as root, patch.dict(gui, AUDIO_CACHE=Path(root)/"cache"), patch.multiple(
                hook, TMP=Path(root), LOG_FILE=Path(root)/"log", synthesize=synthesize, mci=audio.mci):
            player = gui["Player"]()
            try:
                player.prefetch({key: audio_request(key, 1, key) for key in "ABCD"})
                wait_until(lambda: len(started) >= 2)
                player.start_playback("D", "D", 1)
                wait_until(lambda: player.state == "playing" or "C" in started)
                self.assertEqual(started, ["A", "B", "D"])
                self.assertEqual(audio.played[0][1], b"D")
                release.set()
                wait_until(lambda: "C" in started)
            finally:
                release.set()
                player.shutdown()

    def test_reuse_completed_audio_after_tab_switch(self):
        gc.collect()
        audio = FakeAudio()
        parts, jump = [], []
        async def synthesis(text, file):
            parts.append(text)
            file.write_bytes(bytes(60000))
        def mci(row):
            if row.endswith(" length"):
                return "10000"
            if row.endswith(" position"):
                return "3700"
            if row.startswith("seek "):
                jump.append(row)
            return audio.mci(row)
        with tempfile.TemporaryDirectory() as root, patch.dict(gui, AUDIO_CACHE=Path(root)/"cache"), patch.multiple(
                hook, TMP=Path(root), LOG_FILE=Path(root)/"test.log", synthesize=synthesis, mci=mci):
            sp = gui["Player"]()
            try:
                for source in ("A", "B"):
                    sp.start_playback(source, source, 1)
                    wait_until(lambda: sp.playback_time() == (3700, 10000) and sp.state == "playing")
                    sp.leave_source()
                sp.start_playback("A", "A", 1)
                wait_until(lambda: sp.state == "playing")
                self.assertEqual(parts, ["A", "B"])
                self.assertTrue(jump[-1].endswith(" to 3700"))
            finally:
                sp.shutdown()

    def test_play_during_prefetch_and_pause(self):
        gc.collect()  # Release earlier Tk fixtures on the main thread.
        audio = FakeAudio()
        last = threading.Event()
        first = threading.Event()
        text = "First part. Second part. Third part."
        parts = text.split(". ")
        seeks = []
        def mci(command):
            if command.endswith(" length"):
                return str(gui["mp3_duration"](audio.current_item))
            if command.startswith("seek "):
                seeks.append(int(command.split()[-1]))
            return audio.mci(command)

        async def synthesis(bit, file):
            if bit == parts[0]:
                first.set()
            if bit == parts[1]:
                while not last.is_set():
                    await asyncio.sleep(.01)
            file.write_bytes(bit.encode() * 6)  # Six bytes per millisecond.

        with tempfile.TemporaryDirectory() as root, patch.multiple(hook, TMP=Path(root), LOG_FILE=Path(root)/"test.log"), patch.dict(gui, AUDIO_CACHE=Path(root)/"cache"), patch.multiple(hook, split_text=lambda _: parts, synthesize=synthesis, mci=mci):
            sp = gui["Player"]()
            job = audio_request("test", 1, text)
            try:
                sp.prefetch({"test": job}, {"test"})
                self.assertTrue(first.wait(10), (Path(root)/"test.log").read_bytes() if (Path(root)/"test.log").exists() else sp.status())
                sp.start_playback(text, "test", 1)
                wait_until(lambda: len(audio.played) == 1, seconds=2)
                sp.toggle_pause()
                wait_until(lambda: audio.state == "paused")
                last.set()
                wait_until(lambda: sp.prefetch_state(job) == "ready")
                self.assertEqual(len(audio.played), 1)
                sp.toggle_pause()
                wait_until(lambda: audio.state == "playing")
                audio.allow_finish.set()
                wait_until(lambda: sp.state == "idle")
                self.assertEqual(len(audio.played), 2)
                self.assertEqual(seeks, [len(parts[0])])
                intro, combined = [data for _, data in audio.played]
                self.assertEqual(intro + combined[seeks[0]*6:], b"".join(bit.encode()*6 for bit in parts))
            finally:
                last.set()
                sp.shutdown()

if __name__ == "__main__":
    unittest.main()
