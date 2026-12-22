import asyncio
import gc
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from audio_fakes import FakeAudio, gui, hook, wait_until


class Playlist(unittest.IsolatedAsyncioTestCase):
    async def test_poll_more_precisely_only_near_the_end(self):
        for position, speed, fast in ((2000, 1, False), (9950, 1, True), (9700, 1, False)):
            with self.subTest(position=position, speed=speed):
                player = gui["Player"]()
                player.set_speed(speed)
                modes = iter(("playing", "stopped"))
                def mci(command):
                    if command.endswith(" mode"):
                        return next(modes)
                    if command.endswith(" position"):
                        return str(position)
                    return ""

                with patch.object(hook, "mci", mci), patch.dict(gui, mp3_duration=lambda _: 10000), patch(
                        "asyncio.sleep") as sleep:
                    await player._play_clip(0, Path("clip.mp3"), 0, 1)
                    delay = sleep.await_args.args[0]
                    self.assertTrue(0 < delay <= .01 if fast else delay >= .05)

    async def test_preopen_the_tail_but_never_overlap_speech(self):
        for cancel, reject in ((False, False), (True, False), (False, True)):
            with self.subTest(cancel=cancel, reject=reject):
                player = gui["Player"]()
                player._state = "loading"
                request = gui["AudioRequest"]("A", 1, "Sample")
                ready = asyncio.get_running_loop().create_future()
                clips = {i: [f"part-{i}"] for i in range(3)}
                events, opened = [], {}
                active = None

                def mci(command):
                    nonlocal active
                    verb, alias, *args = command.split()
                    if verb == "open":
                        name, alias = alias.strip('"'), args[-1]
                        events.append(("open", name))
                        if reject and active:
                            raise RuntimeError("Driver permits one open file")
                        opened[alias] = name
                        if cancel and name == "full":
                            player.stop()
                    name = opened[alias]
                    if verb == "play":
                        events.append(("play", name))
                        active = name
                        if name == "part-0":
                            ready.set_result("full")
                    if verb == "status":
                        if args[0] == "length":
                            return "3000" if name == "full" else "1000"
                        if args[0] == "position":
                            return "0"
                        answer = "playing" if events[-1] == ("play", name) else "stopped"
                        events.append((answer, name))
                        return answer
                    if verb == "close":
                        events.append(("close", name))
                        del opened[alias]
                        if name == active:
                            active = None
                    return ""

                with patch.object(hook, "mci", mci), patch.object(hook, "log"), patch.dict(
                        gui, mp3_duration=lambda f: 3000 if f == "full" else 1000):
                    await asyncio.wait_for(player._run_playback(0, request, ready, clips, asyncio.Event()), 2)
                self.assertFalse(opened)
                self.assertLess(events.index(("open", "full")), events.index(("close", "part-0")))
                if cancel:
                    self.assertNotIn(("play", "full"), events)
                else:
                    self.assertLess(events.index(("close", "part-0")), events.index(("play", "full")))
                    self.assertEqual(events.count(("play", "full")), 1)

    async def test_switch_to_finished_audio_once_without_replaying_the_intro(self):
        player = gui["Player"]()
        request = gui["AudioRequest"]("A", 8, "Four paragraphs.")
        ready = asyncio.get_running_loop().create_future()
        clips = {i: [f"part-{i}"] for i in range(4)}
        played = []

        async def play(gen, file, index, modified, start, base, stream):
            played.append((file, start, base))
            if len(played) == 1:
                ready.set_result("full")
                return 1, 1500  # A skip extending past the first clip.
            return True

        with patch.object(player, "_play_clip", play), patch.dict(
                gui, mp3_duration=lambda file: 32000 if file == "full" else 8000):
            await player._run_playback(0, request, ready, clips, asyncio.Event())
        self.assertEqual(played, [("part-0", 0, 0), ("full", 9500, 0)])
        self.assertEqual(player.state, "idle")

    async def test_join_keeps_paused_absolute_seek_and_speed(self):
        player = gui["Player"]()
        player._state, player._paused = "playing", True
        player.set_speed(1.5)
        request = gui["AudioRequest"]("A", 1, "Four paragraphs.")
        ready = asyncio.get_running_loop().create_future()
        clips = {i: [f"part-{i}"] for i in range(4)}
        with patch.object(hook, "mci") as mci, patch.object(gui["tempo_audio"], "WaveOutput") as output, patch.dict(
                gui, mp3_duration=lambda file: 32000 if file == "full" else 8000):
            job = asyncio.create_task(player._run_playback(0, request, ready, clips, asyncio.Event()))
            try:
                await asyncio.sleep(.06)
                ready.set_result("full")
                player.seek_to(20000)
                await asyncio.sleep(.1)
                self.assertEqual(player.playback_time(), (20000, 32000))
                self.assertEqual(player.state, "paused")
                self.assertEqual(player.speed, 1.5)
                output.assert_not_called()
                mci.assert_not_called()
            finally:
                player.stop()
                await job

    async def test_retry_resumes_at_the_last_finished_clip(self):
        player = gui["Player"]()
        request = gui["AudioRequest"]("A", 8, "Two paragraphs.")
        result = asyncio.get_running_loop().create_future()
        result.set_exception(RuntimeError("Second clip failed"))
        with patch.object(player, "_start_engine"), patch.object(hook, "log"), patch.dict(
                gui, mp3_duration=lambda _: 8000), patch.object(player, "_play_clip", return_value=True):
            player.start_playback(request.text, "A", 8)
            await player._run_playback(player._gen, request, result, {0: ["first"]}, asyncio.Event())
            self.assertEqual(player.state, "error")
            self.assertEqual(player.saved_position("A", 8), 8000)
            player.start_playback(request.text, "A", 8)
            self.assertEqual(player.playback_time()[0], 8000)
            player.leave_source()
            player.start_playback("New response.", "A", 9)
            self.assertEqual(player.playback_time()[0], 0)

    async def test_ready_clips_survive_later_failure(self):
        for already_failed in (False, True):
            with self.subTest(already_failed=already_failed):
                result = asyncio.get_running_loop().create_future()
                clips = {0: ["first"], 1: ["second-a", "second-b"]}
                queue = gui["Player"]()._playlist(result, clips, asyncio.Event())
                played = []
                if not already_failed:
                    played.append(await anext(queue))
                result.set_exception(RuntimeError("Third clip failed"))
                with self.assertRaisesRegex(RuntimeError, "Third clip failed"):
                    async for clip in queue:
                        played.append(clip)
                self.assertEqual(played, ["first", "second-a", "second-b"])

    async def test_cancelled_playlist_does_not_play_buffered_audio(self):
        result = asyncio.get_running_loop().create_future()
        queue = gui["Player"]()._playlist(result, {0: ["first"], 1: ["second"]}, asyncio.Event())
        self.assertEqual(await anext(queue), "first")
        result.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await anext(queue)


