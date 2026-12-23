"""Black playback surface with antialiased text and transparent corners."""

import ctypes
import math
import struct
import zlib
from base64 import b64encode
from ctypes import wintypes as w
from functools import lru_cache
from typing import NamedTuple

HEIGHT = 28


class Layout(NamedTuple):
    width: int
    source_right: int
    play_right: int

    @property
    def centers(self):
        return (self.source_right / 2, (self.source_right + self.play_right) / 2,
                (self.play_right + self.width) / 2 - 1)


NORMAL = Layout(126, 75, 101)
MINI = Layout(74, 24, 49)


class ViewState(NamedTuple):
    name: str
    state: str
    can_play: bool
    can_stop: bool
    hover: str | None
    pressed: str | None = None
    progress: int | None = None


def _function(dll, name, result_type, *arguments):
    function = getattr(dll, name)
    function.restype, function.argtypes = result_type, arguments
    return function


u, g = ctypes.windll.user32, ctypes.windll.gdi32
H, INT, PTR, P = w.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER
_function(u, "GetWindowLongW", w.LONG, H, INT)
_function(u, "SetWindowLongW", w.LONG, H, INT, w.LONG)
_function(u, "DrawTextW", INT, H, w.LPCWSTR, INT, P(w.RECT), w.UINT)
_function(g, "CreateCompatibleDC", H, H)
_function(g, "DeleteDC", w.BOOL, H)
_function(g, "DeleteObject", w.BOOL, H)
_function(g, "CreateRoundRectRgn", H, INT, INT, INT, INT, INT, INT)
_function(u, "SetWindowRgn", INT, H, H, w.BOOL)
_function(g, "SelectObject", H, H, H)
_function(g, "CreateDIBSection", H, H, PTR, w.UINT, P(PTR), H, w.DWORD)
_function(g, "CreateFontW", H, INT, INT, INT, INT, INT, *((w.DWORD,) * 8), w.LPCWSTR)
_function(g, "SetTextColor", w.DWORD, H, w.DWORD)
_function(g, "SetBkMode", INT, H, INT)
_function(g, "GetTextExtentPoint32W", w.BOOL, H, w.LPCWSTR, INT, P(w.SIZE))


class BlendFunction(ctypes.Structure):
    _fields_ = [(name, w.BYTE) for name in ("operation", "flags", "opacity", "alpha")]


_function(u, "UpdateLayeredWindow", w.BOOL, H, H, P(w.POINT), P(w.SIZE), H, P(w.POINT),
          w.DWORD, P(BlendFunction), w.DWORD)


def round_popup(handle, width, height, radius):
    diameter = min(width, height, 2*radius)
    if diameter <= 1:
        return
    area = g.CreateRoundRectRgn(0, 0, width+1, height+1, diameter, diameter)
    if area and not u.SetWindowRgn(handle, area, True):
        g.DeleteObject(area)


class BitmapSurface:
    def __init__(self, width, height):
        self.byte_count = width * height * 4
        self.dc = g.CreateCompatibleDC(None)
        if not self.dc:
            raise OSError("Could not create the widget surface")
        # 32-bit top-down DIB.
        info = (w.DWORD * 10)(40, width, -height, 32 << 16 | 1, 0, self.byte_count, 0, 0, 0, 0)
        self.data = PTR()
        self.bmp = g.CreateDIBSection(self.dc, info, 0, ctypes.byref(self.data), None, 0)
        if not self.bmp:
            g.DeleteDC(self.dc)
            raise OSError("Could not allocate the widget bitmap")
        self.previous = g.SelectObject(self.dc, self.bmp)

    def read_pixels(self):
        return ctypes.string_at(self.data, self.byte_count)

    def close(self):
        g.SelectObject(self.dc, self.previous)
        g.DeleteObject(self.bmp)
        g.DeleteDC(self.dc)


def _capsule(width, height, scale):
    bitmap = bytearray(width*height*4)
    r = height / 2
    for y in range(height):
        for x in range(width):
            dx = x+.5 - min(width-r, max(r, x+.5))
            depth = r-math.hypot(dx, y+.5-r)
            coverage = max(0, min(1, depth))
            edge = max(0, min(1, 1.65-depth/scale))
            shade = round((3 + (67-27*y/height)*edge)*coverage)
            i = (y*width+x)*4
            bitmap[i:i+4] = shade, shade, shade, round(255*coverage)
    return bitmap


