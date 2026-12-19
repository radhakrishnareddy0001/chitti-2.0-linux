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

# === Visual and Physics Config (edit freely) ===
ORIGIN_EDGE = os.environ.get("CHITTI_HUD_EDGE", "top").strip().lower()
GLOW_PALETTE_DEFAULT = os.environ.get("CHITTI_GLOW_PALETTE", "neon").strip().lower()

# Drop & spring physics
PINCH_TIME = 0.15          # Seconds attached to bezel before droplet breaks free
DROP_START_Y = 20.0        # Distance from edge at pinch-off (px)
DROP_INIT_VY = 120.0       # Initial downward speed at pinch-off (px/s)
GRAVITY = 1900.0           # Downward acceleration (px/s^2)
PILL_REST_Y = 42.0         # Resting top gap from physical edge (px)

SPRING_Y_K = 360.0         # Vertical cushion spring stiffness
SPRING_Y_ZETA = 0.28       # Vertical rebound damping (lower = bouncier)
SPRING_W_K = 220.0         # Morph expansion stiffness (bead -> pill)
SPRING_W_ZETA = 0.34       # Morph bounce damping (lower = more overshoot)
SPRING_W_IMPULSE = 4.6     # Outward horizontal splat kick on landing
STATE_W_K = 230.0          # Bounce stiffness when switching states (200 -> 420 etc.)
STATE_W_ZETA = 0.42        # Bounce damping when switching states
JELLY_K = 420.0            # Surface-tension curvature wobble stiffness
JELLY_ZETA = 0.26          # Surface-tension curvature wobble damping

# Screen-edge glow spread & flowing light
GLOW_DEPTH_BASE = 56.0     # Base inward spread from screen edge (px)
GLOW_DEPTH_MAX = 104.0     # Peak spread when audio energy spikes (px)
GLOW_SWEEP_TIME = 1.05     # Seconds to travel from pill origin to opposite center
GLOW_FEATHER = 260.0       # Soft leading-edge fade length (px)
GLOW_CYCLE_SPAN = 1.0      # Exactly one seamless wrap around the perimeter

NEON_STOPS = [
    (0.06, 0.86, 0.90),  # electric cyan
    (0.18, 0.56, 1.00),  # bright sky blue
    (0.49, 0.34, 0.98),  # deep indigo-violet
    (0.90, 0.26, 0.64),  # plasma magenta
    (1.00, 0.54, 0.32),  # warm coral-amber
]

AUTH_TINT = (0.98, 0.65, 0.22)


def clamp(v, lo=0.0, hi=1.0):
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def lerp(a, b, t):
    return a + (b - a) * t


def smoothstep(t):
    t = clamp(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def lerp_rgb(c1, c2, t):
    return (
        lerp(c1[0], c2[0], t),
        lerp(c1[1], c2[1], t),
        lerp(c1[2], c2[2], t),
    )


def sample_cycle(stops, u):
    n = len(stops)
    pos = (u % 1.0) * n
    i0 = int(pos) % n
    i1 = (i0 + 1) % n
    frac = smoothstep(pos - int(pos))
    return lerp_rgb(stops[i0], stops[1 if False else i1], frac)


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
    cr.new_path()
    if w <= 0.0 or h <= 0.0:
        return
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def draw_jelly_pill(cr, cx, cy, w, h, bend):
    if abs(bend) < 0.35 or w < h * 1.4:
        draw_rounded_rect(cr, cx - w / 2.0, cy - h / 2.0, w, h, min(w, h) / 2.0)
        return
    cr.new_path()
    r = min(w, h) / 2.0
    hw = w / 2.0
    hh = h / 2.0
    top_y = cy - hh
    bot_y = cy + hh
    b = max(-7.5, min(7.5, bend))
    flat_half = max(1.0, hw - r)
    cr.move_to(cx - flat_half, top_y)
    cr.curve_to(
        cx - flat_half * 0.45,
        top_y + b,
        cx + flat_half * 0.45,
        top_y + b,
        cx + flat_half,
        top_y,
    )
    cr.arc(cx + flat_half, cy, r, -math.pi / 2.0, math.pi / 2.0)
    cr.curve_to(
        cx + flat_half * 0.45,
        bot_y + b * 0.82,
        cx - flat_half * 0.45,
        bot_y + b * 0.82,
        cx - flat_half,
        bot_y,
    )
    cr.arc(cx - flat_half, cy, r, math.pi / 2.0, 3.0 * math.pi / 2.0)
    cr.close_path()


def build_liquid_shape(cr, cx, cy, pill_w, pill_h, neck_s, teardrop, bend, canvas_h, from_top):
    cr.new_path()
    if neck_s <= 0.005 and teardrop <= 0.005:
        draw_jelly_pill(cr, cx, cy, pill_w, pill_h, bend)
        return

    cr.save()
    if not from_top:
        cr.translate(0.0, canvas_h)
        cr.scale(1.0, -1.0)
        local_cy = canvas_h - cy
        local_bend = -bend
    else:
        local_cy = cy
        local_bend = bend

    rx = max(4.0, pill_w / 2.0)
    ry = max(4.0, pill_h / 2.0)
    ang = 0.35
    sin_a = math.sin(ang)
    cos_a = math.cos(ang)
    sh_x = rx * cos_a
    sh_y = local_cy - ry * sin_a

    # Detached falling teardrop with pointed tail pointing back toward edge
    if neck_s <= 0.005 and teardrop > 0.005:
        tip_y = local_cy - ry * (1.0 + 0.62 * teardrop)
        ctrl_y = local_cy - ry * (0.98 + 0.25 * teardrop)
        cr.move_to(cx, tip_y)
        cr.curve_to(cx + rx * 0.14, ctrl_y, cx + rx * 0.88, sh_y - ry * 0.28, cx + sh_x, sh_y)
        cr.save()
        cr.translate(cx, local_cy)
        cr.scale(rx / ry, 1.0)
        cr.arc(0.0, 0.0, ry, -ang, math.pi + ang)
        cr.restore()
        cr.curve_to(cx - rx * 0.88, sh_y - ry * 0.28, cx - rx * 0.14, ctrl_y, cx, tip_y)
        cr.close_path()
        cr.restore()
        return

    # Still fused to screen edge via concave liquid meniscus neck
    if sh_y <= 2.5:
        root_hw = rx * (1.0 + 0.65 * neck_s)
        dome_h = max(3.0, local_cy + ry)
        cr.move_to(cx - root_hw, 0.0)
        cr.curve_to(cx - root_hw, dome_h * 0.52, cx - rx * 0.55, dome_h, cx, dome_h)
        cr.curve_to(cx + rx * 0.55, dome_h, cx + root_hw, dome_h * 0.52, cx + root_hw, 0.0)
        cr.close_path()
        cr.restore()
        return

    root_hw = rx * (0.28 + 1.55 * neck_s)
    neck_waist = rx * (0.08 + 0.56 * neck_s)
    cp1_x = root_hw * (0.36 + 0.12 * neck_s)
    cp2_y = max(1.0, min(sh_y - 2.0, local_cy - ry * (0.82 + 0.30 * neck_s)))

    cr.move_to(cx - root_hw, 0.0)
    cr.line_to(cx + root_hw, 0.0)
    cr.curve_to(cx + cp1_x, 0.0, cx + neck_waist, cp2_y, cx + sh_x, sh_y)
    cr.save()
    cr.translate(cx, local_cy)
    cr.scale(rx / ry, 1.0)
    cr.arc(0.0, 0.0, ry, -ang, math.pi + ang)
    cr.restore()
    cr.curve_to(cx - neck_waist, cp2_y, cx - cp1_x, 0.0, cx - root_hw, 0.0)
    cr.close_path()
    cr.restore()
    _ = local_bend


def draw_edge_ripple(cr, cx, rip_w, rip_h, canvas_h, from_top, base_col, accent, alpha):
    if abs(rip_h) < 0.6 or alpha <= 0.01:
        return
    cr.save()
    if not from_top:
        cr.translate(0.0, canvas_h)
        cr.scale(1.0, -1.0)
    h = max(0.0, rip_h)
    if h < 0.5:
        cr.restore()
        return
    hw = rip_w / 2.0
    cr.new_path()
    cr.move_to(cx - hw, 0.0)
    cr.curve_to(cx - hw * 0.45, 0.0, cx - hw * 0.30, h, cx, h)
    cr.curve_to(cx + hw * 0.30, h, cx + hw * 0.45, 0.0, cx + hw, 0.0)
    cr.close_path()
    col = lerp_rgb(base_col, accent, 0.55)
    cr.set_source_rgba(col[0], col[1], col[2], 0.78 * alpha)
    cr.fill_preserve()
    cr.set_line_width(1.15)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.46 * alpha)
    cr.stroke()
    cr.restore()


