#!/usr/bin/python
import json
import math
import os
import sys
import threading
import time
from ctypes import CDLL

# Must load gtk4-layer-shell before GTK initializes Wayland
CDLL("libgtk4-layer-shell.so")

import cairo
import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import (
    Gdk,
    Gio,
    GLib,
    Gtk,
    Gtk4LayerShell as LayerShell,
    Pango,
    PangoCairo,
)


def hex_to_rgb(value, fallback):
    if not isinstance(value, str):
        return fallback
    clean = value.strip().lstrip("#")
    if len(clean) != 6:
        return fallback
    try:
        return (
            int(clean[0:2], 16) / 255.0,
            int(clean[2:4], 16) / 255.0,
            int(clean[4:6], 16) / 255.0,
        )
    except ValueError:
        return fallback


def load_caelestia_palette():
    defaults = {
        "card": (0.08, 0.08, 0.11),
        "pill": (0.14, 0.14, 0.18),
        "primary": (0.54, 0.71, 0.98),
        "secondary": (0.80, 0.65, 0.97),
        "tertiary": (0.96, 0.76, 0.91),
        "text": (0.92, 0.90, 0.95),
        "subtext": (0.78, 0.76, 0.84),
        "outline": (0.30, 0.29, 0.35),
    }
    path = os.path.expanduser("~/.local/state/caelestia/scheme.json")
    if not os.path.isfile(path):
        return defaults
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        colors = raw.get("colours") or raw.get("colors") or raw
        return {
            "card": hex_to_rgb(
                colors.get("surfaceContainerLow") or colors.get("surface"),
                defaults["card"],
            ),
            "pill": hex_to_rgb(
                colors.get("surfaceContainerHigh")
                or colors.get("surfaceContainer")
                or colors.get("surface"),
                defaults["pill"],
            ),
            "primary": hex_to_rgb(colors.get("primary"), defaults["primary"]),
            "secondary": hex_to_rgb(colors.get("secondary"), defaults["secondary"]),
            "tertiary": hex_to_rgb(colors.get("tertiary"), defaults["tertiary"]),
            "text": hex_to_rgb(
                colors.get("onSurface") or colors.get("text"), defaults["text"]
            ),
            "subtext": hex_to_rgb(
                colors.get("onSurfaceVariant") or colors.get("onSurface"),
                defaults["subtext"],
            ),
            "outline": hex_to_rgb(
                colors.get("outlineVariant") or colors.get("outline"),
                defaults["outline"],
            ),
        }
    except Exception:
        return defaults


def draw_rounded_rect(cr, x, y, w, h, r):
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


STATE_CONFIG = {
    "booting": {"width": 200.0, "label": "Chitti 2.0", "accent": "primary"},
    "listening": {"width": 420.0, "label": "Listening...", "accent": "primary"},
    "thinking": {"width": 320.0, "label": "Thinking...", "accent": "secondary"},
    "speaking": {"width": 420.0, "label": "Chitti 2.0", "accent": "tertiary"},
    "auth": {"width": 350.0, "label": "Admin Auth...", "accent": "secondary"},
    "acting": {"width": 440.0, "label": "Acting...", "accent": "tertiary"},
    "closing": {"width": 140.0, "label": "", "accent": "primary"},
}


