"""Export the Windows MINI player states to one transparent web sprite sheet."""
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import widget_surface as ws

repo = Path(__file__).resolve().parents[1]
widget = repo / "docs" / "media" / "widget.png"
states = ("idle", "playing", "paused")
buttons = ("source", "play", "stop")
columns = [(None, None)] + [(b, None) for b in buttons] + [(b, b) for b in buttons]


def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def render():
    # Keep the actual DIB renderer. Only the calls targeting a visible window are stubbed.
    with patch.object(ws.u, "GetWindowLongW", return_value=0), \
         patch.object(ws.u, "SetWindowLongW"), patch.object(ws.u, "UpdateLayeredWindow", return_value=True):
        surface = ws.WidgetSurface(None)
        surface.resize(ws.MINI, 4)
        w, h = surface.width, surface.height
        rows = bytearray()
        try:
            for state in states:
                cells = []
                for hover, pressed in columns:
                    surface.show(ws.ViewState("", state, True, state != "idle", hover, pressed))
                    pixels = bytearray(surface.bitmap.read_pixels())
                    # The desktop emits premultiplied monochrome BGRA. PNG uses straight RGBA.
                    for i in range(0, len(pixels), 4):
                        alpha = pixels[i + 3]
                        if 0 < alpha < 255:
                            pixels[i] = pixels[i+1] = pixels[i+2] = min(255, pixels[i] * 255 // alpha)
                    cells.append(pixels)
                for y in range(h):
                    rows.append(0)
                    for cell in cells:
                        rows.extend(cell[y*w*4:(y+1)*w*4])
        finally:
            surface.close()
    header = struct.pack(">IIBBBBB", w * len(columns), h * len(states), 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


class SiteWidget(unittest.TestCase):
    def test_compact_dimensions(self):
        css = (repo / "docs" / "style.css").read_text(encoding="utf-8")
        player = css.split(".player {", 1)[1].split("}", 1)[0]
        self.assertIn('url("media/widget.png")', player)
        self.assertIn(f"width: {2 * ws.MINI.width}px", player)
        self.assertIn(f"height: {2 * ws.HEIGHT}px", player)
        edges = (0, ws.MINI.source_right, ws.MINI.play_right, ws.MINI.width)
        widths = " ".join(f"{2 * (b-a)}px" for a, b in zip(edges, edges[1:]))
        self.assertIn(f"grid-template-columns: {widths}", player)

    def test_desktop_artwork(self):
        # Compare dimensions and pixels, independent of zlib's compression level.
        def pixels(png):
            return png[16:29], zlib.decompress(png.split(b"IDAT", 1)[1])

        self.assertTrue(pixels(widget.read_bytes()) == pixels(render()),
                        "Refresh the preview with python tests/test_site_widget.py --update")


if __name__ == "__main__":
    if sys.argv[1:] == ["--update"]:
        widget.write_bytes(render())
    else:
        unittest.main()