def render_liquid_glass(
    cr, build_path_fn, bbox_x, bbox_y, bbox_w, bbox_h, base_col, accent, alpha, t, sheen_phase=0.0
):
    if alpha <= 0.01 or bbox_w <= 1.0 or bbox_h <= 1.0:
        return

    # Subtle outer shadow kept under Hyprland ignore_alpha=0.2 so blur ignores it
    cr.save()
    cr.translate(0.0, 3.5)
    build_path_fn()
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.13 * alpha)
    cr.fill()
    cr.restore()

    # Translucent tinted glass body (alpha stays comfortably above ignore_alpha)
    build_path_fn()
    top_tint = lerp_rgb(base_col, (1.0, 1.0, 1.0), 0.16)
    top_tint = lerp_rgb(top_tint, accent, 0.12)
    bot_tint = lerp_rgb(base_col, (0.02, 0.02, 0.05), 0.18)
    body = cairo.LinearGradient(bbox_x, bbox_y, bbox_x, bbox_y + bbox_h)
    body.add_color_stop_rgba(0.0, top_tint[0], top_tint[1], top_tint[2], 0.78 * alpha)
    body.add_color_stop_rgba(0.55, base_col[0], base_col[1], base_col[2], 0.67 * alpha)
    body.add_color_stop_rgba(1.0, bot_tint[0], bot_tint[1], bot_tint[2], 0.75 * alpha)
    cr.set_source(body)
    cr.fill()

    # Internal caustics, travelling glint, chromatic dispersion, Fresnel highlights
    cr.save()
    build_path_fn()
    cr.clip()

    # Drifting internal caustic glow
    caustic_x = bbox_x + bbox_w * (0.5 + 0.36 * math.sin(t * 1.25 + sheen_phase))
    caustic_y = bbox_y + bbox_h * 0.30
    caustic_r = max(bbox_w * 0.44, bbox_h * 1.15)
    caustic = cairo.RadialGradient(caustic_x, caustic_y, 2.0, caustic_x, caustic_y, caustic_r)
    caustic.add_color_stop_rgba(0.0, accent[0], accent[1], accent[2], 0.28 * alpha)
    caustic.add_color_stop_rgba(1.0, accent[0], accent[1], accent[2], 0.0)
    cr.set_source(caustic)
    cr.paint()

    # Chromatic refraction fringes along inner rim
    cr.save()
    cr.translate(-1.8, -0.7)
    build_path_fn()
    cr.set_line_width(2.6)
    cr.set_source_rgba(0.12, 0.90, 1.0, 0.20 * alpha)
    cr.stroke()
    cr.restore()

    cr.save()
    cr.translate(1.8, 0.9)
    build_path_fn()
    cr.set_line_width(2.6)
    cr.set_source_rgba(1.0, 0.38, 0.72, 0.18 * alpha)
    cr.stroke()
    cr.restore()

    # Top specular Fresnel sheen
    spec_h = max(10.0, bbox_h * 0.46)
    spec = cairo.LinearGradient(bbox_x, bbox_y, bbox_x, bbox_y + spec_h)
    spec.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, 0.45 * alpha)
    spec.add_color_stop_rgba(0.45, 1.0, 1.0, 1.0, 0.11 * alpha)
    spec.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0)
    cr.set_source(spec)
    cr.rectangle(bbox_x, bbox_y, bbox_w, spec_h)
    cr.fill()

    # Bottom internal light bounce
    bounce = cairo.LinearGradient(bbox_x, bbox_y + bbox_h - 15.0, bbox_x, bbox_y + bbox_h)
    bounce.add_color_stop_rgba(0.0, accent[0], accent[1], accent[2], 0.0)
    bounce.add_color_stop_rgba(1.0, accent[0], accent[1], accent[2], 0.28 * alpha)
    cr.set_source(bounce)
    cr.rectangle(bbox_x, bbox_y + bbox_h - 15.0, bbox_w, 15.0)
    cr.fill()

    cr.restore()

    # Travelling outer Fresnel glass rim stroke
    build_path_fn()
    shift = 0.5 + 0.5 * math.sin(t * 1.6 + sheen_phase)
    rim = cairo.LinearGradient(
        bbox_x, bbox_y, bbox_x + bbox_w, bbox_y + bbox_h
    )
    rim.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, lerp(0.55, 0.80, shift) * alpha)
    rim.add_color_stop_rgba(0.32, accent[0], accent[1], accent[2], 0.62 * alpha)
    rim.add_color_stop_rgba(0.68, 1.0, 1.0, 1.0, lerp(0.24, 0.58, 1.0 - shift) * alpha)
    rim.add_color_stop_rgba(1.0, accent[0], accent[1], accent[2], 0.68 * alpha)
    cr.set_line_width(1.5)
    cr.set_source(rim)
    cr.stroke()


