"""Save the latest Claude Code response locally. The player handles speech and audio."""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from contextlib import asynccontextmanager
from contextvars import ContextVar

import terminal_tabs as terminal
from reader_paths import DATA_DIR, STATE_DIR, TEXT_DIR, ffmpeg_executable

MODELS = {"sv": "sv_SE-nst-medium.onnx", "en": "en_US-lessac-medium.onnx"}
EDGE_VOICES = {"sv": "sv-SE-SofieNeural", "en": "en-US-JennyNeural"}
# The models already produce their own pauses. Piper adds this much extra silence.
SENTENCE_SILENCE = {"sv": 0.08, "en": 0.05}
APP_DIR = Path(__file__).resolve().parent
COMMAND_FILE = STATE_DIR / "reader.command"
LOG_FILE = STATE_DIR / "reader.log"
TMP = Path(tempfile.gettempdir()) / "readoncue"
MAX_CHUNK_LENGTH = 850
_voice_session = ContextVar("voice_session", default=None)


def log(message):
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 200_000:
            LOG_FILE.unlink()
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


# Read the latest response and window title.

def read_lines(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, TypeError):
        return []


def last_response(rows):
    """Return the text after the last tool call in the final assistant turn."""
    parts = []
    for row in reversed(rows):
        try:
            entry = json.loads(row)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        kind = entry.get("type")
        if kind not in ("assistant", "user") or entry.get("isSidechain"):
            continue
        if kind == "user":
            break
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        if any(isinstance(b, dict) and b.get("type") == "tool_use" for b in content):
            break
        text = "\n".join(b["text"] for b in content if isinstance(b, dict)
                         and b.get("type") == "text" and isinstance(b.get("text"), str))
        if text.strip():
            parts.append(text)
    return "\n\n".join(reversed(parts))


def get_response(payload):
    text = payload.get("last_assistant_message")
    if isinstance(text, str) and text.strip():
        return text
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return ""
    for attempt in range(4):
        rows = read_lines(path)
        text = last_response(rows)
        if text.strip():
            payload["_transcript_lines"] = rows
            return text
        if attempt < 3:
            time.sleep(0.15)
    return ""


def window_name(payload):
    rows = payload.pop("_transcript_lines", None)
    if not isinstance(rows, list):
        rows = read_lines(payload.get("transcript_path"))
    for row in reversed(rows):
        if '"customTitle"' in row:
            try:
                entry = json.loads(row)
            except ValueError:
                continue
            title = entry.get("customTitle") if isinstance(entry, dict) else None
            if isinstance(title, str) and title.strip():
                return safe_filename(title)
    cwd = payload.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        cwd = os.getcwd()
    course = re.search(r"\d?dv\d{3}", cwd, re.I)
    return course.group(0).lower() if course else safe_filename(Path(cwd).name or "claude")


def safe_filename(name):
    name = re.sub(r"[^\w\- ]", "", name).strip()
    name = name[:40].rstrip() or "claude"
    if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", name, flags=re.I):
        name = "_" + name
    return name


def source_file(payload):
    name = window_name(payload)
    key = session_key(payload)
    return TEXT_DIR / f"{name + '--' + key if key else name}.txt"


def session_key(payload):
    session = payload.get("session_id")
    if not isinstance(session, str) or not session.strip():
        path = payload.get("transcript_path")
        session = os.path.normcase(os.path.abspath(path)) if isinstance(path, str) and path else ""
    return hashlib.sha256(session.encode("utf-8")).hexdigest()[:24] if session else ""


def save_response(payload, text, tab):
    TEXT_DIR.mkdir(parents=True, exist_ok=True)
    file = terminal.tab_file(TEXT_DIR, tab) if tab else source_file(payload)
    if tab:
        import msvcrt
        session = terminal.session_file(tab)
        session.parent.mkdir(parents=True, exist_ok=True)
        with session.with_suffix(".lock").open("a+b") as lock:
            lock.seek(0)
            for attempt in range(40):
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if attempt == 39:
                        file = source_file(payload)
                        write_atomic(file, text + "\n")
                        return file
                    time.sleep(.015)
            # Remove the previous binding first so an interruption cannot leave an ambiguous association.
            session.unlink(missing_ok=True)
            write_atomic(file, text + "\n")
            key = session_key(payload)
            if key:
                write_atomic(session, key)
        return file
    write_atomic(file, text + "\n")
    return file


# Prepare text for speech.

SPEECH = {lang: json.loads((APP_DIR / f"speech_{lang}.json").read_text(encoding="utf-8"))
          for lang in MODELS}