class ChittiHUD(Gtk.Application):
    CANVAS_W = 500
    CANVAS_H = 220

    def __init__(self, demo=False):
        super().__init__(
            application_id="org.chitti.hud",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        self.demo = demo
        self.palette = load_caelestia_palette()
        self.state = "booting"
        self.label = "Chitti 2.0"
        self.caption = ""
        self.last_caption = ""
        self.current_w = 140.0
        self.alpha = 0.0
        self.card_progress = 0.0
        self.current_card_h = 70.0
        self.target_card_h = 70.0
        self.num_bars = 16
        self.bars = [0.05] * self.num_bars
        self.target_bars = [0.05] * self.num_bars
        self.start_time = time.monotonic()
        self.area = None

    def set_state(self, state, label=None, bars=None, caption=None):
        if state in STATE_CONFIG:
            self.state = state
            self.label = label if label is not None else STATE_CONFIG[state]["label"]
        if bars is not None:
            padded = list(bars[: self.num_bars])
            while len(padded) < self.num_bars:
                padded.append(0.05)
            self.target_bars = [max(0.05, min(1.0, float(v))) for v in padded]
        if caption is not None:
            self.caption = str(caption).strip()
            if self.caption:
                self.last_caption = self.caption
        elif state in ("booting", "listening", "thinking", "closing"):
            self.caption = ""
        return False

    def make_click_through(self, win):
        try:
            surface = win.get_surface()
            if surface is not None:
                surface.set_input_region(cairo.Region())
        except Exception:
            pass

    def do_activate(self):
        css = Gtk.CssProvider()
        css.load_from_string(
            "window, window.background { background: transparent; box-shadow: none; }"
        )
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        win = Gtk.ApplicationWindow(application=self)
        win.set_default_size(self.CANVAS_W, self.CANVAS_H)
        win.set_decorated(False)
        win.connect("map", self.make_click_through)

        LayerShell.init_for_window(win)
        LayerShell.set_namespace(win, "chitti-hud")
        LayerShell.set_layer(win, LayerShell.Layer.OVERLAY)
        LayerShell.set_anchor(win, LayerShell.Edge.TOP, True)
        LayerShell.set_margin(win, LayerShell.Edge.TOP, 8)
        LayerShell.set_exclusive_zone(win, 0)
        LayerShell.set_keyboard_mode(win, LayerShell.KeyboardMode.NONE)

        self.area = Gtk.DrawingArea()
        self.area.set_content_width(self.CANVAS_W)
        self.area.set_content_height(self.CANVAS_H)
        self.area.set_draw_func(self.on_draw)
        win.set_child(self.area)
        win.present()

        GLib.timeout_add(16, self.on_tick)

        if self.demo:
            threading.Thread(target=self.run_demo, daemon=True).start()
        else:
            threading.Thread(target=self.read_stdin, daemon=True).start()

    def read_stdin(self):
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                if msg.get("cmd") == "quit":
                    GLib.idle_add(self.set_state, "closing", "", None, "")
                    return
                GLib.idle_add(
                    self.set_state,
                    msg.get("state", self.state),
                    msg.get("label"),
                    msg.get("bars"),
                    msg.get("caption"),
                )
            except json.JSONDecodeError:
                continue
        GLib.idle_add(self.set_state, "closing", "", None, "")

    def run_demo(self):
        time.sleep(1.5)
        GLib.idle_add(self.set_state, "listening", "Listening for Admin", None, "")
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.8:
            t = time.monotonic()
            bars = [
                0.2
                + 0.75
                * abs(math.sin(t * 7.0 + i * 0.45))
                * abs(math.cos(t * 2.3 + i * 0.2))
                for i in range(self.num_bars)
            ]
            GLib.idle_add(self.set_state, "listening", "Listening for Admin", bars, "")
            time.sleep(0.04)

        GLib.idle_add(self.set_state, "thinking", "Thinking...", None, "")
        time.sleep(1.5)

        words = (
            "Hello Admin. All systems on CachyOS are online. "
            "Your RTX 3050 is cool and ready for your next command."
        ).split()
        shown = []
        for word in words:
            shown.append(word)
            text = " ".join(shown)
            for _ in range(4):
                t = time.monotonic()
                bars = [
                    0.18 + 0.78 * abs(math.sin(t * 9.5 + i * 0.55))
                    for i in range(self.num_bars)
                ]
                GLib.idle_add(self.set_state, "speaking", "Chitti 2.0", bars, text)
                time.sleep(0.045)

        time.sleep(1.0)
        GLib.idle_add(self.set_state, "listening", "Listening for Admin", [0.06] * self.num_bars, "")
        time.sleep(1.5)
        GLib.idle_add(self.set_state, "closing", "", None, "")

    def on_tick(self):
        cfg = STATE_CONFIG[self.state]
        self.current_w += (cfg["width"] - self.current_w) * 0.16

        target_alpha = 0.0 if self.state == "closing" else 1.0
        self.alpha += (target_alpha - self.alpha) * 0.18

        want_card = 1.0 if (bool(self.caption) and self.state != "closing") else 0.0
        self.card_progress += (want_card - self.card_progress) * 0.16
        self.current_card_h += (self.target_card_h - self.current_card_h) * 0.18

        t = time.monotonic() - self.start_time
        if self.state in ("thinking", "auth"):
            for i in range(self.num_bars):
                wave = 0.18 + 0.32 * (0.5 + 0.5 * math.sin(t * 5.0 - i * 0.4))
                self.bars[i] += (wave - self.bars[i]) * 0.22
        elif self.state in ("listening", "speaking"):
            for i in range(self.num_bars):
                self.bars[i] += (self.target_bars[i] - self.bars[i]) * 0.35
        else:
            for i in range(self.num_bars):
                self.bars[i] += (0.06 - self.bars[i]) * 0.25

        if self.area is not None:
            self.area.queue_draw()

        if self.state == "closing" and self.alpha < 0.03:
            self.quit()
            return False
        return True

    def on_draw(self, area, cr, width, height):
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        pill_w = self.current_w
        pill_h = 46.0
        pill_x = (width - pill_w) / 2.0
        pill_y = 22.0
        pill_r = pill_h / 2.0
        a = self.alpha

        card_col = self.palette["card"]
        pill_col = self.palette["pill"]
        accent = self.palette[STATE_CONFIG[self.state]["accent"]]
        text_col = self.palette["text"]
        subtext_col = self.palette["subtext"]
        outline = self.palette["outline"]

        # 1. Outer rounded caption card BEHIND the pill
        pad_x = 16.0
        pad_top = 12.0
        pad_bottom = 16.0
        caption_gap = 12.0
        card_w = pill_w + pad_x * 2.0
        card_x = (width - card_w) / 2.0
        card_y = pill_y - pad_top
        collapsed_h = pill_h + pad_top * 2.0
        max_card_h = height - card_y - 10.0

        caption_to_draw = self.caption if self.caption else self.last_caption
        layout = None
        if caption_to_draw and self.card_progress > 0.01:
            layout = PangoCairo.create_layout(cr)
            layout.set_font_description(Pango.FontDescription.from_string("Sans 10.5"))
            layout.set_width(int((card_w - 40.0) * Pango.SCALE))
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            layout.set_ellipsize(Pango.EllipsizeMode.END)
            layout.set_height(int(96 * Pango.SCALE))
            layout.set_alignment(Pango.Alignment.LEFT)
            layout.set_text(caption_to_draw, -1)
            _, logical = layout.get_pixel_extents()
            needed_h = pad_top + pill_h + caption_gap + max(24.0, float(logical.height)) + pad_bottom
            self.target_card_h = max(collapsed_h + 36.0, min(max_card_h, needed_h))
        else:
            self.target_card_h = collapsed_h

        if self.card_progress > 0.01:
            draw_h = collapsed_h + (self.current_card_h - collapsed_h) * self.card_progress
            card_alpha = self.card_progress * a

            draw_rounded_rect(cr, card_x, card_y, card_w, draw_h, 24.0)
            cr.set_source_rgba(card_col[0], card_col[1], card_col[2], 0.90 * card_alpha)
            cr.fill_preserve()

            cr.set_line_width(1.3)
            cr.set_source_rgba(outline[0], outline[1], outline[2], 0.65 * card_alpha)
            cr.stroke()

            if layout is not None:
                text_alpha = max(0.0, min(1.0, (self.card_progress - 0.2) / 0.8)) * a
                if text_alpha > 0.02:
                    cr.save()
                    draw_rounded_rect(cr, card_x, card_y, card_w, draw_h, 24.0)
                    cr.clip()
                    cr.move_to(card_x + 20.0, pill_y + pill_h + caption_gap)
                    cr.set_source_rgba(
                        subtext_col[0], subtext_col[1], subtext_col[2], 0.95 * text_alpha
                    )
                    PangoCairo.show_layout(cr, layout)
                    cr.restore()

        # 2. Inner stadium pill IN FRONT of the card
        cr.new_sub_path()
        cr.arc(pill_x + pill_w - pill_r, pill_y + pill_r, pill_r, -math.pi / 2.0, math.pi / 2.0)
        cr.arc(pill_x + pill_r, pill_y + pill_r, pill_r, math.pi / 2.0, 3.0 * math.pi / 2.0)
        cr.close_path()
        cr.set_source_rgba(pill_col[0], pill_col[1], pill_col[2], 0.96 * a)
        cr.fill_preserve()

        cr.set_line_width(1.5)
        cr.set_source_rgba(
            (outline[0] + accent[0]) * 0.5,
            (outline[1] + accent[1]) * 0.5,
            (outline[2] + accent[2]) * 0.5,
            0.80 * a,
        )
        cr.stroke()

        # Pulsing status orb on left
        t = time.monotonic() - self.start_time
        pulse = 0.75 + 0.25 * math.sin(t * 5.0)
        orb_x = pill_x + 24.0
        orb_y = pill_y + pill_r
        cr.arc(orb_x, orb_y, 7.5, 0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.25 * pulse * a)
        cr.fill()
        cr.arc(orb_x, orb_y, 4.5, 0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.95 * a)
        cr.fill()

        # Status label inside pill
        if self.label:
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(13.5)
            ext = cr.text_extents(self.label)
            cr.move_to(orb_x + 16.0, orb_y - (ext.height / 2.0 + ext.y_bearing))
            cr.set_source_rgba(text_col[0], text_col[1], text_col[2], 0.95 * a)
            cr.show_text(self.label)

        # Animated equalizer bars inside pill
        vis_alpha = max(0.0, min(1.0, (pill_w - 230.0) / 80.0)) * a
        if vis_alpha > 0.02:
            bar_spacing = 8.0
            total_bar_w = (self.num_bars - 1) * bar_spacing
            start_x = pill_x + pill_w - 26.0 - total_bar_w
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_width(3.8)
            cr.set_source_rgba(accent[0], accent[1], accent[2], 0.92 * vis_alpha)
            for i, level in enumerate(self.bars):
                bx = start_x + i * bar_spacing
                half_h = max(2.0, level * 13.0)
                cr.move_to(bx, orb_y - half_h)
                cr.line_to(bx, orb_y + half_h)
                cr.stroke()


if __name__ == "__main__":
    app = ChittiHUD(demo="--demo" in sys.argv)
    app.run(None)
