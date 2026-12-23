"""Read on Cue player for desktop selections, browser text and Claude Code responses."""

import asyncio
import ctypes
import hashlib
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import tkinter as tk
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from functools import cached_property
from ctypes import wintypes
from pathlib import Path
from queue import SimpleQueue
from tkinter import font as tkfont
from tkinter import messagebox
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reader_hook
import reader_paths
import desktop_selection
from reader_paths import AUDIO_CACHE, WEB_QUEUE
import terminal_tabs as terminal
import tempo_audio
from widget_surface import MINI, NORMAL, WidgetSurface, ViewState, menu_icon_data, round_popup
from speed_wheel import SPEEDS, SpeedWheel

APP_DIR = Path(__file__).resolve().parent
APP_NAME = "Read on Cue"
PREFERENCES = reader_paths.STATE_DIR / "reader_preferences.json"
SELECTION_LIMIT = desktop_selection.LIMIT
CLIPBOARD_KEY = "web-local:clipboard"
DESKTOP_KEY = "web-local:selection"
TEMPORARY_PREFIXES = ("web-local:", "web-sofie:")


@dataclass(frozen=True)
class AudioRequest:
    source: str
    modified_at: float | None
    text: str
    language: str = "auto"

    @cached_property
    def digest(self):
        return AudioCache._hash(self.text)

    @cached_property
    def audio_key(self):
        language = reader_hook.detect_language(self.text) if self.language == "auto" else self.language
        return self.source, self.text, language