def make_arc_gradient(x0, y0, x1, y1, stops, phase, u0, u1, steps=12):
    grad = cairo.LinearGradient(x0, y0, x1, y1)
    for i in range(steps + 1):
        off = i / float(steps)
        u = lerp(u0, u1, off) * GLOW_CYCLE_SPAN + phase
        col = sample_cycle(stops, u)
        grad.add_color_stop_rgba(off, col[0], col[1], col[2], 1.0)
    return grad


def make_depth_mask(x0, y0, x1, y1, peak_a):
    mask = cairo.LinearGradient(x0, y0, x1, y1)
    mask.add_color_stop_rgba(0.0, 1.0, 1.0, 1.0, peak_a)
    mask.add_color_stop_rgba(0.11, 1.0, 1.0, 1.0, peak_a * 0.90)
    mask.add_color_stop_rgba(0.30, 1.0, 1.0, 1.0, peak_a * 0.56)
    mask.add_color_stop_rgba(0.56, 1.0, 1.0, 1.0, peak_a * 0.24)
    mask.add_color_stop_rgba(0.80, 1.0, 1.0, 1.0, peak_a * 0.07)
    mask.add_color_stop_rgba(1.0, 1.0, 1.0, 1.0, 0.0)
    return mask


def paint_feathered_segment(cr, trap_pts, col_grad, make_mask_fn, rect_fn, s0, s1, sweep_dist, feather, peak_a):
    if sweep_dist <= s0 or peak_a <= 0.005:
        return
    cr.save()
    cr.new_path()
    cr.move_to(trap_pts[0][0], trap_pts[0][1])
    for px, py in trap_pts[1:]:
        cr.line_to(px, py)
    cr.close_path()
    cr.clip()

    cr.set_antialias(cairo.ANTIALIAS_NONE)

    # Full-intensity body trailing behind the feather front
    full_end = min(s1, sweep_dist - feather)
    if full_end > s0:
        rx, ry, rw, rh = rect_fn(s0, full_end)
        if rw > 0.2 and rh > 0.2:
            cr.save()
            cr.rectangle(rx, ry, rw, rh)
            cr.clip()
            cr.set_source(col_grad)
            cr.mask(make_mask_fn(peak_a))
            cr.restore()

    # Smooth non-overlapping feathered tip racing outward
    tip_start = max(s0, sweep_dist - feather)
    tip_end = min(s1, sweep_dist)
    if tip_end > tip_start:
        slices = 16
        span = tip_end - tip_start
        step = span / float(slices)
        for i in range(slices):
            a_s = tip_start + i * step
            b_s = a_s + step
            mid_s = (a_s + b_s) * 0.5
            frac = smoothstep((sweep_dist - mid_s) / feather)
            seg_a = peak_a * frac
            if seg_a <= 0.005:
                continue
            rx, ry, rw, rh = rect_fn(a_s, b_s)
            if rw <= 0.2 or rh <= 0.2:
                continue
            cr.save()
            cr.rectangle(rx, ry, rw, rh)
            cr.clip()
            cr.set_source(col_grad)
            cr.mask(make_mask_fn(seg_a))
            cr.restore()

    cr.set_antialias(cairo.ANTIALIAS_DEFAULT)
    cr.restore()


STATE_CONFIG = {
    "booting": {"width": 200.0, "label": "Chitti 2.0", "accent": "primary"},
    "listening": {"width": 420.0, "label": "Listening...", "accent": "primary"},
    "thinking": {"width": 320.0, "label": "Thinking...", "accent": "secondary"},
    "speaking": {"width": 420.0, "label": "Chitti 2.0", "accent": "tertiary"},
    "auth": {"width": 350.0, "label": "Admin Auth...", "accent": "secondary"},
    "acting": {"width": 440.0, "label": "Acting...", "accent": "tertiary"},
    "closing": {"width": 46.0, "label": "", "accent": "primary"},
}