def _paint_mask(bitmap, mask, shade):
    for i, a in mask:
        rest = 1-a
        v = round(shade*a + bitmap[i]*rest)
        bitmap[i:i+4] = v, v, v, round(255*a + bitmap[i+3]*rest)


def _line(x, y, ax, ay, bx, by):
    dx, dy = bx-ax, by-ay
    t = min(1, max(0, ((x-ax)*dx+(y-ay)*dy)/(dx*dx+dy*dy)))
    return math.hypot(x-ax-t*dx, y-ay-t*dy)


def _rounded_rect(x, y, half_width, half_height, radius):
    dx, dy = abs(x)-half_width+radius, abs(y)-half_height+radius
    return math.hypot(max(0, dx), max(0, dy)) + min(0, max(dx, dy)) - radius


def _stroke(x, y, *points):
    return min(_line(x, y, *a, *b) for a, b in zip(points, points[1:])) - .62


def _menu_shape(shape, x, y):
    if shape == "Paste":
        paper = abs(_rounded_rect(x, y-.5, 4.3, 5, 1.2))-.6
        clip = abs(_rounded_rect(x, y+4.5, 2, 1.1, .6))-.6
        return min(max(paper, min(2-abs(x), -y)), clip,
                   _line(x,y,-1.9,-.6,1.9,-.6)-.55, _line(x,y,-1.9,1.8,.7,1.8)-.55)
    if shape == "Name":
        return min(_line(x,y,-4,-4,4,-4), _line(x,y,0,-4,0,4), _line(x,y,-1.7,4,1.7,4)) - .68
    if shape == "Folder":
        return _stroke(x, y, (-5,4),(-5,-4),(-1.6,-4),(.1,-2.4),(5,-2.4),(5,4),(-5,4))
    if shape == "Corner":
        return min(_stroke(x,y,(-1,4.6),(4.6,4.6),(4.6,-1)),
                   _stroke(x,y,(-2,1.6),(1.6,1.6),(1.6,-2)), _line(x,y,-4,-4,1.6,1.6)-.62)
    if shape == "Help":
        circle = abs(math.hypot(x, y)-5.25)-.55
        hook = _stroke(x,y,(-1.5,-1.6),(-1,-2.45),(.6,-2.65),(1.5,-1.8),(1.4,-.7),(0,.3),(0,.8))
        return min(circle, hook, math.hypot(x,y-2.6)-.75)
    if shape == "Quit":
        ring = max(abs(math.hypot(x, y-.7)-4.5)-.65, min(1.95-abs(x), -y))
        return min(ring, _line(x,y,0,-5,0,.4)-.7)
    if shape == "Restart":
        arc = max(abs(math.hypot(x,y)-4.55)-.6, min(-x, -y))
        return min(arc, _stroke(x,y,(1.55,-6.2),(-.45,-4.5),(1.55,-2.7)))
    if shape == "Remove selection":
        return min(_line(x,y,-5,-3.3,5,-3.3)-.6, _line(x,y,-1.7,-5.3,1.7,-5.3)-.65,
                   _stroke(x,y,(-3.7,-3.1),(-3.1,5),(3.1,5),(3.7,-3.1)),
                   _line(abs(x),y,1.1,-.9,1,2.7)-.52)
    if shape == "pill":
        return _rounded_rect(x, y, 22, 10, 10)
    if shape in ("play", "pause"):
        symbol = _symbol("playing" if shape == "pause" else "idle", x, y)
        return max(math.hypot(x, y) - 11, -symbol)
    if shape in ("expand", "collapse"):
        return _line(abs(x), y if shape == "expand" else -y, 0, 2.1, 4.2, -2.1) - .8
    if shape == "download":
        stroke = ((0,-5,0,1.3), (-2.4,-1.2,0,1.3), (0,1.3,2.4,-1.2),
                  (-4.65,2.35,-4.65,4.55), (-4.65,4.55,4.65,4.55), (4.65,4.55,4.65,2.35))
        return min(_line(x,y,*segment) for segment in stroke)-.58
    box = _rounded_rect(x, y, 4.65, 4.65, 1.55)
    if shape == "off":
        return abs(box)-.55
    if shape == "loading":
        hands = min(_line(x,y,0,-2.6,0,0), _line(x,y,0,0,2,1.3))-.57
        return min(abs(math.hypot(x, y)-4.8)-.56, hands)
    if shape == "playable":
        return max(math.hypot(x, y)-5.35, -_symbol("idle", x*1.55, y*1.55)/1.55)
    if shape == "error":
        return max(math.hypot(x, y)-5.35, -_symbol("error", x*1.15, y*1.15)/1.15)
    checkmark = min(_line(x,y,-2.1,.1,-.55,1.65), _line(x,y,-.55,1.65,2.35,-1.8))
    return max(box, .67-checkmark)