class AudioCache:
    """Keep one finished recording per source with prefetch enabled."""

    def __init__(self, root):
        self.root = root

    @staticmethod
    def _hash(text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _file(self, key):
        source, text, language = key
        prefix = reader_paths.CACHE_PREFIX if language == "sv" else reader_hook.MODELS[language] + ":"
        timing = reader_hook.SENTENCE_SILENCE[language]
        identity = f"{prefix}{reader_hook.EDGE_VOICES[language]}:{timing}\0{text}"
        return self.root / self._hash(source) / (self._hash(identity) + ".mp3")

    def load(self, key, target):
        try:
            file = self._file(key)
            if file.stat().st_size == 0:
                return False
            tmp = target.with_suffix(".tmp")
            shutil.copyfile(file, tmp)
            tmp.replace(target)
            return True
        except FileNotFoundError:
            return False
        except OSError as error:
            reader_hook.log(f"Could not read cached audio: {error!r}")
            return False

    def save(self, key, audio):
        file = self._file(key)
        tmp = file.with_suffix(".tmp")
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(audio, tmp)
            tmp.replace(file)
            self._remove_audio(file.parent, keep=file)
        except OSError as error:
            reader_hook.log(f"Could not save audio: {error!r}")
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def clean(self, cached_sources):
        keep = {self._hash(source) for source in cached_sources}
        try:
            for folder in self.root.glob("*"):
                if (folder.name not in keep and re.fullmatch(r"[a-f0-9]{64}", folder.name)
                        and not folder.is_symlink() and not folder.is_junction() and folder.is_dir()):
                    self._remove_audio(folder)
                    folder.rmdir()
        except OSError as error:
            reader_hook.log(f"Could not clear cached audio: {error!r}")

    @staticmethod
    def _remove_audio(folder, keep=None):
        for file in folder.iterdir():
            if file != keep and re.fullmatch(r"[a-f0-9]{64}\.(?:mp3|tmp)", file.name):
                file.unlink(missing_ok=True)


class SynthesisSlots:
    """Keep a slot for Play so background work cannot block every voice."""

    def __init__(self, active_key, count=3):
        self._active_key = active_key
        self._available = count
        self._reserve = int(count > 1)
        self._queue = []
        self._running = set()

    @asynccontextmanager
    async def slot(self, key, *, first_clip=True):
        ticket = asyncio.get_running_loop().create_future()
        entry = (key, ticket, first_clip)
        self._queue.append(entry)
        self.allocate()
        try:
            await ticket
            yield
        finally:
            if entry in self._queue:
                self._queue.remove(entry)
            elif ticket.done() and not ticket.cancelled():
                self._running.discard(key)
                self._available += 1
            self.allocate()

    def should_yield(self, key):
        active = self._active_key()
        if key == active:
            return False
        # Give queued sources a playable first clip, then keep voices warm for long tails.
        if any(first for _, _, first in self._queue):
            return True
        # A previous Play job may now occupy the last slot as a prefetch.
        return (not self._available and active not in self._running and
                (self._reserve or any(job == active for job, _, _ in self._queue)))

    def allocate(self):
        while self._available and self._queue:
            active = self._active_key()
            i = next((i for i, (key, _, _) in enumerate(self._queue) if key == active), None)
            if i is None:
                if self._available <= self._reserve:
                    return
                i = 0
            key, ticket, _ = self._queue.pop(i)
            if not ticket.cancelled():
                self._available -= 1
                self._running.add(key)
                ticket.set_result(None)


def mp3_duration(file):
    # Both Piper and Edge produce 48 kbit/s audio, or six bytes per millisecond.
    try:
        return file.stat().st_size // 6
    except OSError:
        return 0


def format_time(ms):
    minutes, seconds = divmod(ms // 1000, 60)
    return f"{minutes}:{seconds:02d}"


class Player:
    """Prepare speech concurrently and play audio on a background thread."""

    def __init__(self, *, web=False):
        self._disk_cache = not web
        self._standby = None if web else reader_hook.VoiceStandby()
        self.alias_prefix = f"webreader{id(self)}x" if web else "reader"
        self._lock = threading.RLock()
        self._jump_ms = 0
        self._position = 0
        self._target_ms = self._duration = None
        self._buffered_ms = 0
        self._bookmarks = {}
        self.speed = 1.0
        self._gen = 0
        self._state, self._source = "idle", None
        self._paused = False
        self._request = None
        self._prefetch = {}
        self._cached_sources = None
        self._prefetch_states = {}
        self._wakeup = None
        self._thread = None
        self._closed = False
        self._invalid_audio = set()
        self.listened = SimpleQueue()

    def status(self):
        with self._lock:
            return ("paused" if self._paused else self._state), self._source

    @property
    def state(self):
        return self.status()[0]

    @property
    def source(self):
        return self.status()[1]

    def start_playback(self, text, source, modified_at=None, language="auto"):
        with self._lock:
            if self._closed:
                return
            bookmark = self._bookmarks.pop(source, None)
            self._target_ms = self._duration = None
            self._buffered_ms = 0
            self._position = 0
            if bookmark and bookmark[:2] == (modified_at, AudioCache._hash(text)):
                self._target_ms = bookmark[2]
            self._jump_ms = 0
            self._gen += 1
            self._paused = False
            self._state, self._source = "loading", source
            self._request = AudioRequest(source, modified_at, text, language)
            self._start_engine()

    def change_language(self, source, language):
        with self._lock:
            request = self._request
            if not request or request.source != source:
                return
            updated = replace(request, language=language)
            if updated.audio_key == request.audio_key:
                return
            timestamp, _ = self.playback_time()
            paused = self._paused
            self.start_playback(request.text, source, request.modified_at, language)
            self._paused = paused
            self._target_ms = timestamp or None

    def prefetch(self, requests, cached_sources=()):
        cached_sources = frozenset(cached_sources)
        with self._lock:
            if self._closed or (requests == self._prefetch and cached_sources == self._cached_sources):
                return
            cache_selection_changed = cached_sources != self._cached_sources
            self._cached_sources = cached_sources
            self._prefetch = requests.copy()
            self._prefetch_states = {
                job.audio_key: self._prefetch_states.get(job.audio_key, "loading") for job in requests.values()
            }
            if requests:
                self._start_engine()
            elif self._thread is not None:
                self._wake_engine()
            elif cache_selection_changed and self._disk_cache:
                try:
                    has_cached_audio = AUDIO_CACHE.is_dir() and any(AUDIO_CACHE.iterdir())
                except OSError as error:
                    reader_hook.log(f"Could not check the audio cache: {error!r}")
                else:
                    if has_cached_audio:
                        self._start_engine()

    def prefetch_state(self, request):
        with self._lock:
            return self._prefetch_states.get(request.audio_key) if request is not None else None

    def _selected_audio_key(self):
        with self._lock:
            return self._request.audio_key if self._request is not None else None

    def _start_engine(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, name="Speech playback", daemon=True)
            self._thread.start()
        self._wake_engine()

    def _wake_engine(self):
        if self._wakeup is not None:
            loop, signal = self._wakeup
            loop.call_soon_threadsafe(signal.set)

    def playback_time(self):
        with self._lock:
            timestamp = self._position if self._target_ms is None else self._target_ms
            timestamp = max(0, timestamp + self._jump_ms)
            return (min(timestamp, self._duration) if self._duration else timestamp), self._duration

    def seek_range(self):
        """Return elapsed time, playable length and whether that length is final."""
        with self._lock:
            elapsed, duration = self.playback_time()
            return elapsed, duration or self._buffered_ms or None, bool(duration)

    def seek_to(self, ms):
        with self._lock:
            if self._state in ("playing", "loading"):
                self._target_ms = max(0, min(ms, self._duration - 1) if self._duration else ms)
                self._jump_ms = 0

    def _remember_position(self, bookmarks):
        response = self._request
        timestamp, duration = self.playback_time()
        if response and timestamp and (not duration or timestamp < duration):
            bookmarks[response.source] = (response.modified_at, response.digest, timestamp)

    def export_positions(self):
        with self._lock:
            bookmarks = self._bookmarks.copy()
            self._remember_position(bookmarks)
            return dict(list(bookmarks.items())[-16:])

    def restore_positions(self, data):
        if not isinstance(data, dict):
            return
        with self._lock:
            for key, entry in list(data.items())[-16:]:
                if key.startswith(TEMPORARY_PREFIXES) or not isinstance(entry, list) or len(entry) != 3:
                    continue
                stamp, digest, ms = entry
                if (type(stamp) in (int, float) and 0 < stamp < 1e12
                        and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)
                        and type(ms) is int and 0 < ms < 2**31):
                    self._bookmarks[key] = (stamp, digest, ms)

    def leave_source(self):
        with self._lock:
            self._remember_position(self._bookmarks)
            self.stop()

    def forget_position(self, source):
        with self._lock:
            if self._bookmarks.pop(source, None):
                self._wake_engine()

    def saved_position(self, source, modified_at):
        with self._lock:
            bookmark = self._bookmarks.get(source)
            return bookmark[2] if bookmark and bookmark[0] == modified_at else None

    def stop(self):
        with self._lock:
            self._jump_ms = 0
            self._position = self._buffered_ms = 0
            self._target_ms = self._duration = None
            self._gen += 1
            self._request = None
            self._paused = False
            self._state, self._source = "idle", None
            self._wake_engine()

    def shutdown(self):
        with self._lock:
            self.stop()
            self._closed = True
            thread = self._thread
        if thread is not None:
            thread.join(timeout=1)

    def jump_by(self, seconds):
        with self._lock:
            if self._state in ("playing", "loading"):
                if self._paused and self._duration:
                    self.seek_to(self.playback_time()[0] + seconds * 1000)
                else:
                    self._jump_ms += seconds * 1000

    def set_speed(self, speed):
        with self._lock:
            if speed in SPEEDS:
                self.speed = speed

    def toggle_pause(self):
        with self._lock:
            if self._state in ("loading", "playing"):
                self._paused = not self._paused

    def _is_current(self, gen):
        with self._lock:
            return gen == self._gen

    def _worker(self):
        try:
            reader_hook.TMP.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=f"gui_{os.getpid()}_", dir=reader_hook.TMP) as folder:
                asyncio.run(self._engine(Path(folder)))
        except Exception as error:
            reader_hook.log(f"Audio engine stopped: {error!r}")
            with self._lock:
                self._state = "error"
                self._prefetch_states = dict.fromkeys((job.audio_key for job in self._prefetch.values()), "error")
                self._request = None
                self._paused = False
        finally:
            with self._lock:
                self._thread = self._wakeup = None

    async def _engine(self, folder):
        signal = asyncio.Event()
        with self._lock:
            self._wakeup = (asyncio.get_running_loop(), signal)
        slots = SynthesisSlots(self._selected_audio_key)
        cache = AudioCache(AUDIO_CACHE)
        audio_jobs = {}
        clips = {}
        completed = {}
        saved_items = {}
        previous_cache_selection = last_manual = None
        playback, playback_generation = None, None
        try:
            while True:
                signal.clear()
                with self._lock:
                    gen, closed = self._gen, self._closed
                    request, background = self._request, self._prefetch
                    bookmarks = dict(list(self._bookmarks.items())[-4:])
                    cached_sources = self._cached_sources or frozenset()
                new_playback = gen != playback_generation
                if playback is not None and (new_playback or closed):
                    playback.cancel()
                    await asyncio.gather(playback, return_exceptions=True)
                    playback = None
                if closed:
                    return
                selected = request.audio_key if request is not None else None
                if self._disk_cache and cached_sources != previous_cache_selection:
                    cache.clean(cached_sources)
                    saved_items = {n: job for n, job in saved_items.items() if n in cached_sources}
                    previous_cache_selection = cached_sources
                # Natural completion keeps a replay. Stop and source changes
                # advance the generation and release the temporary selection.
                if new_playback and not self._disk_cache:
                    last_manual = None
                if new_playback and selected is not None and request.source not in background:
                    last_manual = selected
                if last_manual is not None and last_manual != selected:
                    entry = audio_jobs.get(last_manual)
                    if entry is None or not entry[1].done() or entry[1].cancelled() or entry[1].exception() is not None:
                        last_manual = None
                # Keep the previous recording until its replacement is ready.
                completed = {source: job for source, job in completed.items() if source in background}
                states = {}
                for source, current_item in background.items():
                    job = current_item.audio_key
                    if job in self._invalid_audio:
                        states[job] = "error"
                        if completed.get(source) == job:
                            completed.pop(source)
                    elif job not in audio_jobs or not audio_jobs[job][1].done():
                        states[job] = "playable" if job in clips and 0 in clips[job][0] else "loading"
                    else:
                        task = audio_jobs[job][1]
                        if task.cancelled() or task.exception() is not None:
                            states[job] = "error"
                        else:
                            states[job] = "ready"
                            completed[source] = job
                            if source in cached_sources and saved_items.get(source) != job:
                                cache.save(job, task.result())
                                saved_items[source] = job
                keep = {job.audio_key for job in background.values()} | set(completed.values()) | {selected, last_manual}
                # Reuse finished audio without starting a background synthesis job.
                for job, (_, task) in audio_jobs.items():
                    if (job[0] in bookmarks and task.done() and not task.cancelled()
                            and task.exception() is None and AudioCache._hash(job[1]) == bookmarks[job[0]][1]):
                        keep.add(job)
                for job, (directory, task) in list(audio_jobs.items()):
                    invalid = job in self._invalid_audio
                    if invalid and not task.done():
                        task.cancel()
                    retry = (job == selected and new_playback and
                             (invalid or task.cancelled() or (task.done() and task.exception() is not None)))
                    if job not in keep or retry:
                        self._invalid_audio.discard(job)
                        if saved_items.get(job[0]) == job:
                            saved_items.pop(job[0])
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        shutil.rmtree(directory, ignore_errors=True)
                        del audio_jobs[job]
                        del clips[job]
                        if retry and job in states:
                            states[job] = "loading"
                with self._lock:
                    if (gen != self._gen or request != self._request or background is not self._prefetch
                            or self._closed):
                        continue
                    self._prefetch_states = states
                for current_item in (request, *background.values()):
                    if current_item is None:
                        continue
                    job = current_item.audio_key
                    if job not in audio_jobs:
                        directory = Path(tempfile.mkdtemp(dir=folder))
                        clips[job] = ({}, asyncio.Event())
                        parts, ready = clips[job]
                        audio = directory / "response.mp3"
                        if self._disk_cache and job[0] in cached_sources and cache.load(job, audio):
                            saved_items[job[0]] = job
                            task = asyncio.get_running_loop().create_future()
                            task.set_result(audio)
                        else:
                            task = asyncio.create_task(self._build_audio(job, directory, slots, parts, ready))
                        task.add_done_callback(lambda _, signal=ready: signal.set())
                        task.add_done_callback(lambda _: signal.set())
                        audio_jobs[job] = (directory, task)
                if request is not None and new_playback:
                    # The selected job may already be queued for prefetch.
                    slots.allocate()
                    task = audio_jobs[selected][1]
                    playback = asyncio.create_task(self._run_playback(gen, request, task, *clips[selected]))
                playback_generation = gen
                await signal.wait()
        finally:
            tasks = [task for _, task in audio_jobs.values()]
            if playback is not None:
                tasks.append(playback)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._standby is not None:
                await self._standby.close()
            with self._lock:
                self._wakeup = None

    async def _build_audio(self, key, folder, slots, clips, ready):
        buffered_ms = 0
        async def build_chunk(index, chunk_text):
            nonlocal buffered_ms
            with self._lock:
                background = self._prefetch.get(source)
                if self._closed or (key != self._selected_audio_key() and
                                    (background is None or key != background.audio_key)):
                    raise asyncio.CancelledError
            files = await self._synthesize(chunk_text, folder / f"chunk-{index}.mp3")
            clips[index] = files
            buffered_ms += sum(map(mp3_duration, files))
            with self._lock:
                if key == self._selected_audio_key():
                    self._buffered_ms = buffered_ms
                if index == 0 and key in self._prefetch_states:
                    self._prefetch_states[key] = "playable"
            ready.set()
            return files

        source, text, language = key
        audio = folder / "response.mp3"
        try:
            chunks = reader_hook.split_text(reader_hook.spoken_words(text, language))
            if not chunks:
                raise ValueError("No text to read")
            parts = []
            fallback = False
            while len(parts) < len(chunks):
                async with slots.slot(key, first_clip=not parts), reader_hook.voice_session(language, self._standby) as voice:
                    voice.allow_edge = not source.startswith('web-local:')
                    voice.fallback = fallback
                    while len(parts) < len(chunks):
                        index = len(parts)
                        parts.append(await build_chunk(index, chunks[index]))
                        if slots.should_yield(key):
                            fallback = voice.fallback
                            break
            temporary = audio.with_suffix(".tmp")
            with temporary.open("wb") as output:
                for chunk_clips in parts:
                    for file in chunk_clips:
                        with file.open("rb") as source_file:
                            shutil.copyfileobj(source_file, output)
            temporary.replace(audio)
            return audio
        except Exception as error:
            causes = error.exceptions if isinstance(error, ExceptionGroup) else (error,)
            reader_hook.log(f"Could not synthesize the response: {causes!r}")
            raise

    async def _synthesize(self, text, file, split_on_failure=True):
        for attempt in range(3):
            try:
                await asyncio.wait_for(reader_hook.synthesize(text, file), timeout=30 + len(text)/12)
                try:
                    size = file.stat().st_size
                except FileNotFoundError:
                    size = 0
                if size == 0:
                    raise reader_hook.TransientSpeechError("Empty audio")
                return [file]
            except (reader_hook.TransientSpeechError, ConnectionError, TimeoutError) as error:
                last_error = error
            file.unlink(missing_ok=True)
            if attempt == 2:
                if not split_on_failure or len(text) < 100:
                    reason = str(last_error) if isinstance(last_error, reader_hook.TransientSpeechError) else type(last_error).__name__
                    raise RuntimeError(f"Speech synthesis failed after three attempts ({reason})") from last_error
                files = []
                for i, chunk_text in enumerate(reader_hook.split_text(text, (len(text)+1)//2)):
                    chunk_file = file.with_name(f"{file.stem}_{i}.mp3")
                    files.extend(await self._synthesize(chunk_text, chunk_file, False))
                return files
            await asyncio.sleep(0.4 * (2 ** attempt))

    async def _playlist(self, task, clips, ready):
        index = 0
        while True:
            if task.cancelled():
                raise asyncio.CancelledError
            if index == 0 and task.done() and task.exception() is None:
                yield task.result()  # A complete recording, including disk cache hits.
                return
            if index in clips:
                for file in clips[index]:
                    yield file
                index += 1
            elif task.done():
                # Surface synthesis errors only after playing all contiguous ready clips.
                task.result()
                return
            else:
                ready.clear()
                await ready.wait()

    async def _run_playback(self, gen, request, task, clips, ready):
        state = "idle"
        stream = tempo_audio.Playback()
        playlist = self._playlist(task, clips, ready)
        upcoming = None
        files = []
        boundaries = [0]
        index = start = 0
        prepared = None

        def discard_device(alias):
            try:
                reader_hook.mci(f"close {alias}")
            except RuntimeError as error:
                reader_hook.log(f"Could not release prepared audio: {error!r}")

        def on_ready(job):
            nonlocal prepared
            if job.cancelled() or job.exception() is not None:
                return
            duration = mp3_duration(job.result())
            with self._lock:
                if self._gen != gen:
                    return
                self._duration = duration or None
                if duration:
                    stream.recording = job.result()
                if self.state != "playing" or self.speed != 1 or stream.active:
                    return
            offset = boundaries[-1]
            if not (index == len(files)-1 and 0 < offset < duration and len(clips) > len(files)):
                return
            # Opening and positioning are safe during playback. Play must wait
            # until the previous device has stopped and closed.
            alias = f"{self.alias_prefix}{gen}_tail"
            try:
                reader_hook.mci(f'open "{job.result()}" type mpegvideo alias {alias}')
            except RuntimeError:
                return  # Some drivers allow only one open device.
            try:
                reader_hook.mci(f"seek {alias} to {offset}")
            except RuntimeError:
                discard_device(alias)
                return
            prepared = alias, offset

        task.add_done_callback(on_ready)
        try:
            if self.speed != 1 and not self._paused:
                stream.start_opening()
            if clips and not task.done():
                # Playback can join a prefetch already several clips ahead.
                buffered = sum(mp3_duration(file) for group in clips.values() for file in group)
                with self._lock:
                    if self._gen == gen:
                        self._buffered_ms = buffered
            while self._is_current(gen):
                # Once the full response exists, one seek replaces all remaining
                # clip transitions. Keep the current clip until its boundary.
                if (index == len(files) and files and upcoming is None
                        and (prepared is not None or stream.active or len(clips) > index + 1)
                        and task.done() and not task.cancelled() and task.exception() is None):
                    combined = task.result()
                    duration = mp3_duration(combined)
                    if 0 < boundaries[-1] < duration:
                        await playlist.aclose()
                        start += boundaries[-1]
                        index = 0
                        files = [combined]
                        boundaries = [0, duration]
                if index == len(files):
                    if upcoming is None:
                        upcoming = asyncio.create_task(anext(playlist, None))
                    if not upcoming.done():
                        await asyncio.wait([upcoming], timeout=0.05)
                    if not upcoming.done():
                        with self._lock:
                            if self._gen != gen:
                                return
                            if self._target_ms is not None:
                                start = self._target_ms - boundaries[index]
                                self._target_ms = None
                            start += self._jump_ms
                            self._jump_ms = 0
                            self._position = max(0, boundaries[index] + start)
                        if start < 0 and index:
                            index -= 1
                        else:
                            start = max(start, 0)
                        continue
                    file = upcoming.result()
                    upcoming = None
                    if file is None:
                        # A paused skip can pass the end before synthesis reports the duration.
                        with self._lock:
                            if self._gen != gen or not self._paused or not files:
                                break
                        index -= 1
                        start = -1  # Relative to the last clip's actual MCI length.
                        continue
                    files.append(file)
                    boundaries.append(boundaries[-1] + mp3_duration(file))
                try:
                    with self._lock:
                        if self._gen != gen:
                            return
                        base, end = boundaries[index:index+2]
                        self._position = max(0, (end if start < 0 else base) + start)
                        # Skip intermediate clips without opening them in MCI.
                        if self._target_ms is None and not self._jump_ms and end > base:
                            if start >= end - base:
                                start -= end - base
                                index += 1
                                continue
                            if start < base - end and index:
                                start += end - base
                                index -= 1
                                continue
                    if prepared is not None and files[index] == task.result():
                        device, prepared = prepared, None
                        result = await self._play_clip(gen, files[index], index, request.modified_at, start, base, device, stream)
                    else:
                        result = await self._play_clip(gen, files[index], index, request.modified_at, start, base, stream=stream)
                    if isinstance(result, tuple):
                        direction, start = result
                        index += direction
                    else:
                        index += 1
                        start = 0
                        with self._lock:
                            if self._gen == gen:
                                self._position = boundaries[index]
                except RuntimeError as error:
                    if "open" in str(error):
                        self._invalid_audio.add(request.audio_key)
                        if self._disk_cache:
                            AudioCache(AUDIO_CACHE)._file(request.audio_key).unlink(missing_ok=True)
                    raise
        except Exception as error:
            if self._is_current(gen):
                reader_hook.log(f"Playback stopped: {error!r}")
                state = "error"
        finally:
            task.remove_done_callback(on_ready)
            if prepared is not None:
                discard_device(prepared[0])
            if upcoming is not None:
                upcoming.cancel()
                await asyncio.gather(upcoming, return_exceptions=True)
            await playlist.aclose()
            try:
                await stream.close()
            except tempo_audio.TempoUnavailable as error:
                reader_hook.log(f"Could not release audio device: {error!r}")
            with self._lock:
                if self._gen == gen:
                    if state == "error":
                        self._remember_position(self._bookmarks)
                    self._request = None
                    self._position = self._jump_ms = self._buffered_ms = 0
                    self._target_ms = self._duration = None
                    self._state = state
                    self._paused = False
                    if state == "idle":
                        self._source = None
                    self._wake_engine()

    def _mark_heard(self, gen, modified_at):
        with self._lock:
            if self._gen == gen:
                if self._state == "loading" and modified_at is not None:
                    self.listened.put((self._source, modified_at))
                self._state = "playing"

    async def _play_tempo(self, gen, mp3, index, modified_at, start, base, speed, stream):
        """Use source milliseconds for navigation, independent of the output clock."""
        length = mp3_duration(mp3)
        position = length + start if start < 0 else start
        try:
            while True:
                with self._lock:
                    if self._gen != gen:
                        return False
                    if self._target_ms is not None:
                        position = self._target_ms - base
                        self._target_ms = None
                    position += self._jump_ms
                    self._jump_ms = 0
                    self._position = max(0, base + position)
                    if position < 0 and index:
                        return -1, position
                    if length and position >= length:
                        return 1, position - length
                    position = max(0, position)
                    if self.speed != speed:
                        return 0, position
                    if not self._paused:
                        break
                await asyncio.sleep(.025)

            origin = position
            await stream.prime(mp3, origin, speed)
            async with stream.output() as output:
                pump = asyncio.create_task(output.pump(stream.blocks(mp3, origin, speed)))
                paused = heard = False
                try:
                    while True:
                        with self._lock:
                            if self._gen != gen:
                                return False
                            target_speed = self.speed
                            seeking = self._target_ms is not None or bool(self._jump_ms)
                            freeze = self._paused
                        restart = seeking or target_speed != speed
                        if restart and heard and not freeze and not seeking:
                            restart = await stream.prime(mp3, position, target_speed)
                        elif (heard and not restart and not freeze and stream.recording is not None
                              and mp3 != stream.recording and 0 < length - position <= 1000 * speed):
                            # Get the combined recording ready at the next source boundary.
                            await stream.prime(stream.recording, base + length, speed)
                        elif heard and stream.staged and (seeking or target_speed == speed):
                            await stream.discard()
                        freeze = freeze or restart
                        if freeze != paused:
                            output.pause(freeze)
                            paused = freeze
                        if output.started:
                            if not heard:
                                self._mark_heard(gen, modified_at)
                                heard = True
                            position = origin + round(output.elapsed_ms() * speed)
                            if length:
                                position = min(length - 1, position)
                            with self._lock:
                                if self._gen == gen:
                                    self._position = base + position
                        if restart:
                            # Re-enter the same clip. Leave pending seeks for the next iteration.
                            return 0, position
                        if pump.done():
                            pump.result()
                            if not heard and length - origin > 100:
                                raise tempo_audio.TempoUnavailable("Decoder returned no audio")
                            return True
                        await asyncio.wait([pump], timeout=.025 if paused else .012)
                finally:
                    pump.cancel()
                    await asyncio.gather(pump, return_exceptions=True)
        except tempo_audio.TempoUnavailable as error:
            reader_hook.log(f"Returning to normal speed: {error!r}")
            stream.active = False
            await stream.discard()
            with self._lock:
                if self._gen == gen and self.speed == speed:
                    self.speed = 1.0
            return 0, position

    async def _play_clip(self, gen, mp3, index, modified_at, start=0, base=0, prepared=None, stream=None):
        speed = self.speed
        if speed != 1 or (stream is not None and stream.active):
            if prepared is not None:
                reader_hook.mci(f"close {prepared[0]}")
            return await self._play_tempo(gen, mp3, index, modified_at, start, base, speed, stream)
        if prepared is None:
            alias = f"{self.alias_prefix}{gen}_{index}"
            reader_hook.mci(f'open "{mp3}" type mpegvideo alias {alias}')
        else:
            alias, offset = prepared
            if start == offset:
                start = 0
        try:
            started = heard = False
            length = mp3_duration(mp3)
            near_end = False
            deadline = 0
            next_sample = 0
            while True:
                with self._lock:
                    if self._gen != gen:
                        return False
                    paused, speed, jump = self._paused, self.speed, self._jump_ms
                    absolute = self._target_ms
                    self._target_ms = None
                    self._jump_ms = 0
                if jump or start or absolute is not None:
                    duration = int(reader_hook.mci(f"status {alias} length"))
                    if absolute is not None:
                        position = absolute - base
                    elif start:
                        position = duration + start if start < 0 else start
                    else:
                        position = int(reader_hook.mci(f"status {alias} position"))
                    target = position + jump
                    with self._lock:
                        if self._gen != gen:
                            return False
                        self._position = max(0, base + target)
                    if target < 0 and index:
                        return -1, target
                    if target >= duration:
                        return 1, target - duration
                    reader_hook.mci(f"seek {alias} to {max(0, target)}")
                    start = 0
                    started = False
                    near_end = False
                    next_sample = 0
                if speed != 1 and started and not paused and stream is not None:
                    current = int(reader_hook.mci(f"status {alias} position"))
                    if not await stream.prime(mp3, current, speed):
                        speed = 1
                elif speed == 1 and stream is not None and stream.staged:
                    await stream.discard()
                if speed != 1:
                    if started and reader_hook.mci(f"status {alias} mode") == "playing":
                        reader_hook.mci(f"pause {alias}")
                    return 0, int(reader_hook.mci(f"status {alias} position"))
                if not started:
                    if not paused:
                        reader_hook.mci(f"play {alias}")
                        started = True
                        deadline = time.monotonic() + 2
                    else:
                        await asyncio.sleep(0.05)
                        continue
                status = reader_hook.mci(f"status {alias} mode")
                if status == "playing" and (paused or time.monotonic() >= next_sample):
                    next_sample = time.monotonic() + 0.15
                    try:
                        position = int(reader_hook.mci(f"status {alias} position"))
                    except (RuntimeError, ValueError):
                        pass  # A missed position sample must not interrupt playback.
                    else:
                        near_end = 0 < length and 0 <= length - position <= 250 * speed
                        with self._lock:
                            if self._gen == gen:
                                self._position = base + position
                # A short clip may finish before the first status check.
                short_clip_finished = False
                if status == "stopped" and not heard:
                    try:
                        position = reader_hook.mci(f"status {alias} position")
                        duration = reader_hook.mci(f"status {alias} length")
                        short_clip_finished = int(position) >= int(duration) > 0
                    except (RuntimeError, ValueError):
                        pass
                if (status == "playing" or short_clip_finished) and not heard:
                    heard = True
                    self._mark_heard(gen, modified_at)
                if status == "stopped" and heard:
                    return True
                if paused and status == "playing":
                    try:
                        reader_hook.mci(f"pause {alias}")
                    except RuntimeError:
                        if reader_hook.mci(f"status {alias} mode") == "stopped":
                            return True
                        raise
                elif not paused and status == "paused":
                    reader_hook.mci(f"resume {alias}")
                if not heard and time.monotonic() > deadline:
                    raise RuntimeError(f"MCI did not start playback ({status})")
                await asyncio.sleep(0.01 if near_end and not paused else 0.05)
        finally:
            reader_hook.mci(f"close {alias}")


class Source(NamedTuple):
    name: str
    file: Path | None
    modified_at: float
    previous_key: str | None = None
    file_id: int = 0


def list_sources(tabs=None):
    folder = reader_paths.response_folder(reader_hook.TEXT_DIR)
    if tabs is not None:
        result = {}
        for tab, name in tabs.items():
            file = terminal.tab_file(folder, tab)
            try:
                stat = file.stat()
                timestamp, identity = stat.st_mtime, stat.st_ino
            except OSError:
                timestamp, identity = 0, 0
            try:
                previous = terminal.session_file(tab).read_text(encoding="ascii").strip()
            except (OSError, ValueError):
                previous = ""
            key = "@" + previous if re.fullmatch(r"[a-f0-9]{24}", previous) else None
            result[terminal.source_key(tab)] = Source(name or f"Claude {file.stem}", file, timestamp, key, identity)
        count = Counter(k.previous_key for k in result.values() if k.previous_key is not None)
        unique = {key for key, n in count.items() if n == 1}
        if unique:
            fallback_responses = file_sources(folder, unique)
            for key, source in result.items():
                fallback = fallback_responses.get(source.previous_key)
                if fallback is not None and fallback.modified_at > source.modified_at:
                    result[key] = source._replace(file=fallback.file, modified_at=fallback.modified_at, file_id=fallback.file_id)
        return result
    result = file_sources(folder)
    latest = {}
    for key, source in result.items():
        if key.startswith("@"):
            name = source.name.casefold()
            latest[name] = max(source.modified_at, latest.get(name, 0))
    return {
        key: source for key, source in result.items()
        if key.startswith("@") or latest.get(source.name.casefold(), -1) < source.modified_at
    }


def file_sources(folder, sessions=None):
    """Find the latest file for each source key, even after a rename."""
    result = {}
    pattern = "*.txt" if sessions is None else "*--*.txt"
    for file in folder.glob(pattern):
        name = key = file.stem
        session = re.fullmatch(r"(.+)--([a-f0-9]{24})", name)
        if session:
            name, code = session.groups()
            key = "@" + code
        if sessions is not None and key not in sessions:
            continue
        try:
            stat = file.stat()
            modified_at = stat.st_mtime
        except OSError:
            continue
        source = Source(name, file, modified_at, file_id=stat.st_ino)
        previous = result.get(key)
        if previous is None or (modified_at, file.name) > (previous.modified_at, previous.file.name):
            result[key] = source
    return result


def source_names(sources):
    count = Counter(source.name.casefold() for source in sources.values())
    numbers = Counter()
    labels = {}
    for key, source in sorted(sources.items()):
        group = source.name.casefold()
        if count[group] > 1:
            numbers[group] += 1
            while f"{group} · {numbers[group]}" in count:
                numbers[group] += 1
            labels[key] = f"{source.name} · {numbers[group]}"
        else:
            labels[key] = source.name
    return labels


def single_instance():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    handle = create(None, False, "ClaudeLasUppGui")
    return bool(handle) and ctypes.get_last_error() != 183


class MonitorInfo(ctypes.Structure):
    _fields_ = (("size", wintypes.DWORD), ("screen", wintypes.RECT),
                ("work_area", wintypes.RECT), ("flags", wintypes.DWORD))


user32 = ctypes.windll.user32
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.LoadCursorW.argtypes = (wintypes.HINSTANCE, ctypes.c_void_p)
user32.LoadCursorW.restype = wintypes.HANDLE
user32.SetCursor.argtypes = (wintypes.HANDLE,)
user32.SetCursor.restype = wintypes.HANDLE
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
user32.GetDpiForWindow.restype = wintypes.UINT
user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT)
user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)