class ClipTransition(unittest.TestCase):
    def setUp(self):
        gc.collect()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.audio = FakeAudio()
        self.audio.allow_finish.set()
        self.waiting = threading.Event()
        self.released = threading.Event()
        self.cancelled = threading.Event()
        async def synthesis(text, file):
            if text == "two":
                self.waiting.set()
                try:
                    while not self.released.is_set():
                        await asyncio.sleep(.01)
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise
            file.write_bytes(text.encode())
        self.enterContext(patch.multiple(hook, TMP=root, LOG_FILE=root/"log",
            synthesize=synthesis, mci=self.audio.mci, split_text=str.split))
        self.enterContext(patch.dict(gui, AUDIO_CACHE=root/"cache"))
        self.sp = gui["Player"]()
        self.addCleanup(self.sp.shutdown)
        self.sp.start_playback("one two three", "A", 1)
        wait_until(lambda: self.waiting.is_set() and len(self.audio.played)==1, seconds=10)
        wait_until(lambda: self.audio.current_item is None)

    def test_pause_between_clips(self):
        self.sp.toggle_pause()
        self.released.set()
        wait_until(lambda: self.audio.current_item is not None)
        self.assertEqual(self.sp.state,"paused")
        self.assertEqual(len(self.audio.played),1)
        self.sp.toggle_pause()
        wait_until(lambda:self.sp.state=="idle")
        self.assertEqual([b.decode() for _,b in self.audio.played],["one","two","three"])

    def test_switch_source_while_waiting(self):
        self.sp.start_playback("new", "B", 2)
        wait_until(lambda:self.sp.state=="idle")
        self.assertTrue(self.cancelled.wait(2))
        self.assertEqual([b.decode() for _,b in self.audio.played],["one","new"])

    def test_stop_while_waiting(self):
        self.sp.stop()
        self.assertTrue(self.cancelled.wait(2))
        self.assertEqual(self.sp.status(),("idle",None))
        self.assertEqual(len(self.audio.played),1)

if __name__=="__main__":
    unittest.main()