@lru_cache(maxsize=64)
def menu_icon_data(shape, scale, color):
    """Encode a transparent PNG for Tk PhotoImage."""
    side = 24 if shape in ("play", "pause") else 14
    w, h = (44, 20) if shape == "pill" else (side, side)
    width, height = max(1, round(w*scale)), max(1, round(h*scale))
    rgb = bytes.fromhex(color.lstrip("#"))
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            distance = _menu_shape(shape, (x+.5-width/2)/scale, (y+.5-height/2)/scale)
            a = round(255*max(0, min(1, .5-distance*scale)))
            rows.extend((*rgb, a))

    def png_chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind+data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b64encode(b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header)
                     + png_chunk(b"IDAT", zlib.compress(rows)) + png_chunk(b"IEND", b""))


def _symbol(kind, x, y):
    if kind == "v":
        return min(_line(x,y,-2.3,-1,0,1.3), _line(x,y,0,1.3,2.3,-1)) - .68
    if kind == "playing":
        return max(abs(abs(x)-1.9)-.87, abs(y)-4.25)
    if kind == "stop":
        return math.hypot(max(abs(x)-2.85, 0), max(abs(y)-2.85, 0)) - .8
    if kind == "loading":
        return math.hypot(min(abs(x+3.5), abs(x), abs(x-3.5)), y) - .95
    if kind == "error":
        return min(max(abs(x)-.85, abs(y+1.5)-2.45), math.hypot(x,y-3) - .92)
    return max(-x-2.7, (x + abs(y)*1.44-4.7)/1.75)


@lru_cache(maxsize=160)
def _symbol_mask(kind, s, width, height, placement):
    cx, cy = placement*s, height/2
    mask = []
    for y in range(max(0, int(cy-6*s)), min(height, math.ceil(cy+6*s))):
        for x in range(max(0, int(cx-6*s)), min(width, math.ceil(cx+6*s))):
            distance = _symbol(kind, (x+.5-cx)/s, (y+.5-cy)/s)
            a = max(0, min(1, .5-distance*s))
            if a:
                mask.append(((y*width+x)*4, a))
    return mask


@lru_cache(maxsize=12)
def _ring_mask(width, height, scale, center):
    """Cache antialiasing and the clockwise position of each pixel from twelve o'clock."""
    mask = []
    radius = 9.3 * scale
    reach = math.ceil(radius + scale)
    for y in range(height):
        for x in range(int(center) - reach, int(center) + reach + 1):
            dx, dy = x + .5 - center, y + .5 - height / 2
            distance = abs(math.hypot(dx, dy) - radius)
            alpha = min(1, .5 + .66 * scale - distance)
            if alpha > 0:
                percent = math.atan2(dx, -dy) * 100 / math.tau % 100
                mask.append(((y * width + x) * 4, alpha, percent))
    return mask


@lru_cache(maxsize=24)
def _hover_mask(width, height, scale, left, right):
    r = min(9*scale, (right-left)/2)
    cy = height/2
    mask = []
    for y in range(max(0, int(cy-r)), min(height, math.ceil(cy+r))):
        for x in range(max(0, int(left)), min(width, math.ceil(right))):
            dx = x+.5-min(right-r, max(left+r, x+.5))
            a = max(0, min(1, r-math.hypot(dx, y+.5-cy)+.5))
            if a:
                mask.append(((y*width+x)*4, a))
    return mask