def window_handle(window):
    handle = window.winfo_id()
    return user32.GetAncestor(handle, 2) or handle  # GA_ROOT


def work_area(window):
    screen = user32.MonitorFromWindow(window_handle(window), 2)  # Nearest monitor.
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if user32.GetMonitorInfoW(screen, ctypes.byref(info)):
        surface = info.work_area
        return surface.left, surface.top, surface.right, surface.bottom
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()


def move_window(window, x, y):
    user32.SetWindowPos(window_handle(window), None, x, y, 0, 0, 0x0015)


def tooltip_window(parent):
    tip = tk.Toplevel(parent)
    tip.withdraw()
    tip.overrideredirect(True)
    tip.attributes("-topmost", True)
    tip.update_idletasks()
    hwnd = window_handle(tip)
    user32.SetWindowLongW(hwnd, -20, user32.GetWindowLongW(hwnd, -20) | 0x08000000)  # WS_EX_NOACTIVATE
    return tip


class Controller:
    speed_wheel: SpeedWheel | None = None

    def __init__(self, terminal_watcher=None):
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        self.root = tk.Tk()
        self._closing = False
        self._refresh_timer = self._topmost_timer = None
        self.root.report_callback_exception = self.log_ui_error
        self._cursor = "hand2"
        self.root.configure(cursor=self._cursor)
        self.hand_cursor = user32.LoadCursorW(None, 32649)  # IDC_HAND
        self.root.title(APP_NAME)
        icon = APP_DIR / "ReadOnCue.ico"
        if icon.is_file():
            self.root.iconbitmap(default=str(icon))
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.geometry("1x1")
        self.root.protocol("WM_DELETE_WINDOW", self.shutdown)
        self.player = Player()
        self._claude_player = self.player
        self._web_player = None
        self._web_sources = {}
        self._web_requests = {}
        self.desktop_reader = desktop_selection.Reader()
        self.selection_shortcut = "Ctrl+Alt+R"
        self.player_shortcut = "Ctrl+Alt+U"
        self._notice = None
        self.terminal_watcher = terminal_watcher
        self.preferences = self.load_preferences()
        self._claude_player.restore_positions(self.preferences.get("bookmarks"))
        self.languages = self.preferences["languages"]
        self.player.set_speed(self.preferences.get("speed", 1.0))
        self.compact = self.preferences.get("compact") is not False
        self.show_remaining = self.preferences.get("remaining") is True
        self.autoplay = self.preferences.get("autoplay") is True
        self.listened = self.preferences.get("listened", {})
        self.selected = self.preferences.get("selected")
        initial_sources = self.get_windows_and_files()
        self._awaiting_tabs = initial_sources is None
        self.sources = initial_sources or {}
        saved_selection = self.preferences.get("prefetch_sources")
        migrate = "prefetch_sources" not in self.preferences and self.preferences.get("prefetch_all") is True
        self.prefetch_sources = {n for n in saved_selection if isinstance(n, str)} if isinstance(saved_selection, list) else set()
        self._pending_migration = migrate and self._awaiting_tabs
        if migrate:
            self.prefetch_sources.update(self.sources)
        self.names = source_names(self.sources)
        self.select_default()
        self.press = self.hover = self.tips = self._tooltip_timer = self.menu = self._read_error = None
        self._refresh_menu = self._pending_autoplay = self._played_version = None
        self._audio_requests = {}
        self._last_seen = self.selected, self.sources.get(self.selected)
        self.dragging = False
        self.scale = 0
        self.layout = None
        self.backdrop = tk.Canvas(self.root, bg="black", highlightthickness=0, bd=0, cursor="hand2")
        self.backdrop.pack(fill="both", expand=True)
        self.root.update_idletasks()
        self.surface = WidgetSurface(window_handle(self.root))
        self.rescale()
        self.place_widget()
        self.rescale()
        # The top-level binding receives both frame and canvas events.
        for event, function in (("<ButtonPress-1>", self.on_press), ("<B1-Motion>", self.on_drag),
                                   ("<ButtonRelease-1>", self.on_release), ("<Enter>", self.on_motion),
                                   ("<Motion>", self.on_motion), ("<Button-3>", self.show_menu)):
            self.root.bind(event, function)
        self.register_hotkey()
        self.bind_playback_keys(self.root)
        self.root.bind_all("<F1>", self.show_help)
        self.root.bind("<MouseWheel>", self.on_playback_wheel)
        self.root.bind("<Leave>", lambda e: self.set_hover(None))
        self.update()
        self.keep_on_top()
        if migrate and not self._pending_migration:
            self.save()

    def load_preferences(self):
        data = reader_paths.load_preferences(PREFERENCES)
        languages = data.get("languages")
        data["languages"] = {key: lang for key, lang in languages.items()
                             if lang in ("sv", "en")} if isinstance(languages, dict) else {}
        listened = data.get("listened")
        data["listened"] = {k: v for k, v in listened.items() if isinstance(v, (int, float))} if isinstance(listened, dict) else {}
        if not isinstance(data.get("selected"), str) or data["selected"].startswith(TEMPORARY_PREFIXES):
            data["selected"] = None
        return data

    def save(self):
        if self.selected is not None and self.selected not in self._web_sources:
            self.preferences["selected"] = self.selected
        data = {"pos": [self.root.winfo_rootx(), self.root.winfo_rooty()], "selected": self.preferences["selected"],
                "bookmarks": self._claude_player.export_positions(),
                "remaining": self.show_remaining,
                "languages": {key: lang for key, lang in self.languages.items() if key not in self._web_sources},
                "listened": {n:t for n,t in self.listened.items() if not n.startswith(TEMPORARY_PREFIXES)},
                "compact": self.compact,
                "prefetch_sources": sorted(self.prefetch_sources - self._web_sources.keys()), "autoplay": self.autoplay, "speed": self.player.speed}
        if self._pending_migration:
            data.pop("prefetch_sources")
            data["prefetch_all"] = True
        try:
            reader_hook.write_atomic(PREFERENCES, json.dumps(data, ensure_ascii=False))
        except OSError as error:
            reader_hook.log(f"Could not save widget preferences: {error!r}")

    def select_default(self):
        if self.selected not in self.sources:
            saved = self.selected or self.preferences.get("selected")
            old_name = (saved or "").casefold()
            self.selected = max(self.sources, key=lambda n: (
                n == saved or self.sources[n].previous_key == saved and saved is not None,
                self.sources[n].name.casefold() == old_name, self.sources[n].modified_at),
                default=None)
            if self.selected is not None and self.selected not in self._web_sources:
                self.preferences["selected"] = self.selected

    def has_response(self):
        source = self.sources.get(self.selected)
        return source is not None and source.modified_at > 0

    def unread(self, key):
        source = self.sources.get(key)
        return source is not None and source.modified_at > self.listened.get(key, 0)

    def sorted_sources(self):
        return sorted(self.names, key=lambda n: self.names[n].casefold())

    def switch_source(self, name=None):
        if not self.sources:
            return
        if name is None:
            names = self.sorted_sources()
            i = names.index(self.selected) if self.selected in names else -1
            name = names[(i + 1) % len(names)]
        if name in self.sources and self.selected != name:
            if self.speed_wheel:
                self.speed_wheel.finish()
            if name != DESKTOP_KEY:
                self.desktop_reader.cancel()
            web = name in self._web_sources
            if web and self._web_player is None:
                self._web_player = Player(web=True)
            new_item = self._web_player if web else self._claude_player
            if new_item is not self.player:
                if self.player is self._web_player:
                    self.player.leave_source()
                elif self.player.state in ("playing", "loading"):
                    self.player.toggle_pause()
                new_item.set_speed(self.player.speed)
                self.player = new_item
            elif web:
                self.player.leave_source()
            if self.player.source not in (None, name):
                self.player.leave_source()
            self.selected = name
            self._read_error = None
            self.reset_autoplay()
            self.update_automation()
            self.save()
            self.redraw()

    def remove_web_source(self, key):
        if key not in self._web_sources:
            return
        del self._web_sources[key]
        del self._web_requests[key]
        if self._web_player is not None:
            self._web_player.forget_position(key)
            if not self._web_sources:
                self._web_player.shutdown()
                self._web_player = None
            elif self.selected == key or self._web_player.source == key:
                self._web_player.stop()
        self.languages.pop(key, None)
        self.prefetch_sources.discard(key)
        self._audio_requests.pop(key, None)
        self.listened.pop(key, None)
        self.sources.pop(key, None)
        self.names = source_names(self.sources)
        if self.selected == key:
            self.selected = None
            self._claude_player.set_speed(self.player.speed)
            self.player = self._claude_player
            if self.sources:
                previous = self.player.source
                self.switch_source(previous if previous in self.sources else self.sorted_sources()[0])
                return
            self.reset_autoplay()
        self.update_automation()
        self.save()
        self.redraw()

    def reset_autoplay(self):
        self._last_seen = self.selected, self.sources.get(self.selected)
        self._pending_autoplay = None

    def toggle_autoplay(self):
        enable = not self.autoplay
        if enable:
            text = "Piper will read new responses from the selected window automatically. If local speech fails, the remaining clips will be sent to Microsoft for speech synthesis."
            if not messagebox.askyesno("Enable autoplay?", text, parent=self.root):
                return
        self.autoplay = enable
        self.refresh_sources()
        self.reset_autoplay()
        self.update_automation()
        self.save()

    def toggle_source_prefetch(self, key):
        if key in self.prefetch_sources:
            self.prefetch_sources.remove(key)
        else:
            if not key.startswith("web-local:"):
                text = (f"Prepare audio for {self.names[key]} with Piper? "
                        "If local speech fails, Microsoft will receive the remaining text.")
                if not messagebox.askyesno("Enable prefetch?", text, parent=self.menu or self.root):
                    return
            self.prefetch_sources.add(key)
        self.update_automation()
        self.save()
        if self._refresh_menu is not None:
            self._refresh_menu(True)

    def stop_playback(self):
        self.desktop_reader.cancel()
        self.refresh_sources()
        if self.player.state in ("playing", "paused", "loading"):
            self.player.forget_position(self.selected)
        self.reset_autoplay()
        if self.selected not in self.prefetch_sources:
            self._audio_requests.pop(self.selected, None)
        self.player.stop()
        self.update_automation()

    def rescale(self):
        dpi = user32.GetDpiForWindow(window_handle(self.root)) or 96
        s = dpi / 96
        layout = MINI if self.compact else NORMAL
        if s == self.scale and layout == self.layout:
            return False
        self.scale, self.layout = s, layout
        self.surface.resize(layout, s)
        self.width, self.height = self.surface.width, self.surface.height
        self.backdrop.configure(width=self.width, height=self.height)
        self.root.geometry(f"{self.width}x{self.height}")
        self.text_font = tkfont.Font(self.root, family="Segoe UI Semibold", size=-round(12 * s))
        self._label = None
        self.root.update_idletasks()
        self.redraw()
        return True

    def toggle_size(self):
        right = self.root.winfo_rootx() + self.width
        y = self.root.winfo_rooty()
        self.compact = not self.compact
        self.rescale()
        self.move_widget(right-self.width, y)
        self.keep_on_screen()
        self.save()
        self.redraw()

    def button_at(self, x, y):
        if not (0 <= x < self.width and 0 <= y < self.height):
            return None
        if x < self.layout.source_right * self.scale:
            return "source"
        return "play" if x < self.layout.play_right * self.scale else "stop"

    def playback_actions(self, state, source):
        active = state in ("playing", "paused", "loading")
        return {"source": True,
                "play": self.has_response() or (active and source == self.selected),
                "stop": active or self._pending_autoplay is not None or self.desktop_reader.pending}

    def update_cursor(self, actions):
        cursor = "fleur" if self.dragging else "hand2" if actions.get(self.hover, True) else "arrow"
        if cursor != self._cursor:
            self._cursor = cursor
            self.root.configure(cursor=cursor)
            self.backdrop.configure(cursor=cursor)

    def set_hover(self, name):
        if name == self.hover:
            return
        self.hover = name
        self.hide_tip()
        self.redraw()
        if name == "source":
            self._tooltip_timer = self.root.after(220, self.open_on_hover)
        elif name:
            self._tooltip_timer = self.root.after(450, lambda: self.show_tip(name))

    def register_hotkey(self):
        self._hotkey_focus = threading.Event()
        self._hotkey_thread = None
        hwnd = window_handle(self.root)
        threading.Thread(target=self._watch_hotkeys, args=(hwnd,), name="Widget hotkeys", daemon=True).start()

    def _watch_hotkeys(self, hwnd):
        registered = set()
        modifiers = 0x4000 | 0x0001 | 0x0002  # No repeat, Alt, Ctrl
        try:
            if user32.RegisterHotKey(None, 1, modifiers, ord("U")):
                registered.add(1)
            else:
                self.player_shortcut = None
                reader_hook.log("Could not register Ctrl+Alt+U.")
            for extra, label in ((0, "Ctrl+Alt+R"), (4, "Ctrl+Alt+Shift+R")):
                if user32.RegisterHotKey(None, 2, modifiers | extra, ord("R")):
                    self.selection_shortcut = label
                    registered.add(2)
                    break
            else:
                self.selection_shortcut = None
                reader_hook.log("Both read-selection shortcuts are busy.")
            if not registered:
                return
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            self._hotkey_thread = ctypes.windll.kernel32.GetCurrentThreadId()
            while not self._closing and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message != 0x0312 or msg.wParam not in registered:
                    continue
                if msg.wParam == 2:
                    self.desktop_reader.request()
                else:
                    user32.SetForegroundWindow(hwnd)
                    self._hotkey_focus.set()
        finally:
            for key in registered:
                user32.UnregisterHotKey(None, key)
            self._hotkey_thread = None

    def bind_playback_keys(self, window):
        languages = {"e": "en", "s": "sv", "a": "auto"}

        def command(e):
            key_name = e.keysym
            if key_name == "space":
                # Keep normal activation for buttons focused with Tab.
                if isinstance(e.widget, tk.Button):
                    return
                self.play_pause()
            elif key_name in ("Left", "Right"):
                self.player.jump_by(-10 if key_name == "Left" else 10)
            elif key_name == "Home":
                self.player.seek_to(0)
            elif key_name == "End":
                self.stop_playback()
            elif key_name in languages:
                self.choose_language(languages[key_name])
            elif key_name in ("0", "KP_0"):
                if self.speed_wheel:
                    return self.speed_wheel.reset()
                self.choose_speed(1.0)
            elif key_name in ("plus", "minus", "KP_Add", "KP_Subtract"):
                self.step_speed(1 if key_name in ("plus", "KP_Add") else -1)
            else:
                if self.menu is not None:
                    self.close_menu(self.menu)
                self.open_menu(actions=key_name == "F10")
                return "break"
            if self._refresh_menu:
                self._refresh_menu(False)
            return "break"
        for key_name in ("space", "Left", "Right", "Home", "End", "plus", "minus", "KP_Add",
                         "KP_Subtract", "Key-0", "KP_0", "Down", "Shift-F10", *languages):
            window.bind(f"<{key_name}>", command)
        window.bind("<Control-v>", self.paste_selection)
        window.bind("<r>", self.toggle_remaining)

    def open_on_hover(self):
        self._tooltip_timer = None
        if self.hover == "source" and self.menu is None and self.press is None:
            self.open_menu(via_hover=True)

    def tooltip_text(self, name):
        selected = self.names.get(self.selected)
        state, source = self.player.status()
        if name == "stop":
            if not self.playback_actions(state, source)["stop"]:
                return ""
            return "Stop · End" if state in ("playing", "paused", "loading") else "Cancel · End"
        if source == self.selected and source is not None:
            if state == "playing":
                return "Pause · Scroll ±10 s"
            if state == "paused":
                return f"Resume · {format_time(self.player.playback_time()[0])}"
            if state == "loading":
                return "Preparing · Click to pause"
            if state == "error":
                return "Playback failed · Click to retry"
        if self._read_error == self.selected and self.selected:
            return "Read failed · Click to retry"
        if not self.has_response():
            return f"Read selection · {self.selection_shortcut}" if self.selection_shortcut else "No text yet"
        timestamp = self.player.saved_position(self.selected, self.sources[self.selected].modified_at)
        if timestamp:
            return f"Resume at {format_time(timestamp)} · {selected}"
        prepared = self.player.prefetch_state(self._audio_requests.get(self.selected))
        if prepared == "loading":
            return "Preparing audio"
        if prepared == "error":
            return "Audio failed · Click to retry"
        action = f"Play · {selected}" if self.compact else "Play"
        return f"{action}\nRight-click for controls"

    def prefetch_status(self, key):
        if key not in self.prefetch_sources:
            return "off"
        request = self._audio_requests.get(key)
        if request is None:
            return "on"
        engine = self._web_player if key in self._web_sources else self._claude_player
        return (engine and engine.prefetch_state(request)) or "loading"

    def audio_status_text(self):
        selected_sources = self.prefetch_sources & self.sources.keys()
        if not selected_sources:
            return "Prefetch off"
        states = Counter(self.prefetch_status(n) for n in selected_sources)
        text = f"Prefetch · {states['ready']}/{len(selected_sources)} ready"
        return f"{text} · {states['error']} failed" if states["error"] else text

    def show_welcome(self):
        if self.player.state != "idle" or self.tips or self.menu:
            return
        if self.selection_shortcut:
            message = f"Select text in another app\nPress {self.selection_shortcut} to listen"
        else:
            message = "Copy text, click the player\nthen press Ctrl+V to listen"
        self.show_tip(None, message, duration=8500)

    def show_tip(self, name, notice=None, *, duration=2800):
        if notice:
            self.hide_tip()
        self._tooltip_timer = None
        if (not notice and self.hover != name) or self.tips or self.press or self.menu:
            return
        t = tooltip_window(self.root)
        self.tips = t
        self._notice = notice
        self._tooltip_label = tk.Label(t, bg="#242424", fg="white", padx=round(8*self.scale), pady=round(4*self.scale), justify="left",
                                  wraplength=round(280 * self.scale), font=self.text_font)
        self._tooltip_label.pack()
        self.update_tip()
        if self.tips is None:
            return
        t.deiconify()
        if notice:
            self._tooltip_timer = self.root.after(duration, self.hide_tip)

    def update_tip(self):
        t = self.tips
        if t is None or (self.hover is None and not self._notice):
            return
        text = self._notice or self.tooltip_text(self.hover)
        if not text:
            self.hide_tip()
            return
        if self._tooltip_label.cget("text") == text:
            return
        self._tooltip_label.configure(text=text)
        t.update_idletasks()
        v, top, h, bottom = work_area(self.root)
        x0, y0 = self.root.winfo_rootx(), self.root.winfo_rooty()
        width, height = t.winfo_reqwidth(), t.winfo_reqheight()
        round_popup(window_handle(t), width, height, round(5*self.scale))
        x = max(v, min(h - width, x0 + self.width - width))
        margin = round(5 * self.scale)
        y = y0 - height - margin
        if y < top:
            y = min(bottom - height, y0 + self.height + margin)
        move_window(t, x, max(top, y))

    def hide_tip(self):
        self._notice = None
        if self._tooltip_timer is not None:
            self.root.after_cancel(self._tooltip_timer)
            self._tooltip_timer = None
        if self.tips:
            self.tips.destroy()
            self.tips = None

    def redraw(self):
        state, source = self.player.status()
        own = source is not None and source == self.selected
        name = self.names.get(self.selected, "No responses")
        if not self.compact and (self._label is None or self._label[0] != name):
            base, separator, suffix = name.partition(" · ")
            short = f"{base}·{suffix}" if separator else name
            max_width = round(50 * self.scale)
            if self.surface.text_width(short) > max_width:
                end = f"…{suffix}" if separator else "…"
                while base and self.surface.text_width(base + end) > max_width:
                    base = base[:-1]
                short = base + end
            self._label = name, short
        button = state if own else "idle"
        if button == "idle" and self.selected:
            request = self._audio_requests.get(self.selected)
            if self._read_error == self.selected or self.player.prefetch_state(request) == "error":
                button = "error"
        actions = self.playback_actions(state, source)
        self.update_cursor(actions)
        progress = None
        if own and state in ("playing", "paused"):
            elapsed, duration = self.player.playback_time()
            if duration:
                progress = round(100 * elapsed / duration)
        view = ViewState("" if self.compact else self._label[1], button, actions["play"],
                         actions["stop"], self.hover,
                         self.press[-1] if self.press and not self.dragging else None, progress)
        self.surface.show(view)

    def drain_listened(self):
        updated = False
        while not self.player.listened.empty():
            name, timestamp = self.player.listened.get_nowait()
            if name.startswith(TEMPORARY_PREFIXES) and name not in self._web_sources:
                continue
            if timestamp > self.listened.get(name, 0):
                self.listened[name] = timestamp
                updated = True
        if updated:
            self.save()
        return updated

    def read_command(self):
        command_file = reader_hook.COMMAND_FILE.with_suffix(".received")
        try:
            if not command_file.exists():
                reader_hook.COMMAND_FILE.replace(command_file)
        except OSError:
            return
        try:
            command = command_file.read_bytes().strip()
        except OSError:
            return
        try:
            command_file.unlink(missing_ok=True)
        except OSError:
            return
        if command == b"stop":
            self.stop_playback()

    def get_windows_and_files(self):
        if self.terminal_watcher is None:
            terminals = list_sources()
        else:
            tabs = self.terminal_watcher.snapshot()
            terminals = list_sources(tabs) if tabs is not None else None
        if self._web_sources:
            if terminals is None:
                terminals = {n:k for n,k in self.sources.items() if n not in self._web_sources}
            return {**terminals, **self._web_sources}
        return terminals

    def refresh_sources(self):
        new_sources = self.get_windows_and_files()
        if new_sources is None:
            if self._awaiting_tabs or not self.sources:
                self._awaiting_tabs = True
                return False
            self.preferences["selected"] = self.selected
            self._awaiting_tabs = True
            self.sources, self.names, self.selected = {}, {}, None
            self._audio_requests.clear()
            self.reset_autoplay()
            self.player.stop()
            return True
        first_snapshot = self._awaiting_tabs
        self._awaiting_tabs = False
        if self._pending_migration and (new_sources.keys() - self._web_sources.keys()):
            self.prefetch_sources.update(n for n in new_sources if n not in self._web_sources)
            self._pending_migration = False
            self.save()
        if new_sources == self.sources:
            return False
        old, source = self.selected, self.sources.get(self.selected)
        for key in self.sources.keys() - new_sources.keys():
            self._claude_player.forget_position(key)
        for key in tuple(self._audio_requests):
            old_source = self.sources.get(key)
            new_item = new_sources.get(key)
            if new_item is None or old_source is None or (new_item.file, new_item.file_id) != (old_source.file, old_source.file_id):
                self._audio_requests.pop(key)
        self.sources, self.names = new_sources, source_names(new_sources)
        self.select_default()
        if first_snapshot:
            self.reset_autoplay()
        associations = Counter(k.previous_key for k in new_sources.values())
        migrated = False
        for key, current_item in new_sources.items():
            previous = current_item.previous_key
            if previous in self.prefetch_sources and associations[previous] == 1:
                self.prefetch_sources.remove(previous)
                self.prefetch_sources.add(key)
                migrated = True
        if migrated:
            self.save()
        if self.sources.get(self.selected) != source:
            self._read_error = None
        if self.selected != old and self.selected in self._web_sources:
            new_item = self.selected
            self.selected = None
            self.switch_source(new_item)
        elif self.selected != old and self.player.source is not None:
            self.player.stop()
        return True

    def update_automation(self):
        selected, source = self.selected, self.sources.get(self.selected)
        previous_selection, previous_source = self._last_seen
        version = (selected, source.modified_at) if source is not None else None
        self._last_seen = selected, source
        if selected != previous_selection or (source[1:3] if source else None) != (previous_source[1:3] if previous_source else None):
            self._pending_autoplay = None
            if (self.autoplay and source is not None and previous_selection in (None, selected)
                    and (previous_source is None or source.modified_at > previous_source.modified_at)
                    and version != self._played_version and self.unread(selected)):
                self._pending_autoplay = source
        elif self._pending_autoplay is not None:
            self._pending_autoplay = source
        request = self._audio_requests.get(selected)
        same_response = request is not None and (request.source, request.modified_at) == version
        desired = {n: k for n, k in self.sources.items() if k.modified_at > 0 and n in self.prefetch_sources}
        if source is not None and self.autoplay and (self._pending_autoplay is not None or same_response):
            desired[selected] = source
        requests = {}
        for key in sorted(desired, key=lambda n: n != selected):
            current_item = desired[key]
            previous = self._audio_requests.get(key)
            if previous is None or previous.modified_at != current_item.modified_at:
                previous = self.read_audio_request(key, current_item)
            if previous is not None:
                requests[key] = previous
        self._audio_requests = requests
        self._claude_player.prefetch({n:b for n,b in requests.items() if n not in self._web_sources},
                                    self.prefetch_sources - self._web_sources.keys())
        if self._web_player is not None:
            self._web_player.prefetch({n:b for n,b in requests.items() if n in self._web_sources})

        request = requests.get(selected)
        if source is None or self._pending_autoplay != source or request is None or request.modified_at != source.modified_at:
            return
        prepared = self.player.prefetch_state(request)
        if prepared == "error":
            self._pending_autoplay = None
        elif prepared in ("playable", "ready") and self.player.state in ("idle", "error"):
            self.play_request(request)

    def receive_desktop_selection(self):
        result = self.desktop_reader.take()
        if result is None:
            return
        status, text = result
        if status == "ok":
            self.read_selection(DESKTOP_KEY, "Selection", text)
        elif status == "protected":
            self.show_tip(None, "Protected text")
        elif status == "long":
            self.show_tip(None, "Select a shorter passage")
        else:
            self.show_tip(None, "No readable selection\nCopy text, then Ctrl+V in the player")

    def receive_selection(self):
        if not WEB_QUEUE.is_dir():
            return
        file = next(iter(sorted(WEB_QUEUE.glob("*.json"))), None)
        if file is None:
            return
        try:
            if file.stat().st_size > 1500000:
                raise ValueError()
            data = json.loads(file.read_text(encoding="utf-8"))
            text = data["text"]
            title = " ".join(data.get("title", data.get("titel")).split())
            if not isinstance(text, str) or not text.strip() or len(text) > SELECTION_LIMIT:
                raise ValueError()
            cloud = data.get("sofie") is True
        except (ValueError, KeyError, TypeError, AttributeError):
            file.unlink(missing_ok=True)
            return
        except OSError:
            return
        file.unlink(missing_ok=True)
        key = ("web-sofie:" if cloud else "web-local:") + file.stem
        self.read_selection(key, title, text, file)

    def paste_selection(self, event=None):
        if self.menu is not None and (notice := self.menu.children.get("clipboard_notice")) is not None:
            notice.destroy()
        try:
            text = self.root.clipboard_get()
        except (tk.TclError, UnicodeError):
            text = ""
        if not text.strip() or len(text) > SELECTION_LIMIT:
            if self.menu is None:
                self.open_playback_menu()
            message = "Copy less text" if len(text) > SELECTION_LIMIT else "Copy text first"
            menu = self.menu
            notice = tk.Label(menu, name="clipboard_notice", text=message, bg="#242424", fg="white",
                              font=self.text_font)
            notice.place(relx=.5, rely=.5, anchor="center", relwidth=.94)
            timer = menu.after(1600, notice.destroy)
            notice.bind("<Destroy>", lambda _: menu.after_cancel(timer))
        else:
            self.read_selection(CLIPBOARD_KEY, "Clipboard", text)
            if self._refresh_menu:
                self._refresh_menu(True)
        return "break"

    def read_selection(self, key, title, text, file=None):
        if key != DESKTOP_KEY:
            self.desktop_reader.cancel()
        if key in self._web_sources:
            self._web_player.forget_position(key)
            self.languages.pop(key, None)
            self._audio_requests.pop(key, None)
            self.listened.pop(key, None)
        timestamp = time.time()
        name = (title[:29].rstrip() + "…") if len(title) > 30 else title or "Web page"
        self._web_sources[key] = Source(name, file, timestamp)
        self._web_requests[key] = AudioRequest(key, timestamp, text)
        self.refresh_sources()
        # The default selection may already point to the first source.
        if self.selected == key and self.player is not self._web_player:
            self.selected = None
        if self.selected == key:
            self.reset_autoplay()
            self.update_automation()
        else:
            self.switch_source(key)
        self.play_request(self._web_requests[key])

    def update(self):
        self._refresh_timer = None
        try:
            if self._hotkey_focus.is_set() or (ACTIVATE and kernel.WaitForSingleObject(ACTIVATE, 0) == 0):
                self.keep_on_screen()
                self._hotkey_focus.clear()
                if self.menu is not None:
                    self.close_menu(self.menu)
                self.open_playback_menu()
            self.receive_selection()
            self.read_command()
            self.receive_desktop_selection()
            self.drain_listened()
            sources_changed = self.refresh_sources()
            self.update_automation()
            if self._refresh_menu is not None:
                self._refresh_menu(sources_changed)
            self.update_tip()
            if self.press is None and self.rescale():
                self.keep_on_screen()
            self.redraw()
        finally:
            if not self._closing:
                self._refresh_timer = self.root.after(220, self.update)

    def log_ui_error(self, kind, error, traceback):
        reader_hook.log(f"Widget error: {error!r}")

    def keep_on_top(self):
        self.root.attributes("-topmost", True)
        self._topmost_timer = self.root.after(2000, self.keep_on_top)

    def show_menu(self, e):
        if self.menu is not None:
            self.close_menu(self.menu)
        target = self.button_at(e.x, e.y)
        if target == "play":
            self.open_playback_menu()
        elif target == "source":
            self.open_menu(actions=True)

    def place_popup(self, menu, *, above=None):
        menu.update_idletasks()
        width, height = menu.winfo_reqwidth(), menu.winfo_reqheight()
        v, top, right, bottom = work_area(self.root)
        gap = max(1, round(6*self.scale))
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width)//2
        y = self.root.winfo_rooty() - height - gap
        if above is False or (above is None and y < top):
            y = self.root.winfo_rooty() + self.root.winfo_height() + gap
        x = max(v, min(right - width, x))
        y = max(top, min(bottom - height, y))
        # Set the geometry before Windows shows the popup.
        menu.geometry(f"{width}x{height}+{x}+{y}")
        menu.update_idletasks()
        round_popup(window_handle(menu), width, height, round(9*self.scale))

    def show_help(self, e=None):
        if self.menu is not None:
            self.close_menu(self.menu)
        self.set_hover(None)
        bg = "#101010"
        menu = tk.Toplevel(self.root, bg="#393939")
        menu.withdraw()
        menu.overrideredirect(True)
        menu.attributes("-topmost", True)
        self.menu = menu
        pad = round(8 * self.scale)
        frame = tk.Frame(menu, bg=bg, padx=pad, pady=pad)
        frame.pack(padx=1, pady=1)

        def close():
            return self.close_menu(menu)

        tk.Button(frame, text="×", command=close, cursor="hand2", font=self.text_font,
                  bd=0, pady=0, bg=bg, fg="white", activebackground="#333333", activeforeground="white"
                  ).grid(row=0, column=1, sticky="e")
        for i, (name, key_name) in enumerate((
                ("Global", None),
                ("Open player", self.player_shortcut or "Unavailable"),
                ("Read selection", self.selection_shortcut or "Unavailable"),
                ("Player", None),
                ("Read clipboard", "Ctrl+V"),
                ("Play / pause", "Space"),
                ("Stop", "End"),
                ("Skip 10 s", "←   →"),
                ("Go to start", "Home"),
                ("Slower / faster / 1×", "−   +   0"),
                ("Time left / total", "R"),
                ("Auto / SV / EN", "A   S   E"),
                ("Close menu", "Esc"),
                ("Sources", None),
                ("Select source", "↓   ↑   Enter"),
                ("Find source", "Type a name"),
                ("Prefetch column", "→"),
                ("Remove selection", "Del"),
                ("Sources and tools", "Shift+F10"))):
            if key_name is None:
                tk.Label(frame, text=name, bg=bg, fg="#aaaaaa", font=self.text_font, bd=0, pady=0).grid(
                    row=i, column=0, sticky="w", pady=(pad if i else 0, 0))
                continue
            tk.Label(frame, text=name, bg=bg, fg="#eeeeee", font=self.text_font, bd=0, pady=0).grid(
                row=i, column=0, sticky="w", padx=(0, pad*2))
            tk.Label(frame, text=key_name, bg=bg, fg="white", font=self.text_font, bd=0, pady=0).grid(
                row=i, column=1, sticky="e")
        menu.bind("<Escape>", lambda e: close())
        def leave():
            if self.menu is menu:
                focus = menu.focus_displayof()
                if not focus or focus.winfo_toplevel() != menu:
                    close()
        menu.bind("<FocusOut>", lambda e: menu.after_idle(leave))
        self.place_popup(menu)
        menu.deiconify()
        menu.focus_force()
        return "break"

    def toggle_remaining(self, event=None):
        if self.player.seek_range()[2]:
            self.show_remaining = not self.show_remaining
            self.save()
            if self._refresh_menu:
                self._refresh_menu(False)
        return "break"

    def create_timeline(self, frame, bg, pad):
        row = tk.Frame(frame, bg=bg)
        current = tk.Label(row, text="0:00", font=self.text_font, bg=bg, fg="white")
        end = tk.Label(row, text="–:––", font=self.text_font, bg=bg, fg="#bbbbbb")
        end.bind("<ButtonPress-1>", self.toggle_remaining)
        current.pack(side="left")
        end.pack(side="right")
        track = tk.Canvas(row, width=1, height=4*pad, bg=bg, bd=0, highlightthickness=0)
        track.pack(side="left", fill="both", expand=True, padx=pad)
        width = max(2, pad // 2)
        rail = track.create_line(0, 0, 0, 0, width=width, fill="#505050", capstyle="round")
        progress = track.create_line(0, 0, 0, 0, width=width, fill="white", capstyle="round", tags="seek")
        thumb = track.create_oval(0, 0, 0, 0, fill="white", outline="", tags="seek")
        drag = last_draw = None

        def draw(e=None):
            nonlocal last_draw
            timestamp, duration, complete = self.player.seek_range()
            if drag is not None and drag[:2] == (self.player, self.player._gen):
                timestamp, duration, complete = drag[2:]
            x, y = track.winfo_width() - pad, track.winfo_height() // 2
            middle = pad + round((x - pad) * min(1, timestamp / duration)) if duration else None
            length = format_time(duration) + ("" if complete else "+") if duration else "–:––"
            if complete and self.show_remaining:
                seconds = math.ceil(max(0, duration - timestamp) / (1000 * self.player.speed))
                length = "−" + format_time(seconds * 1000)
            display = (format_time(timestamp), length, x, y, middle)
            if display == last_draw:
                return
            if last_draw is None or display[0] != last_draw[0]:
                current.configure(text=display[0])
            if last_draw is None or display[1] != last_draw[1]:
                end.configure(text=display[1], cursor="hand2" if complete else "arrow")
                track.configure(cursor="hand2" if duration else "arrow")
                track.itemconfigure("seek", state="normal" if duration else "hidden")
            if last_draw is None or display[2:4] != last_draw[2:4]:
                track.coords(rail, pad, y, x, y)
            if middle is not None:
                track.coords(progress, pad, y, middle, y)
                track.coords(thumb, middle-pad, y-pad, middle+pad, y+pad)
            last_draw = display

        def seek(e, begin=False, release=False):
            nonlocal drag
            _, duration, complete = self.player.seek_range()
            version = (self.player, self.player._gen)
            if not duration or (not begin and (drag is None or drag[:2] != version)):
                drag = None
                return
            if not begin:
                # Keep the gesture anchored while the next clip arrives.
                duration, complete = drag[3:]
            fraction = (e.x - pad) / max(1, track.winfo_width() - 2*pad)
            timestamp = min(duration - 1, round(duration * min(1, max(0, fraction))))
            if release:
                drag = None
                self.player.seek_to(timestamp)
            else:
                drag = (*version, timestamp, duration, complete)
            draw()

        track.bind("<Configure>", draw)
        track.bind("<ButtonPress-1>", lambda e: seek(e, begin=True))
        track.bind("<B1-Motion>", seek)
        track.bind("<ButtonRelease-1>", lambda e: seek(e, release=True))
        return row, draw

    def choose_language(self, language):
        key = self.selected
        if key is None or language == self.languages.get(key, "auto"):
            return
        if language == "auto":
            self.languages.pop(key, None)
        else:
            self.languages[key] = language
        if key in self._web_requests:
            self._web_requests[key] = replace(self._web_requests[key], language=language)
        if key in self._audio_requests:
            self._audio_requests[key] = replace(self._audio_requests[key], language=language)
        self.player.change_language(key, language)
        self.update_automation()
        self.save()
        if self._refresh_menu:
            self._refresh_menu(False)

    def open_playback_menu(self):
        self.set_hover(None)
        menu = tk.Toplevel(self.root, bg="#363636")
        menu.withdraw()
        menu.overrideredirect(True)
        menu.attributes("-topmost", True)
        self.menu = menu
        bg, panel, fg = "#101010", "#242424", "#f4f4f4"
        pad = max(2, round(4*self.scale))
        frame = tk.Frame(menu, bg=bg, padx=pad, pady=pad)
        frame.pack(fill="both", expand=True, padx=1, pady=1)

        controls = tk.Frame(frame, bg=bg)
        controls.pack(fill="x")
        for i in range(3):
            controls.columnconfigure(i, minsize=round(46*self.scale), weight=1, uniform="controls")

        pills = {color: tk.PhotoImage(master=menu, data=menu_icon_data("pill", self.scale, color),
                                     format="png") for color in (panel, fg, "#393939")}

        def highlight(button, hover):
            if button.cget("fg") == bg:  # Keep the active language legible.
                return
            enabled = str(button.cget("state")) != "disabled"
            button.configure(image=pills["#393939" if hover and enabled else panel])

        def button(row, column, text, command):
            b = tk.Button(controls, text=text, command=command, bg=bg, fg=fg,
                          activebackground="#383838", activeforeground="white", bd=0,
                          disabledforeground="#777777", highlightthickness=1, highlightbackground=bg,
                          highlightcolor="#acacac", cursor="hand2", relief="flat",
                          padx=pad//2, pady=pad//2, font=self.text_font)
            if row:
                b.configure(compound="center", image=pills[panel], padx=0, pady=0, activebackground=bg)
                b.bind("<Enter>", lambda e: highlight(b, True))
                b.bind("<Leave>", lambda e: highlight(b, False))
            b.grid(row=row, column=column, sticky="nsew", pady=(pad//2 if row else 0, 0))
            def activate(event):
                b.invoke()
                return "break"
            b.bind("<Return>", activate)
            return b

        def toggle():
            self.play_pause()
            update()

        icons = {name: tk.PhotoImage(master=menu, data=menu_icon_data(name.lower(), self.scale, fg),
                                    format="png") for name in ("Play", "Pause")}
        back = button(0, 0, "−10 s", lambda: self.player.jump_by(-10))
        play = button(0, 1, "Play", toggle)
        forward = button(0, 2, "+10 s", lambda: self.player.jump_by(10))

        wheel = self.speed_wheel = SpeedWheel(controls, self.scale, self.player.speed, self.choose_speed)
        wheel.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(pad//2, 0))
        attach_menu_tip, hide_menu_tip = self._menu_tips(menu)
        attach_menu_tip(wheel, lambda: "Scroll to change speed")
        wheel.bind("<<SpeedAdjust>>", hide_menu_tip)
        menu.bind("<MouseWheel>", wheel.scroll)
        choices = {}
        for i, (code, label) in enumerate((("auto", "Auto"), ("sv", "SV"), ("en", "EN"))):
            choices[code] = button(2, i, label, lambda lang=code: self.choose_language(lang))
        timeline_row, draw_time = self.create_timeline(frame, bg, pad)
        # Pick a side once at full height. The timeline grows away from the widget.
        play.configure(image=icons["Play"])
        timeline_row.pack(fill="x", pady=(pad, 0))
        menu.update_idletasks()
        above = self.root.winfo_rooty() - menu.winfo_reqheight() - round(6*self.scale) >= work_area(self.root)[1]
        timeline_row.pack_forget()
        visible = False
        last_controls = None

        def update(*args, **kwargs):
            nonlocal visible, last_controls
            state = self.player.state
            active = state in ("paused", "playing", "loading")
            if active != visible:
                visible = active
                if active and above:
                    timeline_row.pack(fill="x", before=controls, pady=(0, pad))
                elif active:
                    timeline_row.pack(fill="x", pady=(pad, 0))
                else:
                    timeline_row.pack_forget()
                if menu.winfo_ismapped():
                    self.place_popup(menu, above=above)
            if active:
                draw_time()
            can_play = active or self.has_response()
            language = self.languages.get(self.selected, "auto")
            current_controls = (state, can_play, self.player.speed, self.selected, language)
            if last_controls == current_controls:
                return
            last_controls = current_controls
            action = "Pause" if state in ("playing", "loading") else "Play"
            play.configure(text=action, image=icons[action])
            for b, allowed in ((back, active), (forward, active), (play, can_play)):
                b.configure(state="normal" if allowed else "disabled", cursor="hand2" if allowed else "arrow")
            wheel.sync(self.player.speed)
            for code, choice in choices.items():
                selected = code == language
                choice.configure(image=pills[fg if selected else panel], fg=bg if selected else fg,
                                 activeforeground=bg if selected else fg,
                                 cursor="hand2" if self.selected else "arrow",
                                 state="normal" if self.selected else "disabled")

        self._refresh_menu = update
        update()
        def leave():
            if self.menu is menu:
                focus = menu.focus_displayof()
                if focus is None or focus.winfo_toplevel() != menu:
                    self.close_menu(menu)
        menu.bind("<FocusOut>", lambda e: menu.after_idle(leave))
        menu.bind("<Escape>", lambda e: self.close_menu(menu))
        self.place_popup(menu, above=above)
        menu.deiconify()
        menu.lift()
        self.bind_playback_keys(menu)
        menu.focus_force()

    def _menu_tips(self, menu):
        spaces = round(5*self.scale)
        icon_margin = round(2*self.scale)
        menu_tip = tip_timer = None

        def hide_menu_tip(_event=None):
            nonlocal tip_timer, menu_tip
            if tip_timer is not None:
                menu.after_cancel(tip_timer)
                tip_timer = None
            if menu_tip is not None:
                if menu_tip.winfo_exists():
                    menu_tip.destroy()
                menu_tip = None

        def show_menu_tip(widget, text):
            nonlocal tip_timer, menu_tip
            tip_timer = None
            if self.menu != menu or not widget.winfo_exists():
                return
            menu_tip = tooltip_window(menu)
            tk.Label(menu_tip, text=text(), bg="#242424", fg="#f1f1f1", font=self.text_font,
                     wraplength=round(240*self.scale), padx=spaces, pady=icon_margin).pack()
            menu_tip.update_idletasks()
            v, top, h, bottom = work_area(menu)
            width, height = menu_tip.winfo_reqwidth(), menu_tip.winfo_reqheight()
            round_popup(window_handle(menu_tip), width, height, round(5*self.scale))
            xx = menu.winfo_rootx() + menu.winfo_width() + icon_margin
            if xx+width > h:
                xx = menu.winfo_rootx()-width-icon_margin
            yy = widget.winfo_rooty() + (widget.winfo_height()-height)//2
            move_window(menu_tip, max(v, min(h-width, xx)), max(top, min(bottom-height, yy)))
            menu_tip.deiconify()

        def attach_menu_tip(widget, text, focus_tip=False):
            def schedule(_event):
                nonlocal tip_timer
                hide_menu_tip()
                tip_timer = menu.after(450, lambda: show_menu_tip(widget, text))

            widget.bind("<Enter>", schedule, add="+")
            for event in ("<Leave>", "<ButtonPress-1>"):
                widget.bind(event, hide_menu_tip, add="+")
            if focus_tip:
                widget.bind("<FocusIn>", schedule, add="+")
                widget.bind("<FocusOut>", hide_menu_tip, add="+")

        def on_destroy(event):
            if event.widget is menu:
                hide_menu_tip()

        menu.bind("<Destroy>", on_destroy, add="+")
        return attach_menu_tip, hide_menu_tip

    def open_menu(self, *, actions=False, via_hover=False):
        if not via_hover:
            self.set_hover(None)
        if self.menu is not None:
            self.close_menu(self.menu)
            return
        self.refresh_sources()
        edge, bg, fg, selection = "#393939", "#0d0d0d", "#f1f1f1", "#292929"
        hover_color, pressed_color = "#1e1e1e", "#353535"
        menu = tk.Toplevel(self.root, bg=edge)
        menu.withdraw()
        menu.title("Select source")
        menu.overrideredirect(True)
        menu.attributes("-topmost", True)
        self.menu = menu
        frame = tk.Frame(menu, bg=bg, padx=round(5*self.scale), pady=round(3*self.scale))
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        table = tk.Frame(frame, bg=bg)
        table.pack(fill="x")
        spaces = round(5*self.scale)
        icon_margin = round(2*self.scale)
        status_labels = {"off": "Off", "on": "Waiting for text", "loading": "Preparing",
                         "playable": "Playable", "ready": "Ready", "error": "Failed"}
        icons = {}
        for shape in ("expand", "collapse", "download", *status_labels):
            color = "#bbbbbb" if shape in ("download", "off", "on") else "#ffffff"
            icons[shape] = tk.PhotoImage(master=menu, data=menu_icon_data(shape, self.scale, color), format="png")
        attach_menu_tip, hide_menu_tip = self._menu_tips(menu)

        def update_tools_button():
            more.configure(text="Hide tools" if actions else "Show tools",
                           image=icons["collapse" if actions else "expand"], bg=selection if actions else bg)

        more = tk.Button(table, command=lambda: toggle_tools(), cursor="hand2", relief="flat",
                         activebackground=pressed_color, highlightthickness=1, highlightbackground=bg,
                         highlightcolor="#8c8c8c", width=round(24*self.scale), height=round(14*self.scale)-2, bd=0)
        update_tools_button()
        more.grid(row=0, column=0, sticky="w")
        more.bind("<Return>", lambda e: toggle_tools())
        attach_menu_tip(more, lambda: more.cget("text") + " · Shift+F10", focus_tip=True)
        prefetch = tk.Label(table, text="Prefetch", image=icons["download"], bg=bg, bd=0, pady=icon_margin)
        prefetch.grid(row=0, column=1, sticky="ew")
        attach_menu_tip(prefetch, self.audio_status_text)
        tk.Frame(table, bg="#272727", height=1).grid(row=1, column=0, columnspan=2, sticky="ew",
                                                     padx=icon_margin, pady=(0, icon_margin))
        surface = tk.Canvas(table, bg=bg, bd=0, highlightthickness=0, takefocus=False)
        surface.grid(row=2, column=0, columnspan=2, sticky="ew")
        table.columnconfigure(0, weight=1)
        scrollbar = tk.Scrollbar(table, orient="vertical", command=surface.yview)
        surface.configure(yscrollcommand=scrollbar.set)
        rows = tk.Frame(surface, bg=bg)
        row_window = surface.create_window(0, 0, window=rows, anchor="nw")
        rows.columnconfigure(0, weight=1)
        surface.bind("<Configure>", lambda e: surface.itemconfigure(row_window, width=e.width))
        source_buttons, controls = {}, {}
        listed = ()
        displayed_selection = None
        hovered_row = None
        in_dialog = False
        latest = time.monotonic()
        row_click = False
        pending_update = None
        release_time = focus_timer = pointer_timer = None

        def cleanup_menu(e):
            if e.widget == menu:
                for timestamp in (release_time, focus_timer, pointer_timer):
                    if timestamp is not None:
                        menu.after_cancel(timestamp)

        menu.bind("<Destroy>", cleanup_menu, add="+")

        def paint_row(key):
            marked = key == self.selected
            hover = key == hovered_row
            color = pressed_color if marked and hover else selection if marked else hover_color if hover else bg
            for button in (source_buttons[key], controls[key]):
                button.configure(bg=color, highlightbackground=color)

        def row_hover(key):
            nonlocal hovered_row
            previous_item, hovered_row = hovered_row, key
            for row in (previous_item, hovered_row):
                if row in source_buttons:
                    paint_row(row)

        def choose(key, return_to_player=False):
            updated = self.refresh_sources()
            if key not in self.sources:
                refresh_list(True)
                return
            self.switch_source(key)
            if return_to_player:
                self.close_menu(menu)
                self.open_playback_menu()
            elif actions:
                self.close_menu(menu)
            else:
                refresh_list(updated, follow_selection=True)

        def close_web(key):
            self.close_menu(menu)
            self.remove_web_source(key)
            return "break"

        def toggle_prefetch(key):
            nonlocal latest, in_dialog
            hide_menu_tip()
            if key not in self.sources:
                refresh_list(True)
                return
            in_dialog = True
            try:
                self.toggle_source_prefetch(key)
            finally:
                in_dialog = False
                latest = time.monotonic()
                if not via_hover and self.menu == menu and key in controls:
                    controls[key].focus_set()

        def press_row(e):
            nonlocal row_click, release_time
            if release_time is not None:
                menu.after_cancel(release_time)
                release_time = None
            row_click = True

        def finish_row_click():
            nonlocal row_click, release_time, pending_update
            release_time = None
            row_click = False
            refresh, pending_update = pending_update, None
            if refresh is not None:
                refresh_list(*refresh)

        def release_row(e):
            nonlocal release_time
            if release_time is None:
                # Let Tk run the button command before rebuilding its row.
                release_time = menu.after_idle(finish_row_click)

        prefix, typed_at = "", 0
        page_size = 8

        def move_row_focus(e):
            nonlocal prefix
            prefix = ""
            slot = e.widget.grid_info()
            row, column = slot["row"], slot["column"]
            last = len(listed) - 1
            target = {"Home": 0, "End": last, "Up": row-1, "Down": row+1,
                      "Prior": row-page_size, "Next": row+page_size}.get(e.keysym, row)
            column = {"Left": 0, "Right": 1}.get(e.keysym, column)
            neighbors = rows.grid_slaves(row=max(0, min(last, target)), column=column)
            if neighbors:
                neighbors[0].focus_set()
            return "break"

        def find_source(e):
            nonlocal prefix, typed_at
            if not e.char or not e.char.isprintable() or e.state & 0x20004:
                return
            now = time.monotonic()
            char = e.char.casefold()
            if now-typed_at >= .9:
                prefix = ""
            if not prefix and char.isspace():
                return  # Keep Space available for normal button activation.
            prefix += char
            typed_at = now
            for query in (prefix, char):
                match = next((key for key, name in listed if name.casefold().startswith(query)), None)
                if match is not None:
                    prefix = query
                    source_buttons[match].focus_set()
                    break
            return "break"

        def row_button(text, command, alignment, on_enter=None):
            button = tk.Button(rows, text=text, command=command, anchor=alignment, bd=0,
                              padx=spaces, pady=round(self.scale), bg=bg, fg=fg,
                              activebackground=pressed_color, activeforeground=fg, cursor="hand2",
                              font=self.text_font, takefocus=True, highlightthickness=1,
                              highlightbackground=bg, highlightcolor="#8c8c8c")
            def activate(e):
                (on_enter or button.invoke)()
                return "break"

            button.bind("<Return>", activate)
            for key in ("Up", "Down", "Left", "Right", "Prior", "Next", "Home", "End"):
                button.bind(f"<{key}>", move_row_focus)
            button.bind("<KeyPress>", find_source)
            button.bind("<ButtonPress-1>", press_row)
            button.bind("<ButtonRelease-1>", release_row)
            button.bind("<FocusIn>", lambda e: reveal_row(button))
            return button

        def reveal_row(button):
            surface.update_idletasks()
            height = rows.winfo_height()
            if button.winfo_exists() and height > surface.winfo_height():
                upper_edge, lower_edge = surface.yview()
                top = button.winfo_y()
                bottom = top + button.winfo_height()
                if top < upper_edge*height:
                    surface.yview_moveto(top/height)
                elif bottom > lower_edge*height:
                    surface.yview_moveto((bottom-surface.winfo_height())/height)

        def scroll(e):
            if e.delta:
                surface.yview_scroll(-1 if e.delta > 0 else 1, "units")
            return "break"

        menu.bind("<MouseWheel>", scroll)

        def menu_button(row, label, command, tips, column):
            def activate():
                self.close_menu(menu)
                command()
            button = tk.Button(row, text=label, command=activate, bd=0, padx=2, pady=1,
                              bg=bg, fg=fg, activebackground=pressed_color, disabledforeground="#747474",
                              activeforeground=fg, highlightthickness=1, highlightbackground=bg,
                              highlightcolor="#8c8c8c", font=self.text_font, cursor="hand2")
            if label in icons:
                button.configure(image=icons[label], compound="none")
            button.grid(row=0, column=column, sticky="nsew")
            row.columnconfigure(column, weight=1)
            def enter(e):
                button.invoke()
                return "break"
            button.bind("<Return>", enter)
            attach_menu_tip(button, lambda: tips, focus_tip=True)
            return button

        restart = source_actions = remove = None
        tool_rows = []

        def build_tools():
            nonlocal restart, source_actions

            def tool_row(pady=0, **options):
                row = tk.Frame(frame, **options)
                row.pack(fill="x", pady=pady)
                tool_rows.append(row)
                return row

            for name in ("Name", "Paste", "Folder", "Corner", "Help", "Quit", "Restart", "Remove selection"):
                icons[name] = tk.PhotoImage(master=menu, data=menu_icon_data(name, self.scale*1.14, fg),
                                            format="png")
            tool_row(bg=edge, height=1, pady=2)
            source_actions = tool_row(bg=bg)
            restart = menu_button(source_actions, "Restart", lambda: self.play_pause(from_start=True),
                                  "Restart latest response", 0)
            autoplay = menu_button(source_actions, "Autoplay", self.toggle_autoplay,
                                   "Disable autoplay" if self.autoplay else "Enable autoplay", 2)
            autoplay.configure(image=icons["on" if self.autoplay else "off"], compound="right", padx=icon_margin)
            tool_row(bg=edge, height=1, pady=icon_margin)
            tools = tool_row(bg=bg, pady=icon_margin)
            for i, (label, command, tips) in enumerate((
                    ("Name", self.toggle_size, "Show source name" if self.compact else "Hide source name"),
                    ("Paste", self.paste_selection, "Read clipboard locally · Ctrl+V"),
                    ("Folder", self.open_folder, "Open text folder"),
                    ("Corner", self.move_to_corner, "Move widget to corner"),
                    ("Help", self.show_help, "Keyboard shortcuts · F1"),
                    ("Quit", self.shutdown, "Quit widget"))):
                button = menu_button(tools, label, command, tips, i)
                button.configure(pady=icon_margin)
                tools.columnconfigure(i, uniform="tools", weight=1)

        def toggle_tools(event=None):
            nonlocal actions, via_hover, remove
            hide_menu_tip()
            actions = not actions
            update_tools_button()
            if via_hover:
                via_hover = False
                more.focus_force()
            if actions:
                build_tools()
            else:
                focus = menu.focus_displayof()
                if focus is not None and focus not in source_buttons.values() and focus not in controls.values():
                    more.focus_set()
                for row in tool_rows:
                    row.destroy()
                tool_rows.clear()
                remove = None
            refresh_list(False)
            self.place_popup(menu)
            return "break"

        if actions:
            build_tools()
        menu.bind("<Shift-F10>", toggle_tools)

        def refresh_list(changed, follow_selection=False):
            nonlocal listed, displayed_selection, pending_update, remove
            if row_click:
                changed_now, follow_now = pending_update or (False, False)
                pending_update = (changed or changed_now, follow_selection or follow_now)
                return
            new_sources = tuple((n, self.names[n]) for n in self.sorted_sources())
            rebuild = new_sources != listed or not rows.winfo_children()
            listed = new_sources
            selection_changed = self.selected != displayed_selection
            follow_selection = follow_selection or selection_changed
            displayed_selection = self.selected
            restored_focus = None
            if rebuild:
                hide_menu_tip()
                focus = menu.focus_displayof()
                focused_cell = next(((column, key) for column in (source_buttons, controls)
                                     for key, button in column.items() if button is focus), None)
                if focused_cell:
                    menu.focus_set()
                for children in rows.winfo_children():
                    children.destroy()
                source_buttons.clear()
                controls.clear()
                left = more.winfo_reqwidth()
                symbol = max(1, self.text_font.measure("0"))
                for i, (key, name) in enumerate(listed):
                    if self.text_font.measure(name) > 24*symbol:
                        base, separator, numbers = name.rpartition(" · ")
                        end = "…"
                        if separator and numbers.isdecimal():
                            name, end = base, f"… · {numbers}"
                        while name and self.text_font.measure(name + end) > 24*symbol:
                            name = name[:-1]
                        name += end
                    source_buttons[key] = row_button(name, lambda n=key: choose(n), "w",
                                                     lambda n=key: choose(n, return_to_player=True))
                    left = max(left, source_buttons[key].winfo_reqwidth())
                    if key in self._web_sources:
                        source_buttons[key].bind("<Delete>", lambda e, n=key: close_web(n))
                        attach_menu_tip(source_buttons[key], lambda n=key: f"{self.names[n]} · Del removes the selection")
                    controls[key] = row_button("Off", lambda n=key: toggle_prefetch(n), "center")
                    controls[key].configure(image=icons["off"], compound="none", padx=icon_margin)
                    attach_menu_tip(controls[key], lambda n=key: (
                        f"{status_labels[self.prefetch_status(n)]} · Disable prefetch"
                        if n in self.prefetch_sources else "Enable prefetch"), focus_tip=True)
                    source_buttons[key].grid(row=i, column=0, sticky="nsew")
                    controls[key].grid(row=i, column=1, sticky="nsew")
                    for button in (source_buttons[key], controls[key]):
                        button.bind("<Enter>", lambda e, n=key: row_hover(n), add="+")
                        button.bind("<Leave>", lambda e: row_hover(None), add="+")
                if not listed:
                    empty = tk.Label(rows, text="No responses yet", bg=bg, fg=fg, anchor="w",
                                     font=self.text_font, padx=spaces)
                    empty.grid(row=0, column=0, columnspan=2, sticky="ew")
                    left = empty.winfo_reqwidth()
                right = icons["download"].width() + 4*icon_margin+4
                widths = (left, right)
                for column, width in enumerate(widths):
                    table.columnconfigure(column, minsize=width)
                    rows.columnconfigure(column, minsize=width)
                rows.update_idletasks()
                row_height = max(k.winfo_reqheight() for k in rows.winfo_children())
                height = rows.winfo_reqheight()
                visible_height = min(height, page_size*row_height)
                surface.configure(width=sum(widths), height=visible_height,
                              scrollregion=(0, 0, sum(widths), height), yscrollincrement=row_height)
                if visible_height < height:
                    scrollbar.grid(row=2, column=2, sticky="ns")
                else:
                    scrollbar.grid_remove()
                if focused_cell:
                    column, key = focused_cell
                    restored_focus = column.get(key) or source_buttons.get(self.selected)
                    if restored_focus:
                        restored_focus.focus_set()
            for key, control in controls.items():
                status = self.prefetch_status(key)
                if control.cget("text") != status_labels[status]:
                    control.configure(text=status_labels[status], image=icons[status])
                if rebuild or changed or follow_selection:
                    paint_row(key)
            if actions:
                if remove is not None and selection_changed:
                    hide_menu_tip()
                    remove.destroy()
                    remove = None
                if remove is None and self.selected in self._web_sources:
                    remove = menu_button(source_actions, "Remove selection",
                                         lambda key=self.selected: self.remove_web_source(key),
                                         "Remove selection and audio · Del", 1)
                enabled = self.has_response()
                state = "normal" if enabled else "disabled"
                if str(restart.cget("state")) != state:
                    restart.configure(state=state, cursor="hand2" if enabled else "arrow")
            if rebuild or (actions and selection_changed):
                self.place_popup(menu)
            if restored_focus:
                reveal_row(restored_focus)
            elif (rebuild or follow_selection) and self.selected in source_buttons:
                reveal_row(source_buttons[self.selected])

        def close_on_blur():
            nonlocal focus_timer
            focus_timer = None
            if not (in_dialog or row_click or via_hover):
                focus = menu.focus_displayof()
                if focus is None or focus.winfo_toplevel() != menu:
                    self.close_menu(menu)

        def focus_leaves(e):
            nonlocal focus_timer
            if self.menu == menu and focus_timer is None:
                focus_timer = menu.after_idle(close_on_blur)

        menu.bind("<FocusOut>", focus_leaves)
        menu.bind("<Escape>", lambda e: self.close_menu(menu))
        self._refresh_menu = refresh_list
        refresh_list(True)
        menu.deiconify()
        menu.lift()
        if via_hover:
            def follow_pointer():
                nonlocal latest, pointer_timer
                pointer_timer = None
                if not via_hover:
                    return
                px, py = self.root.winfo_pointerxy()
                rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
                mx, my = menu.winfo_rootx(), menu.winfo_rooty()
                over_widget = self.button_at(px-rx, py-ry) == "source"
                over_menu = mx <= px < mx+menu.winfo_width() and my <= py < my+menu.winfo_height()
                current = time.monotonic()
                if in_dialog or row_click or over_widget or over_menu:
                    latest = current
                elif current-latest >= .28:
                    self.close_menu(menu)
                    return
                pointer_timer = menu.after(50, follow_pointer)

            pointer_timer = menu.after(50, follow_pointer)
        else:
            source_buttons.get(self.selected, menu).focus_force()

    def close_menu(self, menu):
        if menu == self.menu:
            if self.speed_wheel:
                self.speed_wheel.finish()
                self.speed_wheel = None
            self.menu = None
            self._refresh_menu = None
            menu.destroy()

    def open_folder(self):
        folder = reader_paths.response_folder(reader_hook.TEXT_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def shutdown(self):
        self._closing = True
        self.desktop_reader.close()
        if self._hotkey_thread:
            user32.PostThreadMessageW(self._hotkey_thread, 0x0012, 0, 0)
        for timestamp in (self._refresh_timer, self._topmost_timer):
            if timestamp is not None:
                self.root.after_cancel(timestamp)
        self.hide_tip()
        if self.menu is not None:
            self.close_menu(self.menu)
        if self.terminal_watcher is not None:
            self.terminal_watcher.close()
        self.drain_listened()
        self.save()
        if self._web_player is not None:
            self._web_player.shutdown()
        self._claude_player.shutdown()
        self.surface.close()
        self.root.destroy()

    def move_widget(self, x, y):
        move_window(self.root, x, y)

    def move_to_corner(self):
        _, _, h, b = work_area(self.root)
        self.move_widget(h - self.width - round(18 * self.scale), b - self.height - round(42 * self.scale))
        self.save()

    def keep_on_screen(self):
        v, t, h, b = work_area(self.root)
        x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
        new_x, new_y = max(v, min(h - self.width, x)), max(t, min(b - self.height, y))
        if (x, y) != (new_x, new_y):
            self.move_widget(new_x, new_y)

    def place_widget(self):
        pos = self.preferences.get("pos")
        if isinstance(pos, list) and len(pos) == 2 and all(type(v) is int and abs(v) < 100_000 for v in pos):
            x, y = pos
            if "compact" not in self.preferences and self.compact:
                x += round((NORMAL.width-MINI.width)*self.scale)
            self.move_widget(x, y)
        else:
            self.move_to_corner()
        self.keep_on_screen()

    def on_playback_wheel(self, e):
        if e.delta and self.button_at(e.x, e.y) == "play":
            self.player.jump_by(10 if e.delta > 0 else -10)
            return "break"

    def step_speed(self, step):
        if self.speed_wheel:
            return self.speed_wheel.step(step)
        index = SPEEDS.index(self.player.speed) + step
        if 0 <= index < len(SPEEDS):
            self.choose_speed(SPEEDS[index])

    def choose_speed(self, speed):
        if self.player.speed == speed:
            return
        self.player.set_speed(speed)
        self.save()
        if self._refresh_menu:
            self._refresh_menu(False)

    def on_motion(self, e):
        if self.press is None:
            self.set_hover(self.button_at(e.x, e.y))
            if self.hand_cursor and self._cursor == "hand2":
                user32.SetCursor(self.hand_cursor)

    def on_press(self, e):
        self.hide_tip()
        name = self.button_at(e.x, e.y)
        if not self.playback_actions(*self.player.status()).get(name):
            name = None
        self.press = (e.x_root, e.y_root, self.root.winfo_rootx(), self.root.winfo_rooty(), name)
        self.redraw()

    def on_drag(self, e):
        if self.press is None:
            return
        x0, y0, wx, wy, _ = self.press
        if self.dragging or abs(e.x_root - x0) + abs(e.y_root - y0) > round(4*self.scale):
            if not self.dragging:
                self.dragging = True
                if self.menu is not None:
                    self.close_menu(self.menu)
                self.redraw()
            self.move_widget(wx + e.x_root - x0, wy + e.y_root - y0)

    def on_release(self, e):
        if self.press is None:
            return
        x0, y0, _, _, name = self.press
        self.press = None
        dragged, self.dragging = self.dragging, False
        if dragged or abs(e.x_root - x0) + abs(e.y_root - y0) > round(4*self.scale):
            self.rescale()
            self.keep_on_screen()
            self.save()
        elif name and name == self.button_at(e.x, e.y) and self.playback_actions(*self.player.status())[name]:
            if name == "source":
                sources_changed = self.refresh_sources()
                self.switch_source()
                if self.menu is None:
                    self.open_menu()
                elif self._refresh_menu is not None:
                    self._refresh_menu(sources_changed, follow_selection=True)
            elif name == "play":
                self.play_pause()
            elif name == "stop":
                self.stop_playback()
            if self.hover and self.hover != "source" and self.menu is None:
                self._tooltip_timer = self.root.after(450, lambda: self.show_tip(self.hover))
        self.redraw()

    def play_pause(self, from_start=False):
        self.desktop_reader.cancel()
        selected = self.selected
        self.refresh_sources()
        if selected is not None and selected != self.selected:
            return
        state, playing_source = self.player.status()
        if not from_start and playing_source == self.selected and state in ("loading", "playing", "paused"):
            self.player.toggle_pause()
            return
        source = self.sources.get(self.selected)
        if source is None or source.modified_at == 0:
            return
        request = self._audio_requests.get(self.selected)
        if request is None or request.modified_at != source.modified_at:
            request = self.read_audio_request(self.selected, source)
        if request is not None:
            if from_start:
                self.player.forget_position(self.selected)
            self.play_request(request)

    def read_audio_request(self, key, source):
        if key in self._web_requests:
            return self._web_requests[key]
        try:
            with source.file.open(encoding="utf-8") as stream:
                text, mtime = stream.read(), os.fstat(stream.fileno()).st_mtime
        except (OSError, UnicodeError) as error:
            if key == self.selected and self._read_error != key:
                reader_hook.log(f"Could not read the response: {error!r}")
        else:
            if text.strip():
                if key == self.selected:
                    self._read_error = None
                return AudioRequest(key, mtime, text, self.languages.get(key, "auto"))
        if key == self.selected:
            self._read_error = key
        return None

    def play_request(self, request):
        self._pending_autoplay = None
        self._played_version = request.source, request.modified_at
        self.hide_tip()
        self.player.start_playback(request.text, request.source, request.modified_at, request.language)


ACTIVATE = None

if __name__ == "__main__":
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.SetEvent.argtypes = (wintypes.HANDLE,)
    ACTIVATE = kernel.CreateEventW(None, False, False, "Local\\ClaudeReaderActivate")
    if single_instance():
        try:
            reader_paths.import_tab_bindings(terminal.TAB_BINDINGS, reader_hook.write_atomic)
            watcher = terminal.TerminalWatcher(terminal.TAB_BINDINGS) if terminal.BRIDGE.is_file() else None
            controller = Controller(watcher)
            if "--welcome" in sys.argv:
                controller.root.after(500, controller.show_welcome)
            controller.root.mainloop()
        except Exception as error:
            reader_hook.log(f"Could not start widget: {error!r}")
            if not {"--background", "--bakgrund"}.intersection(sys.argv):
                user32.MessageBoxW(None, f"Could not start playback. See {reader_hook.LOG_FILE}",
                                   APP_NAME, 0x10)
            sys.exit(1)
    elif ACTIVATE and not {"--background", "--bakgrund"}.intersection(sys.argv):
        kernel.SetEvent(ACTIVATE)