HINTS = {lang: frozenset(rules["hints"].split()) for lang, rules in SPEECH.items()}
ABBREVIATIONS = {
    lang: re.compile(r"\b(?:" + "|".join(map(re.escape, rules["abbreviations"])) + r")(?!\w)", re.I)
    for lang, rules in SPEECH.items()
}
# Keep whitespace and attributes from backtracking into each other on an unfinished tag.
HTML_TAG = re.compile(r"</?[A-Za-z][\w:-]*(?:\s++[^<>\n]*+\s*)?/?>")
# Consume incomplete labels and destinations too, so later '[' characters
# don't restart the same search. Only a closing ')' makes a link speakable.
MARKDOWN_LINK = re.compile(r"!?\[(?P<label>[^\]]+)(?:\]\([^)]+(?P<closed>\)|\Z))?")


def detect_language(text):
    """Choose one voice per response. Keep Swedish for ambiguous input."""
    prose = re.sub(r"`{3}.*?(?:`{3}|\Z)|`[^`\n]*`|https?://\S+", " ", text, flags=re.S)
    sample = prose[:8000]
    words = re.findall(r"[a-zåäö]+", sample.casefold())
    english = sum(word in HINTS["en"] for word in words) + len(ABBREVIATIONS["en"].findall(sample))
    swedish = sum(word in HINTS["sv"] or bool(re.search("[åäö]", word)) for word in words)
    swedish += len(ABBREVIATIONS["sv"].findall(sample))
    return "en" if english > swedish else "sv"


def _inline_code(m, rules):
    content = m.group(1).strip()
    if " " in content and re.search(r"[\\/~]|--", content):
        return rules["inline_command"]
    if "/" in content or "\\" in content:              # Keep only the file name.
        content = re.split(r"[\\/]", content.rstrip("/\\"))[-1]
    return re.sub(r"^([\w-]+)\.(md|png|svg|py|pyw|sql|json|txt|pdf|html|docx|drawio)$", r"\1", content)


def _strip_html(text):
    parts = []
    start = 0
    while (opening := text.find("<!--", start)) != -1:
        closing = text.find("-->", opening + 4)
        if closing == -1:
            break  # No later opener can have a closing delimiter either.
        parts.append(HTML_TAG.sub(" ", text[start:opening]))
        start = closing + 3
    parts.append(HTML_TAG.sub(" ", text[start:]))
    return " ".join(parts)


def _is_table_separator(row):
    return "---" in row and re.fullmatch(r"[\s:|-]+", row) is not None


def _table_row(row):
    cells = [c.strip() for c in row.strip().strip("|").split("|")]
    cells = [c for c in cells if c and c not in ("–", "-")]
    if not cells:
        return ""
    return cells[0] + (": " + ", ".join(cells[1:]) if len(cells) > 1 else "")


def _normalize_spacing(text):
    text = re.sub(r"[ \t\u00a0\u202f]+", " ", text)
    return re.sub(r" ([.,:;!?])", r"\1", text)