class ChittiHUD(Gtk.Application):
    CANVAS_W = 680
    CANVAS_H = 300

    def __init__(self, demo=False):
        super().__init__(
            application_id="org.chitti.hud",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        self.demo = demo
        self.palette = load_caelestia_palette()
        self.glow_palette = (
            GLOW_PALETTE_DEFAULT
            if GLOW_PALETTE_DEFAULT in ("neon", "caelestia")
            else "neon"
        )
        self.from_top = ORIGIN_EDGE != "bottom"

        self.state = "booting"
        self.label = "Chitti 2.0"
        self.caption = ""
        self.last_caption = ""
        self.target_w = STATE_CONFIG["booting"]["width"]
        self.current_w = self.target_w
        self.state_w_vel = 0.0
        self.alpha = 1.0
        self.card_progress = 0.0
        self.current_card_h = 70.0
        self.target_card_h = 70.0
        self.num_bars = 16
        self.bars = [0.05] * self.num_bars
        self.target_bars = [0.05] * self.num_bars
        self.audio_energy = 0.0

        # Real drop + coupled bounce physics
        self.enter_t = 0.0
        self.exit_progress = 0.0
        self.is_closing = False
        self.pinch_done = False
        self.impact_done = False
        self.impact_t = 0.0
        self.drop_y = 6.0
        self.drop_vy = 0.0
        self.morph_x = 0.0
        self.morph_v = 0.0
        self.jelly_bend = 0.0
        self.jelly_v = 0.0
        self.teardrop = 0.0
        self.neck_s = 1.0
        self.rip_h = 0.0
        self.rip_w = 0.0

        # Perimeter glow timing (starts at pill origin immediately on launch)
        self.glow_sweep_u = 0.0
        self.glow_alpha = 0.0
        self.glow_phase = 0.0
        self.last_frame_us = None
        self.sim_time = 0.0

        self.overlay_hidden = False
        self._hud_input_cleared = False
        self._glow_input_cleared = False

        self.hud_win = None
        self.glow_win = None
        self.hud_area = None
        self.glow_area = None

    def set_state(self, state, label=None, bars=None, caption=None, palette=None):
        if palette in ("neon", "caelestia"):
            self.glow_palette = palette
        if state in STATE_CONFIG:
            self.state = state
            self.target_w = STATE_CONFIG[state]["width"]
            self.label = label if label is not None else STATE_CONFIG[state]["label"]
            if state == "closing":
                self.is_closing = True
            else:
                self.is_closing = False
                self.exit_progress = 0.0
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

    def set_overlay_visible(self, visible):
        self.overlay_hidden = not bool(visible)
        if self.glow_win is not None:
            self.glow_win.set_visible(not self.overlay_hidden)
        if self.hud_win is not None:
            self.hud_win.set_visible(not self.overlay_hidden)
        if visible:
            self.last_frame_us = None
        return False

    def _clear_input_region(self, win):
        try:
            surface = win.get_surface()
            if surface is not None:
                surface.set_input_region(cairo.Region())
                return True
        except Exception:
            pass
        return False

    def on_hud_map(self, win):
        self._hud_input_cleared = self._clear_input_region(win)

    def on_glow_map(self, win):
        self._glow_input_cleared = self._clear_input_region(win)

    def do_activate(self):
        css = Gtk.CssProvider()
        css.load_from_string(
            "window, window.background { background: transparent; box-shadow: none; }"
        )
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        # Layer 1: Fullscreen click-through flowing screen-edge glow
        self.glow_win = Gtk.ApplicationWindow(application=self)
        self.glow_win.set_default_size(1, 1)
        self.glow_win.set_decorated(False)
        self.glow_win.connect("map", self.on_glow_map)

        LayerShell.init_for_window(self.glow_win)
        LayerShell.set_namespace(self.glow_win, "chitti-glow")
        LayerShell.set_layer(self.glow_win, LayerShell.Layer.OVERLAY)
        LayerShell.set_anchor(self.glow_win, LayerShell.Edge.TOP, True)
        LayerShell.set_anchor(self.glow_win, LayerShell.Edge.BOTTOM, True)
        LayerShell.set_anchor(self.glow_win, LayerShell.Edge.LEFT, True)
        LayerShell.set_anchor(self.glow_win, LayerShell.Edge.RIGHT, True)
        LayerShell.set_margin(self.glow_win, LayerShell.Edge.TOP, 0)
        LayerShell.set_margin(self.glow_win, LayerShell.Edge.BOTTOM, 0)
        LayerShell.set_margin(self.glow_win, LayerShell.Edge.LEFT, 0)
        LayerShell.set_margin(self.glow_win, LayerShell.Edge.RIGHT, 0)
        LayerShell.set_exclusive_zone(self.glow_win, -1)
        LayerShell.set_keyboard_mode(self.glow_win, LayerShell.KeyboardMode.NONE)

        self.glow_area = Gtk.DrawingArea()
        self.glow_area.set_hexpand(True)
        self.glow_area.set_vexpand(True)
        self.glow_area.set_draw_func(self.on_glow_draw)
        self.glow_win.set_child(self.glow_area)
        self.glow_win.present()

        # Layer 2: Liquid-drop / glass pill + caption card
        self.hud_win = Gtk.ApplicationWindow(application=self)
        self.hud_win.set_default_size(self.CANVAS_W, self.CANVAS_H)
        self.hud_win.set_decorated(False)
        self.hud_win.connect("map", self.on_hud_map)

        LayerShell.init_for_window(self.hud_win)
        LayerShell.set_namespace(self.hud_win, "chitti-hud")
        LayerShell.set_layer(self.hud_win, LayerShell.Layer.OVERLAY)
        if self.from_top:
            LayerShell.set_anchor(self.hud_win, LayerShell.Edge.TOP, True)
            LayerShell.set_margin(self.hud_win, LayerShell.Edge.TOP, 0)
        else:
            LayerShell.set_anchor(self.hud_win, LayerShell.Edge.BOTTOM, True)
            LayerShell.set_margin(self.hud_win, LayerShell.Edge.BOTTOM, 0)
        LayerShell.set_exclusive_zone(self.hud_win, -1)
        LayerShell.set_keyboard_mode(self.hud_win, LayerShell.KeyboardMode.NONE)

        self.hud_area = Gtk.DrawingArea()
        self.hud_area.set_content_width(self.CANVAS_W)
        self.hud_area.set_content_height(self.CANVAS_H)
        self.hud_area.set_draw_func(self.on_hud_draw)
        self.hud_win.set_child(self.hud_area)
        self.hud_win.present()

        self.hud_area.add_tick_callback(self.on_frame_tick)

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
                cmd = msg.get("cmd")
                if cmd == "quit":
                    GLib.idle_add(self.set_state, "closing", "", None, "")
                    return
                if cmd == "hide_overlay":
                    GLib.idle_add(self.set_overlay_visible, False)
                    continue
                if cmd == "show_overlay":
                    GLib.idle_add(self.set_overlay_visible, True)
                    continue
                GLib.idle_add(
                    self.set_state,
                    msg.get("state", self.state),
                    msg.get("label"),
                    msg.get("bars"),
                    msg.get("caption"),
                    msg.get("palette"),
                )
            except json.JSONDecodeError:
                continue
        GLib.idle_add(self.set_state, "closing", "", None, "")

    def run_demo(self):
        time.sleep(1.9)
        GLib.idle_add(self.set_state, "listening", "Listening for Admin", None, "")
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.8:
            t = time.monotonic()
            bars = [
                0.22
                + 0.76
                * abs(math.sin(t * 7.2 + i * 0.45))
                * abs(math.cos(t * 2.4 + i * 0.22))
                for i in range(self.num_bars)
            ]
            GLib.idle_add(self.set_state, "listening", "Listening for Admin", bars, "")
            time.sleep(0.04)

        GLib.idle_add(self.set_state, "thinking", "Thinking...", None, "")
        time.sleep(1.5)

        GLib.idle_add(self.set_state, "acting", "Acting...", None, "Focusing Brave Origin...")
        time.sleep(1.5)

        words = (
            "Hello Admin. Drop physics, spring bounce, and flowing edge glow are online on CachyOS."
        ).split()
        shown = []
        for word in words:
            shown.append(word)
            text = " ".join(shown)
            for _ in range(4):
                t = time.monotonic()
                bars = [
                    0.20 + 0.78 * abs(math.sin(t * 9.5 + i * 0.55))
                    for i in range(self.num_bars)
                ]
                GLib.idle_add(self.set_state, "speaking", "Chitti 2.0", bars, text)
                time.sleep(0.045)

        time.sleep(1.1)
        GLib.idle_add(self.set_state, "auth", "Admin Auth...", None, "")
        time.sleep(1.2)
        GLib.idle_add(self.set_state, "closing", "", None, "")

    def on_frame_tick(self, _widget, frame_clock, _user_data=None):
        now_us = frame_clock.get_frame_time()
        if self.last_frame_us is None:
            dt = 1.0 / 60.0
        else:
            dt = clamp((now_us - self.last_frame_us) / 1000000.0, 0.001, 0.05)
        self.last_frame_us = now_us
        self.sim_time += dt

        if not self._hud_input_cleared and self.hud_win is not None:
            self._hud_input_cleared = self._clear_input_region(self.hud_win)
        if not self._glow_input_cleared and self.glow_win is not None:
            self._glow_input_cleared = self._clear_input_region(self.glow_win)

        rest_cy = PILL_REST_Y + 23.0

        # Slow, uniform rotation around the entire border (~7-12 s per loop)
        spin = 0.08
        if self.state in ("thinking", "auth"):
            spin = 0.12
        elif self.state in ("acting", "speaking"):
            spin = 0.15
        self.glow_phase = (self.glow_phase + dt * spin) % 1.0

        # Advance entrance or exit physics
        if not self.is_closing:
            self.enter_t += dt
            self.alpha = clamp(self.enter_t / 0.07, 0.0, 1.0)
            self.glow_alpha = min(1.0, self.glow_alpha + dt / 0.14)
            # Start sweeping from the pill origin immediately, reaching opposite edge cleanly
            self.glow_sweep_u = min(1.0, max(0.0, (self.enter_t - 0.02) / GLOW_SWEEP_TIME))

            if self.enter_t < PINCH_TIME:
                # Phase 0: Bud swells and stretches downward attached to screen bezel
                u = self.enter_t / PINCH_TIME
                ease = smoothstep(u)
                self.drop_y = lerp(6.0, DROP_START_Y, ease)
                self.neck_s = lerp(1.0, 0.50, u)
                self.teardrop = 0.0
                self.rip_h = 0.0
                spring_target = 0.0
            else:
                if not self.pinch_done:
                    self.pinch_done = True
                    self.drop_vy = DROP_INIT_VY
                    self.neck_s = 0.0

                dt_since_pinch = self.enter_t - PINCH_TIME
                if dt_since_pinch <= 0.42:
                    self.rip_h = 13.5 * math.exp(-8.5 * dt_since_pinch) * math.cos(28.0 * dt_since_pinch)
                    self.rip_w = 50.0 * (0.60 + 0.40 * clamp(dt_since_pinch / 0.25))
                else:
                    self.rip_h = 0.0

                if not self.impact_done:
                    # Phase 1: Free-fall under gravity as a tapered teardrop
                    self.drop_vy += GRAVITY * dt
                    self.drop_y += self.drop_vy * dt
                    self.teardrop = clamp((self.drop_vy - 80.0) / 360.0, 0.15, 1.0)
                    spring_target = 0.0
                    if self.drop_y >= rest_cy:
                        self.drop_y = rest_cy
                        self.impact_done = True
                        self.impact_t = self.enter_t
                        self.teardrop = 0.0
                        # Kick horizontal expansion & surface-tension wobble on landing
                        self.morph_v = SPRING_W_IMPULSE
                        self.jelly_v = 115.0
                else:
                    # Phase 2: Coupled vertical cushion spring + morph bounce + jelly curvature
                    spring_target = 1.0
                    c_y = 2.0 * SPRING_Y_ZETA * math.sqrt(SPRING_Y_K)
                    c_j = 2.0 * JELLY_ZETA * math.sqrt(JELLY_K)
                    rem = dt
                    sub = 0.002
                    while rem > 0.0:
                        step = sub if rem > sub else rem
                        ay = SPRING_Y_K * (rest_cy - self.drop_y) - c_y * self.drop_vy
                        self.drop_vy += ay * step
                        self.drop_y += self.drop_vy * step

                        aj = JELLY_K * (0.0 - self.jelly_bend) - c_j * self.jelly_v
                        self.jelly_v += aj * step
                        self.jelly_bend += self.jelly_v * step
                        rem -= step
        else:
            self.exit_progress = min(1.0, self.exit_progress + dt / 0.42)
            spring_target = 0.0
            self.glow_sweep_u = max(0.0, 1.0 - smoothstep(self.exit_progress / 0.85))
            self.glow_alpha = max(0.0, 1.0 - max(0.0, (self.exit_progress - 0.35) / 0.65))
            self.alpha = max(0.0, 1.0 - max(0.0, (self.exit_progress - 0.60) / 0.40))
            if self.exit_progress >= 0.42:
                u = (self.exit_progress - 0.42) / 0.58
                ease = u * u
                self.drop_y = lerp(rest_cy, 6.0, ease)
                self.neck_s = clamp(math.sin(u * math.pi * 0.9), 0.0, 0.88)
                self.teardrop = 0.0

        # Sub-stepped morph spring (bead -> pill) and state-width bounce spring
        c_w = 2.0 * SPRING_W_ZETA * math.sqrt(SPRING_W_K)
        c_sw = 2.0 * STATE_W_ZETA * math.sqrt(STATE_W_K)
        rem = dt
        sub = 0.002
        while rem > 0.0:
            step = sub if rem > sub else rem
            aw = SPRING_W_K * (spring_target - self.morph_x) - c_w * self.morph_v
            self.morph_v += aw * step
            self.morph_x += self.morph_v * step

            if not self.is_closing:
                asw = STATE_W_K * (self.target_w - self.current_w) - c_sw * self.state_w_vel
                self.state_w_vel += asw * step
                self.current_w += self.state_w_vel * step
            rem -= step

        # Caption card height + reveal staggered behind bounce
        want_card = 1.0 if (bool(self.caption) and not self.is_closing and self.morph_x > 0.65) else 0.0
        card_k = 1.0 - math.exp(-12.0 * dt)
        self.card_progress += (want_card - self.card_progress) * card_k
        self.current_card_h += (self.target_card_h - self.current_card_h) * card_k

        # Equalizer bars + energy driver for edge glow spread
        t = self.sim_time
        bar_k = 1.0 - math.exp(-18.0 * dt)
        if self.state in ("thinking", "auth"):
            for i in range(self.num_bars):
                wave = 0.18 + 0.34 * (0.5 + 0.5 * math.sin(t * 5.2 - i * 0.4))
                self.bars[i] += (wave - self.bars[i]) * bar_k
        elif self.state == "acting":
            for i in range(self.num_bars):
                wave = 0.24 + 0.44 * (0.5 + 0.5 * math.sin(t * 7.4 - i * 0.48))
                self.bars[i] += (wave - self.bars[i]) * bar_k
        elif self.state in ("listening", "speaking"):
            fast_k = 1.0 - math.exp(-26.0 * dt)
            for i in range(self.num_bars):
                self.bars[i] += (self.target_bars[i] - self.bars[i]) * fast_k
        else:
            for i in range(self.num_bars):
                self.bars[i] += (0.06 - self.bars[i]) * bar_k

        raw_energy = sum(self.bars) / float(self.num_bars)
        self.audio_energy += (raw_energy - self.audio_energy) * (1.0 - math.exp(-14.0 * dt))

        if not self.overlay_hidden:
            if self.glow_area is not None:
                self.glow_area.queue_draw()
            if self.hud_area is not None:
                self.hud_area.queue_draw()

        if self.is_closing and self.exit_progress >= 1.0:
            self.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def _active_glow_stops(self):
        if self.glow_palette == "caelestia":
            stops = [
                self.palette["primary"],
                self.palette["secondary"],
                self.palette["tertiary"],
            ]
        else:
            stops = NEON_STOPS
        if self.state == "auth":
            return [lerp_rgb(c, AUTH_TINT, 0.55) for c in stops]
        return stops

    def on_glow_draw(self, _area, cr, width, height):
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        if self.glow_alpha <= 0.01 or width < 40 or height < 40:
            return

        w = float(width)
        h = float(height)
        p = 2.0 * (w + h)
        cx = w / 2.0
        half_w = w / 2.0
        branch_len = w + h

        stops = self._active_glow_stops()
        phase = self.glow_phase
        t = self.sim_time
        energy = self.audio_energy
        breath = 0.5 + 0.5 * math.sin(t * 2.2)
        d = clamp(GLOW_DEPTH_BASE + energy * 34.0 + breath * 4.0, 44.0, GLOW_DEPTH_MAX)
        peak_a = clamp((0.68 + energy * 0.22) * self.glow_alpha, 0.0, 0.92)

        sweep_dist = smoothstep(self.glow_sweep_u) * (branch_len + GLOW_FEATHER)
        u_tr = w / p
        u_br = (w + h) / p
        u_bl = (2.0 * w + h) / p

        cr.save()
        if not self.from_top:
            cr.translate(0.0, h)
            cr.scale(1.0, -1.0)

        def paint_full_edge(trap_pts, col_grad, mask_grad):
            cr.save()
            cr.new_path()
            cr.move_to(trap_pts[0][0], trap_pts[0][1])
            for px, py in trap_pts[1:]:
                cr.line_to(px, py)
            cr.close_path()
            cr.clip()
            cr.set_antialias(cairo.ANTIALIAS_NONE)
            cr.set_source(col_grad)
            cr.mask(mask_grad)
            cr.restore()

        # 1. Transient spawn bloom at pill origin (fades cleanly to zero once settled)
        bloom_fade = 1.0 - smoothstep((self.glow_sweep_u - 0.18) / 0.55)
        bloom_a = clamp(0.76 * self.glow_alpha * bloom_fade, 0.0, 0.80)
        if bloom_a > 0.01:
            bloom_r = lerp(40.0, 280.0, clamp(self.glow_sweep_u * 2.2))
            b_col = sample_cycle(stops, (0.5 * u_tr) + phase)
            core_col = lerp_rgb(b_col, (1.0, 1.0, 1.0), 0.30)
            bloom = cairo.RadialGradient(cx, 0.0, 2.0, cx, 0.0, bloom_r)
            bloom.add_color_stop_rgba(0.0, core_col[0], core_col[1], core_col[2], bloom_a)
            bloom.add_color_stop_rgba(0.38, b_col[0], b_col[1], b_col[2], bloom_a * 0.55)
            bloom.add_color_stop_rgba(1.0, b_col[0], b_col[1], b_col[2], 0.0)
            cr.set_source(bloom)
            cr.rectangle(max(0.0, cx - bloom_r), 0.0, min(w, bloom_r * 2.0), min(h, bloom_r))
            cr.fill()

        # 2. Uniform 360-degree border line (seamless single pass per edge once lit)
        top_trap = [(0.0, 0.0), (w, 0.0), (w - d, d), (d, d)]
        top_col = make_arc_gradient(0.0, 0.0, w, 0.0, stops, phase, 0.0, u_tr)
        top_mask = lambda a: make_depth_mask(0.0, 0.0, 0.0, d, a)
        if sweep_dist >= half_w + GLOW_FEATHER:
            paint_full_edge(top_trap, top_col, top_mask(peak_a))
        else:
            paint_feathered_segment(
                cr, top_trap, top_col, top_mask,
                lambda a_s, b_s: (cx + a_s, 0.0, b_s - a_s, d),
                0.0, half_w, sweep_dist, GLOW_FEATHER, peak_a,
            )
            paint_feathered_segment(
                cr, top_trap, top_col, top_mask,
                lambda a_s, b_s: (cx - b_s, 0.0, b_s - a_s, d),
                0.0, half_w, sweep_dist, GLOW_FEATHER, peak_a,
            )

        right_trap = [(w, 0.0), (w, h), (w - d, h - d), (w - d, d)]
        right_col = make_arc_gradient(w, 0.0, w, h, stops, phase, u_tr, u_br)
        right_mask = lambda a: make_depth_mask(w, 0.0, w - d, 0.0, a)
        if sweep_dist >= half_w + h + GLOW_FEATHER:
            paint_full_edge(right_trap, right_col, right_mask(peak_a))
        else:
            paint_feathered_segment(
                cr, right_trap, right_col, right_mask,
                lambda a_s, b_s: (w - d, a_s - half_w, d, b_s - a_s),
                half_w, half_w + h, sweep_dist, GLOW_FEATHER, peak_a,
            )

        left_trap = [(0.0, 0.0), (d, d), (d, h - d), (0.0, h)]
        left_col = make_arc_gradient(0.0, h, 0.0, 0.0, stops, phase, u_bl, 1.0)
        left_mask = lambda a: make_depth_mask(0.0, 0.0, d, 0.0, a)
        if sweep_dist >= half_w + h + GLOW_FEATHER:
            paint_full_edge(left_trap, left_col, left_mask(peak_a))
        else:
            paint_feathered_segment(
                cr, left_trap, left_col, left_mask,
                lambda a_s, b_s: (0.0, a_s - half_w, d, b_s - a_s),
                half_w, half_w + h, sweep_dist, GLOW_FEATHER, peak_a,
            )

        bot_trap = [(0.0, h), (w, h), (w - d, h - d), (d, h - d)]
        bot_col = make_arc_gradient(w, h, 0.0, h, stops, phase, u_br, u_bl)
        bot_mask = lambda a: make_depth_mask(0.0, h, 0.0, h - d, a)
        if sweep_dist >= branch_len + GLOW_FEATHER:
            paint_full_edge(bot_trap, bot_col, bot_mask(peak_a))
        else:
            paint_feathered_segment(
                cr, bot_trap, bot_col, bot_mask,
                lambda a_s, b_s: (w - (b_s - (half_w + h)), h - d, b_s - a_s, d),
                half_w + h, branch_len, sweep_dist, GLOW_FEATHER, peak_a,
            )
            paint_feathered_segment(
                cr, bot_trap, bot_col, bot_mask,
                lambda a_s, b_s: (a_s - (half_w + h), h - d, b_s - a_s, d),
                half_w + h, branch_len, sweep_dist, GLOW_FEATHER, peak_a,
            )

        # 3. Brief transient join pulse at opposite edge center (fades to zero)
        if not self.is_closing and branch_len - 40.0 <= sweep_dist < branch_len + GLOW_FEATHER:
            meet_t = clamp((sweep_dist - (branch_len - 40.0)) / (GLOW_FEATHER + 40.0))
            fa = math.sin(meet_t * math.pi) * self.glow_alpha * 0.45
            if fa > 0.01:
                fr = lerp(50.0, 210.0, meet_t)
                fcol = lerp_rgb(sample_cycle(stops, 0.5 * (u_br + u_bl) + phase), (1.0, 1.0, 1.0), 0.25)
                fg = cairo.RadialGradient(cx, h, 2.0, cx, h, fr)
                fg.add_color_stop_rgba(0.0, fcol[0], fcol[1], fcol[2], fa)
                fg.add_color_stop_rgba(1.0, fcol[0], fcol[1], fcol[2], 0.0)
                cr.set_source(fg)
                cr.rectangle(max(0.0, cx - fr), max(0.0, h - fr), fr * 2.0, fr)
                cr.fill()

        cr.restore()

    def on_hud_draw(self, _area, cr, width, height):
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)

        a = self.alpha
        if a <= 0.01:
            return

        t = self.sim_time
        cx = width / 2.0
        base_pill_h = 46.0
        bead_d = 46.0
        card_col = self.palette["card"]
        pill_col = self.palette["pill"]
        accent = self.palette[STATE_CONFIG[self.state]["accent"]]
        if self.state == "auth":
            accent = lerp_rgb(accent, AUTH_TINT, 0.45)
        text_col = self.palette["text"]
        subtext_col = self.palette["subtext"]

        # Couple volume-preserving squash & stretch to drop speed and horizontal bounce
        m = max(-0.08, self.morph_x)
        if not self.is_closing and not self.impact_done:
            if self.enter_t < PINCH_TIME:
                u = self.enter_t / PINCH_TIME
                scale_x = lerp(0.84, 0.78, u)
                scale_y = lerp(0.86, 1.24, u)
            else:
                stretch = clamp(self.drop_vy / 460.0, 0.0, 0.30)
                scale_x = 0.86 - stretch * 0.25
                scale_y = 1.12 + stretch * 0.65
        else:
            overshoot = max(0.0, self.morph_x - 1.0)
            vel_squash = clamp(self.drop_vy / 1100.0, -0.18, 0.24)
            dt_imp = self.enter_t - self.impact_t
            impact_hit = math.exp(-((dt_imp / 0.065) ** 2)) if self.impact_done else 0.0
            scale_x = clamp(1.0 + impact_hit * 0.14, 0.88, 1.20)
            scale_y = clamp(1.0 - 0.22 * overshoot - 0.18 * impact_hit + vel_squash * 0.45, 0.68, 1.22)

        pill_w = max(24.0, (bead_d + (self.current_w - bead_d) * max(0.0, m)) * scale_x)
        pill_h = max(28.0, base_pill_h * scale_y)
        pill_cy = self.drop_y if self.from_top else (float(height) - self.drop_y)
        pill_x = cx - pill_w / 2.0
        pill_y = pill_cy - pill_h / 2.0

        # Edge recoil meniscus ripple after droplet snaps free
        if self.rip_h > 0.6:
            draw_edge_ripple(cr, cx, self.rip_w, self.rip_h, float(height), self.from_top, pill_col, accent, a)

        # Tiny surface-tension splash beads orbiting out on impact and getting reabsorbed
        if self.impact_done and not self.is_closing:
            dt_s = self.enter_t - self.impact_t
            if 0.0 <= dt_s <= 0.44:
                u = dt_s / 0.44
                arc = math.sin(u * math.pi)
                b_alpha = clamp((1.0 - u * u) * a, 0.0, 1.0)
                sign = 1.0 if self.from_top else -1.0
                for side, dist_x, lift_y, br in ((-1.0, 34.0, 18.0, 4.6), (1.0, 26.0, 13.0, 3.6)):
                    bx = cx + side * (pill_w * 0.44 + dist_x * arc)
                    by = pill_cy - sign * (lift_y * arc)
                    rad = max(0.8, br * (1.0 - 0.35 * u))
                    cr.new_path()
                    cr.arc(bx, by, rad, 0.0, 2.0 * math.pi)
                    bcol = lerp_rgb(pill_col, accent, 0.65)
                    cr.set_source_rgba(bcol[0], bcol[1], bcol[2], 0.85 * b_alpha)
                    cr.fill_preserve()
                    cr.set_line_width(0.9)
                    cr.set_source_rgba(1.0, 1.0, 1.0, 0.55 * b_alpha)
                    cr.stroke()

        # 1. Outer rounded liquid-glass caption card behind the pill
        pad_x = 16.0
        pad_top = 12.0
        pad_bottom = 16.0
        caption_gap = 12.0
        card_w = pill_w + pad_x * 2.0
        card_x = cx - card_w / 2.0
        collapsed_h = pill_h + pad_top * 2.0
        max_card_h = (float(height) - (pill_y - pad_top) - 10.0) if self.from_top else (pill_y + pill_h + pad_top - 10.0)

        caption_to_draw = self.caption if self.caption else self.last_caption
        layout = None
        if caption_to_draw and self.card_progress > 0.01:
            layout = PangoCairo.create_layout(cr)
            layout.set_font_description(Pango.FontDescription.from_string("Sans 10.5"))
            layout.set_width(int(max(60.0, card_w - 40.0) * Pango.SCALE))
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

        if self.card_progress > 0.01 and not self.is_closing:
            draw_h = collapsed_h + (self.current_card_h - collapsed_h) * self.card_progress
            card_y = (pill_y - pad_top) if self.from_top else (pill_y + pill_h + pad_top - draw_h)
            card_alpha = self.card_progress * a

            def card_path():
                draw_rounded_rect(cr, card_x, card_y, card_w, draw_h, 24.0)

            render_liquid_glass(
                cr, card_path, card_x, card_y, card_w, draw_h, card_col, accent, card_alpha, t, sheen_phase=1.8
            )

            if layout is not None:
                text_alpha = clamp((self.card_progress - 0.22) / 0.78) * a
                if text_alpha > 0.02:
                    cr.save()
                    draw_rounded_rect(cr, card_x, card_y, card_w, draw_h, 24.0)
                    cr.clip()
                    text_y = (pill_y + pill_h + caption_gap) if self.from_top else (card_y + pad_bottom)
                    cr.move_to(card_x + 20.0, text_y)
                    cr.set_source_rgba(
                        subtext_col[0], subtext_col[1], subtext_col[2], 0.95 * text_alpha
                    )
                    PangoCairo.show_layout(cr, layout)
                    cr.restore()

        # 2. Morphing liquid-drop / jelly-glass pill in front of the card
        def pill_path():
            build_liquid_shape(
                cr, cx, pill_cy, pill_w, pill_h, self.neck_s, self.teardrop, self.jelly_bend, float(height), self.from_top
            )

        render_liquid_glass(
            cr, pill_path, pill_x, pill_y, pill_w, pill_h, pill_col, accent, a, t, sheen_phase=0.0
        )

        # Reveal label & equalizer behind the spring expansion
        content_alpha = clamp((self.morph_x - 0.56) / 0.34) * a
        if content_alpha <= 0.02:
            return

        cr.save()
        pill_path()
        cr.clip()

        c_scale = 0.94 + 0.06 * content_alpha
        cr.translate(cx, pill_cy)
        cr.scale(c_scale, 1.0)
        cr.translate(-cx, -pill_cy)

        # Pulsing status orb
        pulse = 0.75 + 0.25 * math.sin(t * 5.0)
        orb_x = pill_x + 24.0
        orb_y = pill_cy
        cr.new_path()
        cr.arc(orb_x, orb_y, 7.8, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.28 * pulse * content_alpha)
        cr.fill()
        cr.arc(orb_x, orb_y, 4.5, 0.0, 2.0 * math.pi)
        cr.set_source_rgba(accent[0], accent[1], accent[2], 0.96 * content_alpha)
        cr.fill()

        # Status label
        if self.label:
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(13.5)
            ext = cr.text_extents(self.label)
            cr.move_to(orb_x + 16.0, orb_y - (ext.height / 2.0 + ext.y_bearing))
            cr.set_source_rgba(text_col[0], text_col[1], text_col[2], 0.96 * content_alpha)
            cr.show_text(self.label)

        # 16-bar equalizer
        vis_alpha = clamp((pill_w - 230.0) / 80.0) * content_alpha
        if vis_alpha > 0.02:
            bar_spacing = 8.0
            total_bar_w = (self.num_bars - 1) * bar_spacing
            start_x = pill_x + pill_w - 26.0 - total_bar_w
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_width(3.8)
            for i, level in enumerate(self.bars):
                bx = start_x + i * bar_spacing
                half_h = max(2.0, level * 13.0)
                if self.glow_palette == "neon":
                    bar_col = sample_cycle(NEON_STOPS, self.glow_phase + (i / float(self.num_bars)) * 0.45)
                else:
                    bar_col = accent
                cr.set_source_rgba(bar_col[0], bar_col[1], bar_col[2], 0.94 * vis_alpha)
                cr.move_to(bx, orb_y - half_h)
                cr.line_to(bx, orb_y + half_h)
                cr.stroke()

        cr.restore()


if __name__ == "__main__":
    app = ChittiHUD(demo="--demo" in sys.argv)
    app.run(None)
