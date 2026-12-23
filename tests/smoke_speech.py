"""Verify the installed voices and decoder using synthetic input without speakers."""
import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import reader_hook
import tempo_audio


async def check(root):
    assert reader_hook.DATA_DIR == root
    assert Path(reader_hook.ffmpeg_executable()) == root / "tools" / "ffmpeg.exe"
    with tempfile.TemporaryDirectory(dir=root) as folder:
        for language, text in (("en", "This is a test of the local voice."),
                               ("sv", "Det här är ett test av den lokala rösten.")):
            audio = Path(folder) / f"{language}.mp3"
            session = reader_hook.PiperSession(language)
            try:
                await asyncio.wait_for(session.write_clip(text, audio), 30)
            finally:
                await session.close()
            pcm = b"".join([block async for block in tempo_audio.pcm_blocks(audio, 0, 1.25)])
            assert len(pcm) > 12000 and any(pcm), language
            print(f"{language}: {len(pcm)} bytes of local audio at 1.25x")


if __name__ == "__main__":
    asyncio.run(check(Path(sys.argv[1])))