def prepare_response(text, language):
    """Strip Markdown, leaving numbers and abbreviations for the selected voice."""
    rules = SPEECH[language]
    text = re.sub(r"```.*?```", "\n\n" + rules["code_block"] + "\n\n", text, flags=re.S)
    text = _strip_html(text)
    rows = text.splitlines()
    output = []
    previous_prose = False
    for i, row in enumerate(rows):
        s = row.strip()
        prose = bool(s) and not re.match(r"[#>|]|[-*+]\s|\d+[.)]\s", s)
        continuation = prose and previous_prose
        # A skipped row breaks the paragraph and cannot be continued.
        previous_prose = False
        if _is_table_separator(s):
            continue                                       # Skip table separators.
        if s.startswith("|"):
            if i + 1 < len(rows) and _is_table_separator(rows[i + 1]):
                continue                                   # Skip the header row.
            s = _table_row(s)
        if re.fullmatch(r"[-=*_ ]{3,}", s):
            continue
        previous_prose = prose and not row.endswith(("  ", "\\"))
        s = re.sub(r"^#{1,6}\s*", "", s)
        s = re.sub(r"^[-*+]\s+", "", s)
        s = re.sub(r"^>\s?", "", s)
        if continuation:
            output[-1] += " " + s
        else:
            output.append(s)
    text = "\n".join(output)

    text = re.sub(r"`([^`\n]+)`", lambda m: _inline_code(m, rules), text)
    text = MARKDOWN_LINK.sub(lambda m: m["label"] if m["closed"] else m[0], text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[A-Za-z]:\\\S+", " ", text)
    # Match balanced spacing before Markdown can turn "2 * 3 * 4" into emphasis.
    text = re.sub(r"(\d)(?:\*|[^\S\r\n]++\*[^\S\r\n]++)(?=\d)", r"\1 × ", text)
    text = re.sub(r"\*{1,3}([^*\n]+)\*{1,3}", r"\1", text)
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿]", "", text)
    text = _normalize_spacing(text)

    rows = []
    for row in text.splitlines():                          # Treat each line as a complete sentence.
        row = row.strip()
        if row and not row.rstrip("\"'”’»)]}").endswith((".", "!", "?", "…", ":", ";", ",")):
            row += "."
        rows.append(row)
    text = "\n".join(rows)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def spoken_words(text, language):
    rules = SPEECH[language]
    operators = {"*": rules["times"], **rules["comparisons"]}
    # Leave the right digit available for chains such as 2*3<=6.
    text = re.sub(r"(\d)[^\S\r\n]*+(\*|[<>]=?)[^\S\r\n]*+(?=\d)",
                  lambda m: f"{m[1]} {operators[m[2]]} ", text)
    text = re.sub(r"(\d)\s*–\s*(\d)", rules["range"], text)
    for short, word in rules["pages"].items():
        text = re.sub(r"\b" + re.escape(short) + r"\s*(?=\d)", word + " ", text)
    def expand(match):
        short = match[0].casefold()
        phrase = rules["abbreviations"][short]
        end = match.end()
        if end == len(text):
            return phrase + "."
        if short in rules["terminal_abbreviations"]:
            following = re.compile(r"\s+(\S|$)").match(text, end)
            if following and (not following[1] or following[1].isupper() or text[end] == "\n"):
                return phrase + "."
        return phrase

    text = ABBREVIATIONS[language].sub(expand, text)
    for symbol, word in rules["symbols"].items():
        text = text.replace(symbol, word)
    return _normalize_spacing(text)


def speech_text(text, language="auto"):
    if language == "auto":
        language = detect_language(text)
    return spoken_words(prepare_response(text, language), language)


def split_text(text, max_length=MAX_CHUNK_LENGTH):
    """Grow clips as the playback buffer fills, favoring natural breaks."""
    if max_length < 1:
        raise ValueError("Clip length must be positive")
    text = " ".join(text.split())
    chunks = []
    start = 0
    while start < len(text):
        limit = min(180 + start, max_length)
        if len(text) - start <= limit:
            chunks.append(text[start:])
            break
        # A few extra words can complete a sentence without a mid-phrase restart.
        extended = min(limit + 32, max_length)
        window = text[start:start + extended + 1]
        ends = [m.end() - 1 for m in re.finditer(r"""[.!?…]["'”’»)\]}]* """, window)
                if m.end() - 1 >= limit / 2]
        if len(window) <= extended:
            ends.append(len(window))
        if ends and not chunks:
            # Start at the first full sentence after the minimum buffer.
            cut = ends[0]
        elif ends:
            cut = max((end for end in ends if end <= limit), default=ends[0])
        else:
            window = window[:limit + 1]
            cut = max((m.end() - 1 for m in re.finditer(r"[,;:–—] ", window)), default=0)
        if cut < limit / 2:
            cut = window.rfind(" ")
            if cut <= 0:
                cut = limit
        if len(text) - start <= extended and len(text) - start - cut <= 32:
            cut = len(text) - start
        chunks.append(window[:cut])
        start += cut
        if start < len(text) and text[start] == " ":
            start += 1
    return chunks


# Speech synthesis and playback