class WidgetSurface:
    def __init__(self, handle):
        self.handle = handle
        self.bitmap = self.text_surface = self.font = None
        self.blend = BlendFunction(0, 0, 255, 1)
        style = u.GetWindowLongW(handle, -20)
        u.SetWindowLongW(handle, -20, style | 0x80000)  # WS_EX_LAYERED

    def resize(self, layout, scale):
        self.close()
        self.layout, self.scale = layout, scale
        self.width, self.height = round(layout.width*scale), round(HEIGHT*scale)
        self.previous = self.text = None
        self.base = _capsule(self.width, self.height, scale)
        for y in range(round(9*scale), round(19*scale)):
            i = (y*self.width+round(layout.source_right*scale))*4
            self.base[i:i+3] = (38, 38, 38)
        try:
            self.bitmap = BitmapSurface(self.width, self.height)
            if layout == NORMAL:
                self.text_surface = BitmapSurface(self.width, self.height)
                self.font = g.CreateFontW(-round(11.5*scale), 0, 0, 0, 500, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI")
                self.previous_font = g.SelectObject(self.text_surface.dc, self.font) if self.font else None
                g.SetTextColor(self.text_surface.dc, 0xffffff)
                g.SetBkMode(self.text_surface.dc, 1)
        except Exception:
            self.close()
            raise

    def close(self):
        if self.font:
            if self.previous_font:
                g.SelectObject(self.text_surface.dc, self.previous_font)
            g.DeleteObject(self.font)
        for surface in (self.text_surface, self.bitmap):
            if surface:
                surface.close()
        self.bitmap = self.text_surface = self.font = None

    def text_width(self, text):
        size = w.SIZE()
        g.GetTextExtentPoint32W(self.text_surface.dc, text, len(text.encode("utf-16-le"))//2, ctypes.byref(size))
        return size.cx

    def _text_mask(self, name):
        if self.text is None or self.text[0] != name:
            surface = self.text_surface
            ctypes.memset(surface.data, 0, surface.byte_count)
            frame = w.RECT(round(14*self.scale), 0, round(64*self.scale), self.height)
            u.DrawTextW(surface.dc, name, -1, ctypes.byref(frame), 0x8824)
            g.GdiFlush()
            mask = [(4*i, v/255) for i, v in enumerate(surface.read_pixels()[::4]) if v]
            self.text = name, mask
        return self.text[1]

    def show(self, view):
        if view == self.previous:
            return
        bitmap = self.base.copy()
        selected_button = view.pressed or view.hover
        if selected_button == "source" or (selected_button == "play" and view.can_play) or (
                selected_button == "stop" and view.can_stop):
            center = self.layout.source_right
            third = self.layout.play_right
            left, right = {
                "source": (3, center-2),
                "play": (center+2, third-2),
                "stop": (third+2, self.layout.width-3),
            }[selected_button]
            mask = _hover_mask(self.width, self.height, self.scale, left*self.scale, right*self.scale)
            _paint_mask(bitmap, mask, 45 if view.pressed else 29)

        def shade(button, active):
            if not active:
                return 107
            if view.pressed == button:
                return 220
            return 255 if view.hover == button else 239

        if self.layout == NORMAL:
            _paint_mask(bitmap, self._text_mask(view.name), shade("source", True))
        source_center, play_center, stop_center = self.layout.centers
        if view.progress is not None:
            ring = _ring_mask(self.width, self.height, self.scale, play_center * self.scale)
            for i, alpha, position in ring:
                tone = 230 if position < view.progress else 72
                level = round(tone * alpha + bitmap[i] * (1 - alpha))
                bitmap[i:i+3] = level, level, level
        if self.layout == NORMAL:
            source_center = self.layout.source_right-6.5
        symbols = [
            ("v", source_center, shade("source", True)),
            (view.state, play_center, shade("play", view.can_play)),
            ("stop", stop_center, shade("stop", view.can_stop)),
        ]
        for kind, x, brightness in symbols:
            _paint_mask(bitmap, _symbol_mask(kind, self.scale, self.width, self.height, x), brightness)
        ctypes.memmove(self.bitmap.data, bytes(bitmap), len(bitmap))
        if not u.UpdateLayeredWindow(self.handle, None, None, ctypes.byref(w.SIZE(self.width,self.height)),
                                     self.bitmap.dc, ctypes.byref(w.POINT(0,0)), 0, ctypes.byref(self.blend), 2):
            raise OSError("Windows could not display the widget")
        self.previous = view
