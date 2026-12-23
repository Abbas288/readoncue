"""A horizontal playback speed wheel for the compact Tk player."""

import math
import time
import tkinter as tk

from widget_surface import menu_icon_data


SPEEDS = (0.75, 1.0, 1.25, 1.5, 1.75, 2.0)


class SpeedWheel(tk.Canvas):
    """Keep the current value centered and preview a drag without restarting audio."""

    def __init__(self, parent, scale, speed, command):
        bg = parent.cget("bg")
        super().__init__(parent, name="speed", width=1, height=round(20*scale), bg=bg, bd=0,
                         highlightthickness=1, highlightbackground=bg, highlightcolor="#acacac",
                         cursor="hand2", takefocus=True)
        self._scale = scale
        self._command = command
        self._applied = speed
        self._index = self._position = SPEEDS.index(speed)
        self._frame = self._pending = self._press = self._hover = None
        self._delta = 0
        self._dragged = False

        rail = "#202020"
        def pill(color):
            return tk.PhotoImage(master=self, data=menu_icon_data("pill", scale, color), format="png")
        self._cap, self._well = pill(rail), pill("#414141")
        self._ends = [self.create_image(0, 0, image=self._cap, anchor="nw") for _ in range(2)]
        self._rail = self.create_rectangle(0, 0, 0, 0, fill=rail, outline="")
        self._center = self.create_image(0, 0, image=self._well, anchor="n")
        self._cues = [self.create_line(0, 0, 0, 0, fill="#c2c2c2", width=scale,
                                       tags="scroll-cue") for _ in range(2)]
        self._labels = [self.create_text(0, 0, text=f"{speed:g}×") for speed in SPEEDS]
        self.bind("<Configure>", self._layout)
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", self._leave)
        self.bind("<ButtonPress-1>", self._begin)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<MouseWheel>", self.scroll)
        self.bind("<Left>", lambda e: self.step(-1))
        self.bind("<Right>", lambda e: self.step(1))
        self.bind("<Return>", lambda e: self.reset())
        self.bind("<space>", lambda e: self.reset())
        self.bind("<Destroy>", self._destroy)

    @property
    def value(self):
        return SPEEDS[self._index]

    def _layout(self, event):
        end = 1 + self._cap.width()//2
        self.coords(self._ends[0], 1, 1)
        self.coords(self._ends[1], event.width-self._cap.width()-1, 1)
        self.coords(self._rail, end, 1, event.width-end, self._cap.height()+1)
        self.coords(self._center, event.width/2, 1)
        x, s = event.width/2, self._scale
        for cue, direction in zip(self._cues, (1, -1)):
            y = event.height/2 - direction*9*s
            self.coords(cue, x-2.5*s, y+direction*2*s, x, y, x+2.5*s, y+direction*2*s)
        self._draw()

    def _draw(self):
        width, y = self.winfo_width(), self.winfo_height()/2
        for i, label in enumerate(self._labels):
            offset = i-self._position
            distance = abs(offset)
            if distance >= 1.5:
                self.itemconfigure(label, state="hidden")
                continue
            # Shrink and fade the markings as they roll off either edge.
            weight = max(0, 1-distance)
            shade = 255 if i-self._index == self._hover else round(170 + 85*weight)
            shade = round(32 + (shade-32)*min(1, (1.5-distance)*2))
            size = round((10.5 + 2*weight)*self._scale)
            self.coords(label, width*(.5+offset/3), y)
            self.itemconfigure(label, state="normal", fill="#" + f"{shade:02x}"*3,
                               font=("Segoe UI Semibold", -size))

    def _cancel_frame(self):
        if self._frame is not None:
            self.after_cancel(self._frame)
            self._frame = None

    def _snap(self):
        self._cancel_frame()
        start, target = self._position, self._index
        if start == target:
            self._draw()
            return
        began = time.monotonic()
        def animate():
            t = min(1, (time.monotonic()-began)/.13)
            self._position = target + (start-target)*(1-t)**3
            self._draw()
            self._frame = self.after(15, animate) if t < 1 else None
        animate()

    def _hit(self, x):
        return self._index + min(2, max(0, int(x*3/self.winfo_width()))) - 1

    def _motion(self, event):
        zone = self._hit(event.x)-self._index
        if zone != self._hover:
            self._hover = zone
            self._draw()

    def _leave(self, event):
        self._hover = None
        self._delta = 0
        self._draw()

    def _begin(self, event):
        self.finish()
        self._press = event.x, self._index
        self._hover = None

    def _drag(self, event):
        if self._press is None:
            return
        start, index = self._press
        delta = start-event.x
        if not self._dragged and abs(delta) < 4*self._scale:
            return
        self._cancel_frame()
        self._dragged = True
        self.configure(cursor="sb_h_double_arrow")
        self._position = min(len(SPEEDS)-1, max(0, index+3*delta/self.winfo_width()))
        self._index = math.floor(self._position+.5)
        self._draw()

    def _release(self, event):
        if self._press is None:
            return
        self._drag(event)
        self._press = None
        if self._dragged:
            self._dragged = False
            self._select(self._index)
        elif 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            target = self._hit(event.x)
            if target == self._index:
                self.reset()
            else:
                self._select(target)
        self.configure(cursor="hand2")
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._motion(event)

    def scroll(self, event):
        if event.widget is not self:
            # Windows may route the wheel to the keyboard focus instead of the pointer.
            if not (0 <= event.x_root-self.winfo_rootx() < self.winfo_width()
                    and 0 <= event.y_root-self.winfo_rooty() < self.winfo_height()):
                return
        if self._press is None:
            if self._delta * event.delta < 0:
                self._delta = 0
            self._delta += event.delta
            steps = math.trunc(self._delta/120)
            self._delta -= steps*120
            self._select(self._index+steps, defer=True)
        return "break"

    def step(self, steps):
        self._select(self._index+steps)
        return "break"

    def reset(self):
        self._select(SPEEDS.index(1.0))
        return "break"

    def _select(self, index, defer=False):
        self.event_generate("<<SpeedAdjust>>")
        self._cancel_drag()
        target = max(0, min(len(SPEEDS)-1, index))
        if target != self._index or not defer:
            self._index = target
            self._snap()
        self._cancel_pending()
        if defer:
            self._pending = self.after(120, self._commit)
        else:
            self._commit()

    def _commit(self):
        self._pending = None
        self._delta = 0
        if self.value != self._applied:
            self._applied = self.value
            self._command(self.value)

    def _cancel_pending(self):
        if self._pending is not None:
            self.after_cancel(self._pending)
            self._pending = None

    def _cancel_drag(self):
        if self._press is not None:
            self._press = None
            self._dragged = False
            self.configure(cursor="hand2")

    def finish(self):
        """Apply completed wheel steps and abandon any unfinished drag."""
        self._delta = 0
        if self._pending is not None:
            self._cancel_pending()
            self._commit()
        if self._press is not None:
            self._cancel_drag()
            self._index = SPEEDS.index(self._applied)
            self._snap()

    def sync(self, speed):
        if speed != self._applied:
            self._cancel_pending()
            self._cancel_drag()
            self._delta = 0
            self._applied = speed
            self._index = SPEEDS.index(speed)
            self._snap()

    def _destroy(self, event):
        self._cancel_frame()
        self._cancel_pending()