class PiperSession:
    """One Piper process receives a JSON object for each audio clip."""

    def __init__(self, language="sv"):
        self.model = MODELS[language]
        self.sentence_silence = SENTENCE_SILENCE[language]
        self.edge_voice = EDGE_VOICES[language]
        self.process = None
        self.fallback = False
        self.allow_edge = True

    async def close(self):
        if self.process is not None:
            if self.process.returncode is None:
                self.process.kill()
            await self.process.wait()
            self.process = None

    async def write_clip(self, text, mp3):
        if self.process is None:
            root = DATA_DIR / "piper-nst" / "piper"
            self.process = await asyncio.create_subprocess_exec(
                str(root / "piper.exe"), "--model", "../" + self.model,
                "--sentence_silence", str(self.sentence_silence),
                "--espeak_data", "espeak-ng-data", "--json-input", "--output_dir", ".",
                cwd=root, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        wav = mp3.resolve().with_suffix(".wav")
        try:
            row = json.dumps({"text": text, "output_file": str(wav)})
            self.process.stdin.write((row + "\n").encode())
            await self.process.stdin.drain()
            if not await self.process.stdout.readline() or not wav.is_file():
                raise RuntimeError("Piper returned no audio")
            encoder = await asyncio.create_subprocess_exec(
                ffmpeg_executable(), "-nostdin", "-loglevel", "error", "-y", "-i", str(wav), "-ac", "1",
                "-ar", "24000", "-b:a", "48k", "-write_xing", "0", "-id3v2_version", "0", str(mp3),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                if await encoder.wait() or not mp3.stat().st_size:
                    raise RuntimeError("Audio conversion failed")
            finally:
                if encoder.returncode is None:
                    encoder.kill()
                    await encoder.wait()
        finally:
            wav.unlink(missing_ok=True)


class VoiceStandby:
    """Keep at most one healthy local voice on the player's event loop."""

    def __init__(self, seconds=30):
        self.seconds = seconds
        self._idle = self._timer = None

    def _take(self):
        session, self._idle = self._idle, None
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        return session

    async def acquire(self, language):
        session = self._take()
        if session is not None:
            if session.model == MODELS[language] and session.process.returncode is None:
                session.allow_edge = True
                return session
            await session.close()
        return PiperSession(language)

    def store(self, session):
        if (self._idle is not None or session.fallback or session.process is None
                or session.process.returncode is not None):
            return False
        self._idle = session
        self._timer = asyncio.create_task(self._expire())
        return True

    async def _expire(self):
        await asyncio.sleep(self.seconds)
        self._timer = None
        await self.close()

    async def close(self):
        session = self._take()
        if session is not None:
            await session.close()


@asynccontextmanager
async def voice_session(language="sv", standby=None):
    session = await standby.acquire(language) if standby is not None else PiperSession(language)
    token = _voice_session.set(session)
    stored = False
    try:
        yield session
        # A cancelled synthesis can leave a stale line on Piper's stdout.
        stored = standby is not None and standby.store(session)
    finally:
        _voice_session.reset(token)
        if not stored:
            await session.close()


class TransientSpeechError(Exception):
    """A temporary synthesis failure that can be retried."""


async def edge_speech(text, mp3, voice):
    import edge_tts
    from aiohttp import ClientConnectionError, ClientResponseError
    from edge_tts.exceptions import ConnectionClosedBeforeAudio, IncompleteAudio, NoAudioReceived, WebSocketError

    try:
        await edge_tts.Communicate(text, voice, max_retries=0).save(str(mp3))
    except ClientResponseError as error:
        if error.status != 429 and not 500 <= error.status < 600:
            raise
        raise TransientSpeechError(f"HTTP {error.status}") from error
    except (ClientConnectionError, ConnectionClosedBeforeAudio, IncompleteAudio,
            NoAudioReceived, WebSocketError) as error:
        raise TransientSpeechError(type(error).__name__) from error


async def synthesize(text, mp3):
    session = _voice_session.get()
    if session is None:
        async with voice_session(detect_language(text)):
            return await synthesize(text, mp3)
    if not session.fallback:
        try:
            await asyncio.wait_for(session.write_clip(text, mp3), timeout=10 + len(text)/35)
            return
        except (OSError, RuntimeError, TimeoutError) as error:
            if not session.allow_edge:
                raise RuntimeError('Local speech failed. Cloud fallback is off for this selection.') from error
            session.fallback = True
            await session.close()
    await edge_speech(text, mp3, session.edge_voice)


def mci(command):
    from ctypes import create_unicode_buffer, windll
    buf = create_unicode_buffer(256)
    error = windll.winmm.mciSendStringW(command, buf, 254, 0)
    if error:
        raise RuntimeError(f"MCI error {error}: {command}")
    return buf.value


# Hook entry point

def write_atomic(file, text):
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                        dir=file.parent, prefix=f".{file.stem}.", suffix=".tmp")
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(text)
        for attempt in range(3):
            try:
                os.replace(tmp, file)
                return
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.02)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    args = sys.argv[1:]
    if args and args[0] in ("--stop", "--stopp"):
        write_atomic(COMMAND_FILE, "stop")
        return

    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    text = get_response(payload)
    if args and args[0] in ("--preview", "--visa"):
        sys.stdout.buffer.write((speech_text(text) + "\n").encode("utf-8"))
        return
    text = prepare_response(text, detect_language(text))
    if not text:
        return
    save_response(payload, text, terminal.current_tab())


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"error: {e!r}")
