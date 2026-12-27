#!/usr/bin/env python3
"""Minecraft Skin Viewer - a 3D viewer for Java Edition skin PNGs.

Parses 64x64 (modern, 1.8+) and 64x32 (legacy) Minecraft skins and renders the
blocky player model with all six body parts, inner + outer layers, slim/classic
arms and a soft studio backdrop.  No OpenGL or game assets are required: the 3D
renderer is a small, vectorised, z-buffered software rasteriser built on NumPy
and Pillow, and the desktop UI uses the standard Tkinter toolkit.

Examples
--------
    python minecraft_skin_viewer.py
    python minecraft_skin_viewer.py KingSkin1.png
    python minecraft_skin_viewer.py oldSteveSkin.png --walk
    python minecraft_skin_viewer.py KingSkin1.png --render king_3d.png

Run with --help for all options.
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from PIL import Image

try:  # Tkinter is only needed for the interactive window, not for --render.
    import tkinter as tk
    from tkinter import filedialog, messagebox
    from PIL import ImageTk
except Exception:  # pragma: no cover - depends on the local Python build
    tk = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    ImageTk = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Errors and skin parsing
# ---------------------------------------------------------------------------

class SkinError(ValueError):
    """Raised when a file is not a Minecraft skin we can display."""


# Classic 64x32 skins only had one layer for the body, arms and legs.  Newer
# Minecraft versions duplicate the right limbs onto the left side (mirrored,
# face by face).  Coordinates below match the official format conversion:
# (source x, source y, width, height, destination x, destination y).
_LEGACY_MIRROR_COPIES = (
    # Left leg, copied from the right leg
    (4, 16, 4, 4, 20, 48),    # top
    (8, 16, 4, 4, 24, 48),    # bottom
    (0, 20, 4, 12, 24, 52),   # outer side
    (4, 20, 4, 12, 20, 52),   # front
    (8, 20, 4, 12, 16, 52),   # inner side
    (12, 20, 4, 12, 28, 52),  # back
    # Left arm, copied from the right arm
    (44, 16, 4, 4, 36, 48),   # top
    (48, 16, 4, 4, 40, 48),   # bottom
    (40, 20, 4, 12, 40, 52),  # outer side
    (44, 20, 4, 12, 36, 52),  # front
    (48, 20, 4, 12, 32, 52),  # inner side
    (52, 20, 4, 12, 44, 52),  # back
)

# If a skin has an entirely opaque background (old skins often did), its unused
# overlay areas contain background colour instead of transparency.  These boxes
# are cleared in that case so the character does not grow a giant coloured hat.
# All boxes are (x, y, width, height) in the normalised 64x64 texture.
_MODERN_OUTER_CLEAR_BOXES = (
    (32, 0, 32, 16),    # hat layer
    (20, 32, 16, 4),    # jacket, top + bottom
    (16, 36, 24, 12),   # jacket, four sides
    (40, 32, 16, 16),   # right sleeve
    (48, 48, 16, 16),   # left sleeve
    (0, 32, 16, 16),    # right pants
    (0, 48, 16, 16),    # left pants
)
_LEGACY_OUTER_CLEAR_BOXES = ((32, 0, 32, 16),)  # hat layer only


def _convert_legacy_texture(src: np.ndarray) -> np.ndarray:
    """Expand a 64x32 legacy texture into the modern 64x64 layout."""
    out = np.zeros((64, 64, 4), dtype=np.uint8)
    out[:32, :, :] = src
    for sx, sy, w, h, dx, dy in _LEGACY_MIRROR_COPIES:
        out[dy:dy + h, dx:dx + w, :] = src[sy:sy + h, sx:sx + w, :][:, ::-1, :]
    return out


def _clear_boxes(tex: np.ndarray, boxes: Sequence[tuple[int, int, int, int]]) -> None:
    for x, y, w, h in boxes:
        tex[y:y + h, x:x + w, :] = 0


def _area_has_transparency(tex: np.ndarray, x: int, y: int, w: int, h: int) -> bool:
    return bool((tex[y:y + h, x:x + w, 3] != 255).any())


def _area_is_solid_colour(tex: np.ndarray, x: int, y: int, w: int, h: int,
                          rgb: tuple[int, int, int]) -> bool:
    area = tex[y:y + h, x:x + w, :]
    return bool((area[:, :, 0] == rgb[0]).all() and
                (area[:, :, 1] == rgb[1]).all() and
                (area[:, :, 2] == rgb[2]).all() and
                (area[:, :, 3] == 255).all())


def _infer_slim(tex: np.ndarray) -> bool:
    """Guess the 3-pixel arm model the same way Minecraft skin tools do.

    Slim arm layouts leave four small two-pixel-wide strips unused in both arm
    regions.  Transparent (or uniformly black/white) pixels in all of those
    strips mean the skin was made for the slim model.
    """
    strips = ((50, 16, 2, 4), (54, 20, 2, 12), (42, 48, 2, 4), (46, 52, 2, 12))
    if any(_area_has_transparency(tex, *strip) for strip in strips):
        return True
    if all(_area_is_solid_colour(tex, *strip, (0, 0, 0)) for strip in strips):
        return True
    if all(_area_is_solid_colour(tex, *strip, (255, 255, 255)) for strip in strips):
        return True
    return False


@dataclass
class Skin:
    """A parsed Minecraft skin.

    Attributes:
        path: Original file path, if loaded from disk.
        original: The untouched RGBA pixels (64x32 or 64x64).
        texture: A normalised 64x64 RGBA texture used by the renderer.
        legacy: True when the input was a classic 64x32 skin.
        inferred_slim: Whether the texture's unused arm strips imply 3 px arms.
    """

    path: Optional[str]
    original: np.ndarray
    texture: np.ndarray
    legacy: bool
    inferred_slim: bool

    @property
    def name(self) -> str:
        return Path(self.path).name if self.path else "Untitled skin"

    @property
    def width(self) -> int:
        return 64

    @property
    def height(self) -> int:
        return 32 if self.legacy else 64


def load_skin(path: str | Path) -> Skin:
    """Load and validate a 64x64 or 64x32 Minecraft skin PNG."""
    p = Path(path)
    if not p.is_file():
        raise SkinError(f"Skin file not found: {p}")
    try:
        with Image.open(p) as im:
            if im.size == (64, 32):
                legacy = True
            elif im.size == (64, 64):
                legacy = False
            else:
                raise SkinError(
                    f"Unsupported skin size {im.size[0]}x{im.size[1]}. "
                    "Minecraft Java skins must be 64x64 or 64x32 pixels."
                )
            original = np.asarray(im.convert("RGBA"), dtype=np.uint8).copy()
    except SkinError:
        raise
    except Exception as exc:  # Pillow raises a variety of exception types
        raise SkinError(f"Could not read {p.name} as an image: {exc}") from exc

    if legacy:
        opaque_background = not bool((original[:, :, 3] < 255).any())
        texture = _convert_legacy_texture(original)
        if opaque_background:
            _clear_boxes(texture, _LEGACY_OUTER_CLEAR_BOXES)
        inferred_slim = False  # the legacy format only had one arm layout
    else:
        opaque_background = not bool((original[:, :, 3] < 255).any())
        texture = original.copy()
        if opaque_background:
            _clear_boxes(texture, _MODERN_OUTER_CLEAR_BOXES)
        inferred_slim = _infer_slim(texture)

    return Skin(str(p), original, texture, legacy, inferred_slim)


# ---------------------------------------------------------------------------
# Player model definition: boxes, pivots and UV mappings
# ---------------------------------------------------------------------------

# Directions in texture-layout order.  Model space: +X is the character's left
# (viewer's right when facing the front), +Y is up, +Z is the front.
FACES = ("top", "bottom", "right", "front", "left", "back")

_FACE_NORMALS = {
    "top": (0.0, 1.0, 0.0),
    "bottom": (0.0, -1.0, 0.0),
    "right": (-1.0, 0.0, 0.0),
    "front": (0.0, 0.0, 1.0),
    "left": (1.0, 0.0, 0.0),
    "back": (0.0, 0.0, -1.0),
}


def face_layout(face: str, w: float, h: float, d: float) -> tuple[int, int, int, int]:
    """Return (x offset, y offset, width, height) of a face in a box UV net."""
    if face == "top":
        return int(d), 0, int(w), int(d)
    if face == "bottom":
        return int(d + w), 0, int(w), int(d)
    if face == "right":
        return 0, int(d), int(d), int(h)
    if face == "front":
        return int(d), int(d), int(w), int(h)
    if face == "left":
        return int(d + w), int(d), int(d), int(h)
    return int(2 * d + w), int(d), int(w), int(h)  # back


def face_local_point(face: str, a: float, b: float, w: float, h: float, d: float
                     ) -> tuple[float, float, float]:
    """Map face UV coordinates (a, b) in [0,1]^2 to a point on a box.

    a runs left-to-right and b top-to-bottom as seen from outside that face,
    in the orientation in which the face appears in the skin texture.
    """
    hw, hh, hd = w / 2.0, h / 2.0, d / 2.0
    if face == "front":
        return -hw + a * w, hh - b * h, hd
    if face == "back":
        return hw - a * w, hh - b * h, -hd
    if face == "right":  # character's right side, -X
        return -hw, hh - b * h, -hd + a * d
    if face == "left":  # character's left side, +X
        return hw, hh - b * h, hd - a * d
    if face == "top":
        return -hw + a * w, hh, -hd + b * d
    # bottom (Minecraft 1.0+ orientation)
    return -hw + a * w, -hh, -hd + b * d


@dataclass(frozen=True)
class PartSpec:
    name: str
    pivot: tuple[float, float, float]
    center: tuple[float, float, float]  # classic-width arm/box centre
    size: tuple[int, int, int]          # width, height, depth (classic arm width)
    base_uv: tuple[int, int]
    overlay_uv: Optional[tuple[int, int]]
    outer_inflate: float


# Pivots follow the vanilla player model (arm shoulders sit 2 px below the top
# of the torso, legs pivot at the hips).  Overlay boxes are inflated by 0.25 px
# on the body/limbs and 0.5 px on the head, exactly like Minecraft.
PART_SPECS: tuple[PartSpec, ...] = (
    PartSpec("head", (0.0, 24.0, 0.0), (0.0, 28.0, 0.0), (8, 8, 8),
             (0, 0), (32, 0), 0.50),
    PartSpec("body", (0.0, 12.0, 0.0), (0.0, 18.0, 0.0), (8, 12, 4),
             (16, 16), (16, 32), 0.25),
    PartSpec("right_arm", (-5.0, 22.0, 0.0), (-6.0, 18.0, 0.0), (4, 12, 4),
             (40, 16), (40, 32), 0.25),
    PartSpec("left_arm", (5.0, 22.0, 0.0), (6.0, 18.0, 0.0), (4, 12, 4),
             (32, 48), (48, 48), 0.25),
    PartSpec("right_leg", (-1.9, 12.0, 0.0), (-1.9, 6.0, 0.0), (4, 12, 4),
             (0, 16), (0, 32), 0.25),
    PartSpec("left_leg", (1.9, 12.0, 0.0), (1.9, 6.0, 0.0), (4, 12, 4),
             (16, 48), (0, 48), 0.25),
)

ARM_PARTS = ("right_arm", "left_arm")


def _part_width(part: PartSpec, slim: bool) -> int:
    if slim and part.name in ARM_PARTS:
        return 3
    return part.size[0]


def _part_center(part: PartSpec, width: int) -> tuple[float, float, float]:
    """Return the box centre; slim arms shrink towards the body."""
    if part.name == "right_arm":
        return part.pivot[0] - (width / 2.0 - 1.0), part.center[1], part.center[2]
    if part.name == "left_arm":
        return part.pivot[0] + (width / 2.0 - 1.0), part.center[1], part.center[2]
    return part.center


def all_uv_face_rects() -> list[tuple[str, str, bool, tuple[int, int, int, int]]]:
    """Return every used UV rectangle: (part, face, is_outer, rect)."""
    result = []
    for part in PART_SPECS:
        for slim in (False, True):
            if slim and part.name not in ARM_PARTS:
                continue
            w, h, d = _part_width(part, slim), part.size[1], part.size[2]
            layers = [(False, part.base_uv)]
            if part.overlay_uv is not None:
                layers.append((True, part.overlay_uv))
            for is_outer, (u, v) in layers:
                for face in FACES:
                    fx, fy, fw, fh = face_layout(face, w, h, d)
                    result.append((part.name + ("/slim" if slim else ""), face, is_outer,
                                   (u + fx, v + fy, fw, fh)))
    return result


# ---------------------------------------------------------------------------
# Poses and camera maths
# ---------------------------------------------------------------------------

def _rot_x(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array(((1, 0, 0), (0, c, -s), (0, s, c)), dtype=np.float32)


def _rot_y(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array(((c, 0, s), (0, 1, 0), (-s, 0, c)), dtype=np.float32)


def _rot_z(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array(((c, -s, 0), (s, c, 0), (0, 0, 1)), dtype=np.float32)


# Walk cycle: radians per second and the snapshot time that gives a full stride.
WALK_SPEED = 6.2
WALK_SNAPSHOT_TIME = 0.24


def pose_rotations(time_s: float, walking: bool) -> tuple[dict[str, np.ndarray], float]:
    """Return per-part rotation matrices and a vertical root offset."""
    eye = np.eye(3, dtype=np.float32)
    if walking:
        phase = time_s * WALK_SPEED
        swing = math.sin(phase)
        bob = abs(math.cos(phase)) * 0.36
        rot = {
            "head": _rot_y(swing * 0.045) @ _rot_x(math.sin(phase * 2.0) * 0.025),
            "body": eye,
            "right_arm": _rot_x(-swing * 0.78) @ _rot_z(-0.075),
            "left_arm": _rot_x(swing * 0.78) @ _rot_z(0.075),
            "right_leg": _rot_x(swing * 0.82),
            "left_leg": _rot_x(-swing * 0.82),
        }
        return rot, bob

    # Relaxed standing pose: arms sit a tiny bit away from the torso.
    rot = {
        "head": eye,
        "body": eye,
        "right_arm": _rot_z(-0.055),
        "left_arm": _rot_z(0.055),
        "right_leg": eye,
        "left_leg": eye,
    }
    return rot, 0.0


# Camera defaults.  Coordinates are 1/16-block "skin pixels"; the character is
# 32 units tall and stands on y = 0.
TARGET = np.array((0.0, 14.6, 0.0), dtype=np.float32)
BASE_DISTANCE = 88.0
FOV_DEGREES = 26.0
MIN_ZOOM, MAX_ZOOM = 0.55, 2.0
MIN_PITCH, MAX_PITCH = -30.0, 70.0

# View-space lights: key from the upper left, soft fill from the right.
_LIGHT_KEY = np.array((-0.29, 0.627, 0.724), dtype=np.float32)
_LIGHT_FILL = np.array((0.803, 0.107, 0.589), dtype=np.float32)
_AMBIENT, _KEY_STRENGTH, _FILL_STRENGTH = 0.64, 0.40, 0.12
_SHADOW_COLOUR = np.array((0.012, 0.018, 0.030), dtype=np.float32)


# ---------------------------------------------------------------------------
# Software 3D renderer
# ---------------------------------------------------------------------------

class Renderer:
    """Renders a Skin to a Pillow image using a z-buffered triangle rasteriser.

    The rasteriser works in screen space.  Each box face is split into two
    textured triangles; per triangle we solve barycentric coordinates for the
    pixels in its bounding box (vectorised with NumPy), depth-test them and
    sample the nearest texel from the 64x64 skin.  Inner layers are opaque and
    fill the depth buffer.  Outer layers are double-sided, sorted back-to-front
    and alpha-blended, so semi-transparent pixels and cut-outs look right.
    """

    def __init__(self, supersample: int = 2):
        self.supersample = max(1, int(supersample))
        self._bg_cache: dict[tuple[int, int], np.ndarray] = {}
        self._scene_cache: dict[tuple, np.ndarray] = {}

    # -- background ---------------------------------------------------------
    def _background(self, width: int, height: int) -> np.ndarray:
        key = (width, height)
        cached = self._bg_cache.get(key)
        if cached is not None:
            return cached

        y, x = np.mgrid[0:height, 0:width].astype(np.float32)
        v = (y / max(1, height - 1))[..., None]
        top = np.array((0.090, 0.130, 0.192), dtype=np.float32)
        bottom = np.array((0.030, 0.043, 0.064), dtype=np.float32)
        col = top * (1.0 - v) + bottom * v

        # Soft spotlight behind the character.
        gx = (x - width * 0.50) / (width * 0.95)
        gy = (y - height * 0.44) / (height * 0.78)
        glow = np.exp(-(gx * gx + gy * gy) * 2.6).astype(np.float32)
        col += glow[..., None] * np.array((0.145, 0.190, 0.270), dtype=np.float32)

        # Vignette.
        vx = (x - width * 0.50) / (width * 0.60)
        vy = (y - height * 0.50) / (height * 0.62)
        vignette = 1.0 - 0.42 * np.clip(vx * vx + vy * vy - 0.30, 0.0, 1.2)
        col *= vignette[..., None]
        col = np.clip(col, 0.0, 1.0).astype(np.float32)

        if len(self._bg_cache) >= 3:
            self._bg_cache.clear()
        self._bg_cache[key] = col
        return col

    # -- ground shadow -------------------------------------------------------
    def _draw_shadow(self, color: np.ndarray, cam: np.ndarray, right: np.ndarray,
                     up: np.ndarray, back: np.ndarray, focal: float,
                     cx: float, cy: float) -> None:
        """Draw a soft contact shadow under the character's feet.

        A purely physical floor shadow is almost invisible at the viewer's low
        camera pitch, so this is a slightly stylised screen-space ellipse whose
        flatness follows the camera elevation.  It is only a background detail
        and sits behind the model.
        """
        pitch_rad = math.asin(max(-1.0, min(1.0, float(back[1]))))
        fade = max(0.0, min(1.0, math.degrees(pitch_rad) / 8.0))
        if fade <= 0.01:
            return
        height, width = color.shape[:2]
        distance = float(np.linalg.norm(cam - TARGET))

        # Project the origin (between the feet).
        rel = -TARGET
        depth = distance - float(rel @ back)
        if depth <= 0.1:
            return
        gx = cx + float(rel @ right) * focal / depth
        gy = cy - float(rel @ up) * focal / depth
        scale = focal / depth
        rx = 6.2 * scale
        ry = rx * max(0.28, min(0.65, 0.18 + 0.62 * math.sin(max(0.0, pitch_rad))))
        center_y = gy + 0.62 * ry
        spread = 2.2
        xmin = max(0, int(math.floor(gx - spread * rx)))
        xmax = min(width - 1, int(math.ceil(gx + spread * rx)))
        ymin = max(0, int(math.floor(center_y - spread * ry)))
        ymax = min(height - 1, int(math.ceil(center_y + spread * ry)))
        if xmin > xmax or ymin > ymax:
            return

        xs = ((np.arange(xmin, xmax + 1, dtype=np.float32) + 0.5 - gx) / rx)[None, :]
        ys = ((np.arange(ymin, ymax + 1, dtype=np.float32) + 0.5 - center_y) / ry)[:, None]
        q = xs * xs + ys * ys
        alpha = ((0.56 * np.exp(-2.3 * q) + 0.17 * np.exp(-0.6 * q)) * fade).astype(np.float32)
        if float(alpha.max()) <= 0.002:
            return

        patch = color[ymin:ymax + 1, xmin:xmax + 1, :]
        a3 = alpha[..., None]
        color[ymin:ymax + 1, xmin:xmax + 1, :] = patch * (1.0 - a3) + _SHADOW_COLOUR * a3

    def _scene_background(self, width: int, height: int, cam: np.ndarray,
                          right: np.ndarray, up: np.ndarray, back: np.ndarray,
                          focal: float, cx: float, cy: float,
                          tag: tuple) -> np.ndarray:
        """Background + floor shadow, cached for an unchanged camera."""
        key = (width, height, tag)
        cached = self._scene_cache.get(key)
        if cached is not None:
            return cached
        col = self._background(width, height).copy()
        self._draw_shadow(col, cam, right, up, back, focal, cx, cy)
        if len(self._scene_cache) >= 2:
            self._scene_cache.clear()
        self._scene_cache[key] = col
        return col

    # -- main entry point ----------------------------------------------------
    def render(self, skin: Skin, *, width: int, height: int, yaw: float = 25.0,
               pitch: float = 10.0, zoom: float = 1.0, slim: bool = False,
               show_outer: bool = True, time_s: float = 0.0,
               walking: bool = False) -> Image.Image:
        """Render the skin and return an RGB Pillow image of size width x height."""
        ss = self.supersample
        out_w, out_h = max(64, int(width)), max(64, int(height))
        width_px, height_px = out_w * ss, out_h * ss

        # Camera basis.  yaw=0 looks at the character's front (+Z side).
        yaw_r = math.radians(yaw)
        pitch_eff = max(MIN_PITCH, min(MAX_PITCH, float(pitch)))
        zoom_eff = max(MIN_ZOOM, min(MAX_ZOOM, float(zoom)))
        pitch_r = math.radians(pitch_eff)
        cp = math.cos(pitch_r)
        back = np.array((math.sin(yaw_r) * cp, math.sin(pitch_r),
                         math.cos(yaw_r) * cp), dtype=np.float32)  # target -> camera
        forward = -back
        right = np.cross(forward, np.array((0.0, 1.0, 0.0), dtype=np.float32))
        right /= np.linalg.norm(right)
        up = np.cross(right, forward)

        distance = BASE_DISTANCE / zoom_eff
        cam = TARGET + distance * back
        focal = (height_px * 0.5) / math.tan(math.radians(FOV_DEGREES) * 0.5)
        cx = width_px * 0.5
        # Nudge the model slightly below centre so the HUD pill at the top of
        # the viewport never crowds the character's head.
        cy = height_px * 0.52

        scene = self._scene_background(width_px, height_px, cam, right, up, back,
                                       focal, cx, cy,
                                       (round(yaw_r, 5), round(pitch_eff, 4),
                                        round(zoom_eff, 4)))
        color = scene.copy()
        zbuf = np.zeros((height_px, width_px), dtype=np.float32)
        texf = (skin.texture.astype(np.float32) / 255.0)

        rotations, bob = pose_rotations(time_s, walking)
        root_bob = np.array((0.0, bob, 0.0), dtype=np.float32)

        # Rasteriser closure -------------------------------------------------
        def raster(sx: np.ndarray, sy: np.ndarray, iz: np.ndarray, uvpix: np.ndarray,
                   intensity: float, u_lo: int, u_hi: int, v_lo: int, v_hi: int,
                   blend: bool) -> None:
            """Rasterise one convex textured quad (corners TL, TR, BR, BL).

            The quad's screen bounding box is visited once; pixels on either
            side of the TL-BR diagonal are split into the two triangles.  Using
            perspective-correct barycentrics we interpolate inverse depth and
            texture coordinates, depth-test against the z-buffer and write or
            alpha-blend the nearest texel.
            """
            x0, x1, x2, x3 = (float(sx[0]), float(sx[1]), float(sx[2]), float(sx[3]))
            y0, y1, y2, y3 = (float(sy[0]), float(sy[1]), float(sy[2]), float(sy[3]))
            area = ((x0 * y1 - x1 * y0) + (x1 * y2 - x2 * y1) +
                    (x2 * y3 - x3 * y2) + (x3 * y0 - x0 * y3))
            if abs(area) < 1e-5:
                return
            area_a = ((x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)) * (1.0 if area > 0 else -1.0)
            area_b = ((x2 - x0) * (y3 - y0) - (y2 - y0) * (x3 - x0)) * (1.0 if area > 0 else -1.0)
            if area_a <= 1e-6 or area_b <= 1e-6:
                return
            sgn = 1.0 if area > 0.0 else -1.0
            inv_a2, inv_b2 = 1.0 / area_a, 1.0 / area_b

            xmin = max(0, int(math.floor(min(x0, x1, x2, x3))))
            xmax = min(width_px - 1, int(math.ceil(max(x0, x1, x2, x3))))
            ymin = max(0, int(math.floor(min(y0, y1, y2, y3))))
            ymax = min(height_px - 1, int(math.ceil(max(y0, y1, y2, y3))))
            if xmin > xmax or ymin > ymax:
                return

            xs = np.arange(xmin, xmax + 1, dtype=np.float32)[None, :] + 0.5
            ys = np.arange(ymin, ymax + 1, dtype=np.float32)[:, None] + 0.5
            # Outer edge half-planes (interior is positive).
            e_top = ((x1 - x0) * (ys - y0) - (y1 - y0) * (xs - x0)) * sgn
            e_right = ((x2 - x1) * (ys - y1) - (y2 - y1) * (xs - x1)) * sgn
            e_bottom = ((x3 - x2) * (ys - y2) - (y3 - y2) * (xs - x2)) * sgn
            e_left = ((x0 - x3) * (ys - y3) - (y0 - y3) * (xs - x3)) * sgn
            tol = 0.012 * max(1.0, xmax - xmin + 1, ymax - ymin + 1)
            mask = (e_top >= -tol) & (e_right >= -tol) & (e_bottom >= -tol) & (e_left >= -tol)
            if not mask.any():
                return

            # Diagonal TL -> BR.  Negative = triangle A (TL, TR, BR), else B (TL, BR, BL).
            e_diag = ((x2 - x0) * (ys - y0) - (y2 - y0) * (xs - x0)) * sgn
            side_a = e_diag < 0.0
            iz0, iz1, iz2, iz3 = float(iz[0]), float(iz[1]), float(iz[2]), float(iz[3])
            iz_a = (e_right * iz0 - e_diag * iz1 + e_top * iz2) * inv_a2
            iz_b = (e_bottom * iz0 + e_left * iz2 + e_diag * iz3) * inv_b2
            iz_plane = np.where(side_a, iz_a, iz_b)
            zb = zbuf[ymin:ymax + 1, xmin:xmax + 1]
            mask &= iz_plane > zb
            if not mask.any():
                return

            yy, xx = np.nonzero(mask)
            et = e_top[yy, xx]
            er = e_right[yy, xx]
            eb = e_bottom[yy, xx]
            el = e_left[yy, xx]
            ed = e_diag[yy, xx]
            wa = ed < 0.0
            izv = iz_plane[yy, xx]

            # Perspective-correct corner weights.  Corner order: TL, TR, BR, BL.
            p0 = np.where(wa, er * inv_a2, eb * inv_b2) * iz0 / izv
            p1 = np.where(wa, -ed * inv_a2, 0.0) * iz1 / izv
            p2 = np.where(wa, et * inv_a2, el * inv_b2) * iz2 / izv
            p3 = 1.0 - p0 - p1 - p2

            u = p0 * uvpix[0, 0] + p1 * uvpix[1, 0] + p2 * uvpix[2, 0] + p3 * uvpix[3, 0]
            v = p0 * uvpix[0, 1] + p1 * uvpix[1, 1] + p2 * uvpix[2, 1] + p3 * uvpix[3, 1]
            tx = np.floor(u).astype(np.int32)
            ty = np.floor(v).astype(np.int32)
            np.clip(tx, u_lo, u_hi, out=tx)
            np.clip(ty, v_lo, v_hi, out=ty)
            rgba = texf[ty, tx]
            rgb = rgba[:, :3] * intensity
            gy = yy + ymin
            gx = xx + xmin

            if blend:
                a = rgba[:, 3]
                nz = a > 0.0
                if not nz.any():
                    return
                if not nz.all():
                    gy, gx, rgb, a = gy[nz], gx[nz], rgb[nz], a[nz]
                a3 = a[:, None]
                color[gy, gx] = color[gy, gx] * (1.0 - a3) + rgb * a3
            else:
                color[gy, gx] = rgb
                zbuf[gy, gx] = izv

        # Assemble faces ------------------------------------------------------
        outer_faces: list[tuple[float, np.ndarray, np.ndarray, np.ndarray,
                                np.ndarray, float, tuple[int, int, int, int]]] = []

        for part in PART_SPECS:
            w = _part_width(part, slim)
            h, d = part.size[1], part.size[2]
            center = np.array(_part_center(part, w), dtype=np.float32)
            pivot = np.array(part.pivot, dtype=np.float32)
            rot = rotations[part.name]

            # (is_outer, uv origin, inflate)
            layers: list[tuple[bool, tuple[int, int], float]] = [(False, part.base_uv, 0.0)]
            if show_outer and part.overlay_uv is not None and not (skin.legacy and part.name != "head"):
                layers.append((True, part.overlay_uv, part.outer_inflate))

            for is_outer, (u0, v0), inflate in layers:
                bw, bh, bd = w + 2.0 * inflate, h + 2.0 * inflate, d + 2.0 * inflate
                for face in FACES:
                    fx, fy, fw, fh = face_layout(face, w, h, d)
                    u0f, v0f = u0 + fx, v0 + fy
                    if is_outer and not bool((skin.texture[v0f:v0f + fh, u0f:u0f + fw, 3] > 0).any()):
                        continue

                    normal_w = rot @ np.array(_FACE_NORMALS[face], dtype=np.float32)
                    corners = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
                    pts_rest = np.empty((4, 3), dtype=np.float32)
                    for idx, (a, b) in enumerate(corners):
                        lx, ly, lz = face_local_point(face, a, b, bw, bh, bd)
                        pts_rest[idx] = center + np.array((lx, ly, lz), dtype=np.float32)
                    rel = pts_rest - pivot
                    pts_world = pivot + rel @ rot.T + root_bob
                    rel_cam = pts_world - TARGET
                    xv = rel_cam @ right
                    yv = rel_cam @ up
                    depth = distance - rel_cam @ back
                    if bool((depth <= 0.5).any()):
                        continue
                    sx = cx + xv * focal / depth
                    sy = cy - yv * focal / depth
                    inv_depth = (1.0 / depth).astype(np.float32)

                    # Is this face pointing towards the camera?
                    center_rel = rel_cam.mean(axis=0)
                    center_depth = distance - float(center_rel @ back)
                    normal_v = np.array((float(normal_w @ right), float(normal_w @ up),
                                         float(normal_w @ back)), dtype=np.float32)
                    center_v = np.array((float(center_rel @ right), float(center_rel @ up),
                                         -center_depth), dtype=np.float32)
                    facing = float(normal_v @ (-center_v))
                    if not is_outer and facing <= 0.0:
                        continue
                    if is_outer and facing <= 0.0:
                        normal_v = -normal_v  # inner side of a double-sided overlay

                    intensity = (_AMBIENT
                                 + _KEY_STRENGTH * max(0.0, float(normal_v @ _LIGHT_KEY))
                                 + _FILL_STRENGTH * max(0.0, float(normal_v @ _LIGHT_FILL)))
                    uvpix = np.array(((u0f, v0f), (u0f + fw, v0f),
                                      (u0f + fw, v0f + fh), (u0f, v0f + fh)), dtype=np.float32)
                    region = (u0f, u0f + fw - 1, v0f, v0f + fh - 1)
                    if is_outer:
                        outer_faces.append((center_depth, sx, sy, inv_depth, uvpix,
                                            intensity, region))
                    else:
                        raster(sx, sy, inv_depth, uvpix, intensity, *region, blend=False)

        # Translucent / overlay pass, far to near.
        outer_faces.sort(key=lambda item: item[0], reverse=True)
        for _depth, sx, sy, inv_depth, uvpix, intensity, region in outer_faces:
            raster(sx, sy, inv_depth, uvpix, intensity, *region, blend=True)

        # Resolve and convert to 8-bit RGB.
        if ss > 1:
            color = color.reshape(out_h, ss, out_w, ss, 3).mean(axis=(1, 3))
        arr = np.clip(color * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        return Image.fromarray(arr, "RGB")


# ---------------------------------------------------------------------------
# Shared UI constants / helpers
# ---------------------------------------------------------------------------

UI_BG = "#0b111a"
UI_SIDEBAR = "#101924"
UI_CARD = "#152130"
UI_BORDER = "#26384d"
UI_TEXT = "#edf3fa"
UI_MUTED = "#91a4bc"
UI_DIM = "#6b7f99"
UI_ACCENT = "#f4c95d"
UI_ACCENT_HOVER = "#ffdc84"
UI_ACCENT_FG = "#1b1408"
UI_TEAL = "#6ee7d0"
UI_BTN = "#1d2c3e"
UI_BTN_HOVER = "#283d56"
UI_BTN_BORDER = "#2b4058"
UI_ON_BG = "#1b4140"
UI_ON_BG_HOVER = "#235251"
UI_ON_BORDER = "#3f847c"

FONT_FAMILY = "Segoe UI" if sys.platform == "win32" else "TkDefaultFont"
FONT_MONO = "Consolas" if sys.platform == "win32" else "TkFixedFont"
F_TITLE = (FONT_FAMILY, 22, "bold")
F_KICKER = (FONT_FAMILY, 8, "bold")
F_SECTION = (FONT_FAMILY, 8, "bold")
F_BODY = (FONT_FAMILY, 10)
F_BOLD = (FONT_FAMILY, 10, "bold")
F_SMALL = (FONT_FAMILY, 9)
F_TINY = (FONT_FAMILY, 8)
F_BTN = (FONT_FAMILY, 9, "bold")
F_BADGE = (FONT_FAMILY, 8, "bold")
F_HUD = (FONT_FAMILY, 8, "bold")

DEFAULT_YAW = 25.0
DEFAULT_PITCH = 10.0
DEFAULT_ZOOM = 1.0
SPIN_SPEED = 26.0  # degrees per second
PRESET_VIEWS = {"front": (0.0, DEFAULT_PITCH, DEFAULT_ZOOM),
                "back": (180.0, DEFAULT_PITCH, DEFAULT_ZOOM)}


def _checkerboard(width: int, height: int, cell: int,
                  colour_a: tuple[int, int, int],
                  colour_b: tuple[int, int, int]) -> Image.Image:
    yy, xx = np.indices((height, width))
    mask = ((xx // cell + yy // cell) % 2) == 0
    arr = np.empty((height, width, 3), dtype=np.uint8)
    arr[mask] = colour_a
    arr[~mask] = colour_b
    return Image.fromarray(arr, "RGB").convert("RGBA")


def make_texture_preview(skin: Skin, scale: int = 3, cell: int = 8) -> Image.Image:
    """Flat 2D texture preview composited over a dark checkerboard."""
    width, height = skin.width * scale, skin.height * scale
    canvas = _checkerboard(width, height, cell, (24, 37, 53), (18, 29, 43))
    pixels = Image.fromarray(skin.original, "RGBA")
    pixels = pixels.resize((width, height), Image.Resampling.NEAREST)
    canvas.alpha_composite(pixels)
    return canvas.convert("RGB")


def make_app_icon(skin: Skin) -> Image.Image:
    """Small title-bar icon built from the skin's face."""
    tile = _checkerboard(64, 64, 8, (28, 42, 60), (21, 33, 49))
    face = Image.fromarray(skin.texture[8:16, 8:16, :], "RGBA")
    face = face.resize((52, 52), Image.Resampling.NEAREST)
    tile.alpha_composite(face, (6, 6))
    return tile.convert("RGB")


def _format_skin_meta(skin: Skin) -> str:
    if skin.legacy:
        return "64 × 32  ·  Legacy skin  ·  hat layer only"
    return "64 × 64  ·  Modern 1.8+ skin  ·  full overlay layers"


def _elide(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


class FlatButton(tk.Label if tk is not None else object):  # type: ignore[misc]
    """A flat, keyboard-focus-free button that looks consistent on every OS."""

    def __init__(self, master, text: str, command=None, *, kind: str = "secondary",
                 toggle: bool = False, active: bool = False,
                 font=None, padx: int = 12, pady: int = 7, **kwargs):
        super().__init__(master, text=text, font=font or F_BTN, padx=padx, pady=pady,
                         bd=0, highlightthickness=1, cursor="hand2", anchor="center",
                         **kwargs)
        self._command = command
        self._kind = kind
        self._toggle = toggle
        self._active = bool(active)
        self._hover = False
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self._apply_palette()

    def _palette(self) -> tuple[str, str, str]:
        if self._kind == "primary":
            bg = UI_ACCENT_HOVER if self._hover else UI_ACCENT
            return bg, UI_ACCENT_FG, bg
        if self._kind == "ghost":
            bg = UI_BTN_HOVER if self._hover else UI_CARD
            border = "#3b5573" if self._hover else UI_BORDER
            return bg, UI_TEXT, border
        if self._kind == "toggle":
            if self._active:
                bg = UI_ON_BG_HOVER if self._hover else UI_ON_BG
                return bg, UI_TEAL, UI_ON_BORDER
            bg = UI_BTN_HOVER if self._hover else UI_BTN
            border = "#3b5573" if self._hover else UI_BTN_BORDER
            return bg, "#c9d6e7", border
        bg = UI_BTN_HOVER if self._hover else UI_BTN
        border = "#3b5573" if self._hover else UI_BTN_BORDER
        return bg, UI_TEXT, border

    def _apply_palette(self) -> None:
        bg, fg, border = self._palette()
        self.configure(bg=bg, fg=fg, highlightbackground=border,
                       highlightcolor=border, activebackground=bg,
                       activeforeground=fg)

    def _on_enter(self, _event=None) -> None:
        self._hover = True
        self._apply_palette()

    def _on_leave(self, _event=None) -> None:
        self._hover = False
        self._apply_palette()

    def _on_click(self, _event=None) -> None:
        if self._command is not None:
            self._command()

    def set_active(self, active: bool, text: Optional[str] = None) -> None:
        self._active = bool(active)
        if text is not None:
            self.configure(text=text)
        self._apply_palette()

    def set_text(self, text: str) -> None:
        self.configure(text=text)


# ---------------------------------------------------------------------------
# Interactive Tkinter application
# ---------------------------------------------------------------------------

class SkinViewerApp:
    """Tkinter front-end around the software Renderer.

    To keep motion fluid, animated or dragged frames are rendered at 1x
    (supersample=1), which takes roughly 25-40 ms on a typical laptop CPU.
    As soon as the camera and pose have been still for a moment, the frame is
    re-rendered at 2x supersampling for a crisp, anti-aliased final image.
    """

    def __init__(self, root: "tk.Tk", skin: Skin, *, slim_override: Optional[bool] = None,
                 outer: bool = True, yaw: float = DEFAULT_YAW,
                 pitch: float = DEFAULT_PITCH, zoom: float = DEFAULT_ZOOM,
                 spin: bool = False, walk: bool = False):
        self.root = root
        self.skin: Optional[Skin] = None
        self._slim_override = slim_override
        self.outer = bool(outer)
        self.spin = bool(spin)
        self.walk = bool(walk)
        self.yaw = float(yaw)
        self.pitch = float(pitch)
        self.zoom = float(zoom)
        self.slim = False
        self.auto_slim = False
        self.arm_manual = False
        self.anim_time = 0.0

        self.dragging = False
        self._drag_last = (0, 0)
        self._view_w = 0
        self._view_h = 0
        self._needs_frame = True
        self._hq_rendered = False
        self._last_motion = time.perf_counter()
        self._last_resize = 0.0
        self._interacting_until = 0.0
        self._last_tick = time.perf_counter()
        self._tick_id: Optional[str] = None
        self._closing = False

        self._photo = None
        self._photo_size = (0, 0)
        self._preview_photo = None
        self._icon_photo = None
        self._renderers = {1: Renderer(supersample=1), 2: Renderer(supersample=2)}

        self._build_ui()
        self._bind_events()
        self._apply_skin(skin, initial=True)

        self.root.update_idletasks()
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w > 32 and h > 32:
            self._view_w, self._view_h = w, h

        self._last_tick = time.perf_counter()
        self._tick_id = self.root.after(30, self._tick)

    # -- construction --------------------------------------------------------
    def _build_ui(self) -> None:
        root = self.root
        root.configure(bg=UI_BG)
        root.title("Minecraft Skin Viewer")
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        win_w = max(1040, min(1220, screen_w - 80))
        win_h = max(700, min(890, screen_h - 90))
        pos_x = max(0, (screen_w - win_w) // 2)
        pos_y = max(0, (screen_h - win_h) // 2 - 20)
        root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        root.minsize(1000, 680)

        # Sidebar -----------------------------------------------------------
        self.sidebar = tk.Frame(root, bg=UI_SIDEBAR, width=340)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        tk.Frame(root, bg=UI_BORDER, width=1).pack(side="left", fill="y")

        # Stage (3D viewport) ------------------------------------------------
        self.stage = tk.Frame(root, bg=UI_BG)
        self.stage.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Label(self.stage, bg=UI_BG, bd=0, highlightthickness=0,
                               cursor="fleur")
        self.canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self.hud = tk.Label(
            self.stage,
            text="DRAG TO ORBIT   ·   SCROLL TO ZOOM   ·   R TO RESET",
            font=F_HUD, fg="#abc0da", bg="#162334", padx=13, pady=6,
            highlightthickness=1, highlightbackground="#2d4560", cursor="fleur")
        self.hud.place(relx=0.5, y=16, anchor="n")
        self.stage_badge = tk.Label(
            self.stage, text="LIVE 3D", font=F_HUD, fg="#0f1a17", bg=UI_TEAL,
            padx=9, pady=4)
        self.stage_badge.place(relx=1.0, x=-18, y=18, anchor="ne")

        # Sidebar body -------------------------------------------------------
        self.body = tk.Frame(self.sidebar, bg=UI_SIDEBAR)
        self.body.pack(fill="both", expand=True, padx=22, pady=(15, 11))

        # Footer shortcuts (packed first so it always sits at the bottom).
        footer = tk.Frame(self.body, bg=UI_SIDEBAR)
        footer.pack(side="bottom", fill="x")
        tk.Frame(footer, bg=UI_BORDER, height=1).pack(fill="x", pady=(0, 8))
        hint_row = tk.Frame(footer, bg=UI_SIDEBAR)
        hint_row.pack(fill="x")
        for key, action, gap in (("DRAG", "Rotate", 16), ("SCROLL", "Zoom", 0)):
            tk.Label(hint_row, text=key, font=(FONT_FAMILY, 8, "bold"), fg=UI_ACCENT,
                     bg=UI_SIDEBAR).pack(side="left")
            tk.Label(hint_row, text="  " + action, font=F_TINY, fg=UI_MUTED,
                     bg=UI_SIDEBAR).pack(side="left", padx=(0, gap))
        tk.Label(footer, text="R reset  ·  Space auto-rotate  ·  W walk",
                 font=F_TINY, fg=UI_DIM, bg=UI_SIDEBAR, anchor="w").pack(fill="x", pady=(6, 0))
        tk.Label(footer, text="H outer layer  ·  O open  ·  S save",
                 font=F_TINY, fg=UI_DIM, bg=UI_SIDEBAR, anchor="w").pack(fill="x", pady=(2, 0))

        # Header -------------------------------------------------------------
        tk.Label(self.body, text="MINECRAFT  ·  3D VIEWER", font=F_KICKER, fg=UI_ACCENT,
                 bg=UI_SIDEBAR, anchor="w").pack(fill="x")
        tk.Label(self.body, text="Skin Viewer", font=F_TITLE, fg=UI_TEXT,
                 bg=UI_SIDEBAR, anchor="w").pack(fill="x", pady=(0, 0))
        tk.Label(self.body, text="Parse a skin PNG and inspect it from every angle.",
                 font=F_SMALL, fg=UI_MUTED, bg=UI_SIDEBAR, anchor="w").pack(fill="x", pady=(1, 0))

        # File card ----------------------------------------------------------
        card = tk.Frame(self.body, bg=UI_CARD, highlightbackground=UI_BORDER,
                        highlightthickness=1)
        card.pack(fill="x", pady=(10, 11))
        card_in = tk.Frame(card, bg=UI_CARD)
        card_in.pack(fill="x", padx=11, pady=11)
        self.preview_label = tk.Label(card_in, bg=UI_CARD, bd=0, highlightthickness=0)
        self.preview_label.pack()
        self.filename_label = tk.Label(card_in, text="", font=F_BOLD, fg=UI_TEXT,
                                       bg=UI_CARD, anchor="w")
        self.filename_label.pack(fill="x", pady=(8, 0))
        self.meta_label = tk.Label(card_in, text="", font=F_SMALL, fg=UI_MUTED,
                                   bg=UI_CARD, anchor="w")
        self.meta_label.pack(fill="x", pady=(1, 8))
        file_buttons = tk.Frame(card_in, bg=UI_CARD)
        file_buttons.pack(fill="x")
        self.load_btn = FlatButton(file_buttons, "Load Skin...", self.open_skin,
                                   kind="primary", padx=8, pady=7)
        self.load_btn.pack(side="left", fill="x", expand=True)
        tk.Frame(file_buttons, bg=UI_CARD, width=8).pack(side="left")
        self.save_btn = FlatButton(file_buttons, "Save PNG...", self.save_snapshot,
                                   kind="secondary", padx=8, pady=7)
        self.save_btn.pack(side="left", fill="x", expand=True)

        # View section -------------------------------------------------------
        self._section_header("VIEW")
        view_row = tk.Frame(self.body, bg=UI_SIDEBAR)
        view_row.pack(fill="x", pady=(4, 6))
        self.spin_btn = FlatButton(view_row, "Auto-Rotate  ·  Off", self.toggle_spin,
                                   kind="toggle", active=self.spin, padx=6, pady=7)
        self.spin_btn.pack(side="left", fill="x", expand=True)
        tk.Frame(view_row, bg=UI_SIDEBAR, width=8).pack(side="left")
        self.walk_btn = FlatButton(view_row, "Walk  ·  Off", self.toggle_walk,
                                   kind="toggle", active=self.walk, padx=6, pady=7)
        self.walk_btn.pack(side="left", fill="x", expand=True)

        reset_row = tk.Frame(self.body, bg=UI_SIDEBAR)
        reset_row.pack(fill="x", pady=(0, 11))
        self.reset_btn = FlatButton(reset_row, "Reset View", self.reset_view,
                                    kind="secondary", padx=6, pady=6)
        self.reset_btn.pack(side="left", fill="x", expand=True)
        tk.Frame(reset_row, bg=UI_SIDEBAR, width=8).pack(side="left")
        self.front_btn = FlatButton(reset_row, "Front", lambda: self.set_view(*PRESET_VIEWS["front"]),
                                    kind="ghost", padx=8, pady=6)
        self.front_btn.pack(side="left")
        tk.Frame(reset_row, bg=UI_SIDEBAR, width=8).pack(side="left")
        self.back_btn = FlatButton(reset_row, "Back", lambda: self.set_view(*PRESET_VIEWS["back"]),
                                   kind="ghost", padx=8, pady=6)
        self.back_btn.pack(side="left")

        # Model section ------------------------------------------------------
        self.arm_hint = self._section_header("MODEL")
        arm_row = tk.Frame(self.body, bg=UI_SIDEBAR)
        arm_row.pack(fill="x", pady=(4, 6))
        self.classic_btn = FlatButton(arm_row, "Classic  ·  4 px",
                                      lambda: self.set_arm_model(False), kind="toggle",
                                      padx=6, pady=7)
        self.classic_btn.pack(side="left", fill="x", expand=True)
        tk.Frame(arm_row, bg=UI_SIDEBAR, width=8).pack(side="left")
        self.slim_btn = FlatButton(arm_row, "Slim  ·  3 px",
                                   lambda: self.set_arm_model(True), kind="toggle",
                                   padx=6, pady=7)
        self.slim_btn.pack(side="left", fill="x", expand=True)

        self.outer_btn = FlatButton(self.body, "Outer Layer  ·  On", self.toggle_outer,
                                    kind="toggle", active=self.outer, padx=8, pady=7)
        self.outer_btn.pack(fill="x")

        tk.Label(self.body, text="Overlay = hat, jacket, sleeves and pants. "
                                  "Slim arms are detected automatically from unused pixels.",
                 font=F_TINY, fg=UI_DIM, bg=UI_SIDEBAR, justify="left",
                 wraplength=290, anchor="w").pack(fill="x", pady=(8, 0))

    def _section_header(self, title: str, hint: str = "") -> tk.Label:
        header = tk.Frame(self.body, bg=UI_SIDEBAR)
        header.pack(fill="x")
        tk.Label(header, text=title, font=F_SECTION, fg=UI_MUTED,
                 bg=UI_SIDEBAR).pack(side="left")
        hint_label = tk.Label(header, text=hint, font=F_TINY, fg=UI_DIM,
                              bg=UI_SIDEBAR)
        hint_label.pack(side="right")
        return hint_label

    def _bind_events(self) -> None:
        self.canvas.bind("<Configure>", self._on_resize)
        for widget in (self.canvas, self.hud, self.stage_badge):
            widget.bind("<ButtonPress-1>", self._on_mouse_down)
            widget.bind("<B1-Motion>", self._on_mouse_drag)
            widget.bind("<ButtonRelease-1>", self._on_mouse_up)
        self.root.bind_all("<MouseWheel>", self._on_mouse_wheel)
        self.root.bind_all("<Button-4>", self._on_mouse_wheel)
        self.root.bind_all("<Button-5>", self._on_mouse_wheel)
        self.root.bind("<KeyPress>", self._on_key)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- state changes -------------------------------------------------------
    def _apply_skin(self, skin: Skin, initial: bool = False) -> None:
        first = self.skin is None
        self.skin = skin
        self.auto_slim = skin.inferred_slim
        if initial and self._slim_override is not None:
            self.slim = bool(self._slim_override)
            self.arm_manual = True
        else:
            self.slim = skin.inferred_slim
            self.arm_manual = False
        if not initial:
            self.yaw, self.pitch, self.zoom = DEFAULT_YAW, DEFAULT_PITCH, DEFAULT_ZOOM
            self.anim_time = 0.0
            self.dragging = False
            self._hq_rendered = False

        self._preview_photo = ImageTk.PhotoImage(make_texture_preview(skin))
        self.preview_label.configure(image=self._preview_photo)
        self.filename_label.configure(text=_elide(skin.name, 32))
        self.meta_label.configure(text=_format_skin_meta(skin))
        try:
            self._icon_photo = ImageTk.PhotoImage(make_app_icon(skin))
            self.root.iconphoto(True, self._icon_photo)
        except Exception:
            pass
        self.root.title(f"{skin.name} — Minecraft Skin Viewer")
        self._refresh_controls()
        self._after_change()
        if first:
            self._hq_rendered = False

    def _refresh_controls(self) -> None:
        self.spin_btn.set_active(self.spin, f"Auto-Rotate  ·  {'On' if self.spin else 'Off'}")
        self.walk_btn.set_active(self.walk, f"Walk  ·  {'On' if self.walk else 'Off'}")
        self.outer_btn.set_active(self.outer, f"Outer Layer  ·  {'On' if self.outer else 'Off'}")
        self.classic_btn.set_active(not self.slim)
        self.slim_btn.set_active(self.slim)
        if self.arm_manual:
            self.arm_hint.configure(text="manual override")
        else:
            self.arm_hint.configure(text="auto · " + ("slim" if self.auto_slim else "classic"))

    def _after_change(self) -> None:
        self._needs_frame = True
        self._hq_rendered = False
        self._last_motion = time.perf_counter()

    def toggle_spin(self) -> None:
        self.spin = not self.spin
        self._refresh_controls()
        self._after_change()

    def toggle_walk(self) -> None:
        self.walk = not self.walk
        self.anim_time = 0.0
        self._refresh_controls()
        self._after_change()

    def toggle_outer(self) -> None:
        self.outer = not self.outer
        self._refresh_controls()
        self._after_change()

    def set_arm_model(self, slim: bool) -> None:
        self.slim = bool(slim)
        self.arm_manual = True
        self._refresh_controls()
        self._after_change()

    def set_view(self, yaw: float, pitch: float, zoom: float) -> None:
        self.yaw, self.pitch, self.zoom = float(yaw), float(pitch), float(zoom)
        # Leave auto-rotation on if it was running; the new yaw is the start.
        self._after_change()

    def reset_view(self) -> None:
        self.set_view(DEFAULT_YAW, DEFAULT_PITCH, DEFAULT_ZOOM)

    def _nudge(self) -> None:
        """Keyboard camera nudge: stay in fast-render mode while keys repeat."""
        self._interacting_until = time.perf_counter() + 0.22
        self._after_change()

    # -- mouse / keyboard ----------------------------------------------------
    def _on_mouse_down(self, event) -> None:
        self.dragging = True
        self._drag_moved = False
        self._drag_last = (event.x_root, event.y_root)

    def _on_mouse_drag(self, event) -> None:
        if not self.dragging:
            return
        last_x, last_y = self._drag_last
        dx, dy = event.x_root - last_x, event.y_root - last_y
        self._drag_last = (event.x_root, event.y_root)
        if dx == 0 and dy == 0:
            return
        self._drag_moved = True
        self.yaw -= dx * 0.42
        self.pitch = max(MIN_PITCH, min(MAX_PITCH, self.pitch + dy * 0.32))
        self._after_change()

    def _on_mouse_up(self, _event) -> None:
        if not self.dragging:
            return
        self.dragging = False
        if getattr(self, "_drag_moved", False):
            # Ask for a crisp supersampled frame once motion has settled.
            self._last_motion = time.perf_counter()
            self._hq_rendered = False

    def _on_mouse_wheel(self, event) -> None:
        if getattr(event, "num", None) == 4:
            delta = 120
        elif getattr(event, "num", None) == 5:
            delta = -120
        else:
            delta = int(getattr(event, "delta", 0) or 0)
        if delta == 0:
            return
        factor = math.exp(delta * 0.0009)
        self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * factor))
        self._interacting_until = time.perf_counter() + 0.22
        self._after_change()

    def _on_key(self, event) -> Optional[str]:
        key = event.keysym
        if key.lower() == "r" or key == "Home":
            self.reset_view()
        elif key == "space":
            self.toggle_spin()
        elif key.lower() == "w":
            self.toggle_walk()
        elif key.lower() == "h":
            self.toggle_outer()
        elif key.lower() == "o":
            self.open_skin()
        elif key.lower() == "s":
            self.save_snapshot()
        elif key == "Left":
            self.yaw -= 6.0
            self._nudge()
        elif key == "Right":
            self.yaw += 6.0
            self._nudge()
        elif key == "Up":
            self.pitch = max(MIN_PITCH, min(MAX_PITCH, self.pitch + 3.0))
            self._nudge()
        elif key == "Down":
            self.pitch = max(MIN_PITCH, min(MAX_PITCH, self.pitch - 3.0))
            self._nudge()
        elif key in ("plus", "equal", "KP_Add"):
            self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom * 1.09))
            self._nudge()
        elif key in ("minus", "underscore", "KP_Subtract"):
            self.zoom = max(MIN_ZOOM, min(MAX_ZOOM, self.zoom / 1.09))
            self._nudge()
        elif key in ("Escape",):
            self.reset_view()
        else:
            return None
        return "break"

    def _on_resize(self, event) -> None:
        width, height = int(event.width), int(event.height)
        if width < 32 or height < 32:
            return
        if width == self._view_w and height == self._view_h:
            return
        self._view_w, self._view_h = width, height
        self._photo = None
        self._photo_size = (0, 0)
        self._last_resize = time.perf_counter()
        self._needs_frame = True
        self._hq_rendered = False

    # -- frame loop ----------------------------------------------------------
    def _render_frame(self, fast: bool) -> None:
        if self.skin is None:
            return
        w, h = self._view_w, self._view_h
        if w < 32 or h < 32:
            w = max(320, self.stage.winfo_width())
            h = max(320, self.stage.winfo_height())
            self._view_w, self._view_h = w, h
        renderer = self._renderers[1 if fast else 2]
        image = renderer.render(
            self.skin, width=w, height=h, yaw=self.yaw, pitch=self.pitch,
            zoom=self.zoom, slim=self.slim, show_outer=self.outer,
            time_s=self.anim_time if self.walk else 0.0, walking=self.walk)
        if self._photo is None or self._photo_size != (w, h):
            self._photo = ImageTk.PhotoImage(image=image)
            self._photo_size = (w, h)
            self.canvas.configure(image=self._photo)
        else:
            self._photo.paste(image)
        self._hq_rendered = not fast
        self._update_badge(fast)

    def _update_badge(self, fast: bool) -> None:
        if fast:
            self.stage_badge.configure(text="LIVE 3D", bg=UI_ACCENT, fg=UI_ACCENT_FG)
        else:
            self.stage_badge.configure(text="HI-RES", bg="#1b4140", fg=UI_TEAL)

    def _tick(self) -> None:
        if self._closing:
            return
        now = time.perf_counter()
        dt = min(0.1, max(0.0, now - self._last_tick))
        self._last_tick = now

        if self.spin and not self.dragging:
            self.yaw = (self.yaw + SPIN_SPEED * dt) % 360.0
            self._needs_frame = True
            self._last_motion = now
        if self.walk:
            self.anim_time += dt
            self._needs_frame = True
            self._last_motion = now

        animating = self.spin or self.walk
        fast = (self.dragging or animating or now < self._interacting_until
                or now - self._last_resize < 0.18)

        if self._needs_frame:
            self._render_frame(fast=fast)
            self._needs_frame = False
        elif (not fast and not self._hq_rendered and
              now - max(self._last_motion, self._last_resize) >= 0.11):
            self._render_frame(fast=False)

        delay = 4 if (self.dragging or animating) else (10 if self._needs_frame else 55)
        try:
            self._tick_id = self.root.after(delay, self._tick)
        except Exception:
            self._tick_id = None

    # -- file actions --------------------------------------------------------
    def open_skin(self) -> None:
        if self.skin is not None and self.skin.path:
            initial_dir = str(Path(self.skin.path).resolve().parent)
        else:
            initial_dir = str(Path.cwd())
        path = filedialog.askopenfilename(
            parent=self.root, title="Open Minecraft skin",
            initialdir=initial_dir,
            filetypes=[("Minecraft skin PNG", "*.png"), ("All files", "*.*")])
        if not path:
            return
        try:
            new_skin = load_skin(path)
        except SkinError as exc:
            messagebox.showerror(parent=self.root, title="Could not load skin", message=str(exc))
            return
        self._apply_skin(new_skin)
        self._last_tick = time.perf_counter()

    def save_snapshot(self) -> None:
        if self.skin is None:
            return
        stem = Path(self.skin.path).stem if self.skin.path else "minecraft_skin"
        path = filedialog.asksaveasfilename(
            parent=self.root, title="Save 3D snapshot",
            defaultextension=".png", initialfile=f"{stem}_3d.png",
            filetypes=[("PNG image", "*.png")])
        if not path:
            return
        view_w = max(320, self._view_w)
        view_h = max(320, self._view_h)
        scale = 1400.0 / max(view_w, view_h)
        snap_w = max(600, int(round(view_w * scale)))
        snap_h = max(600, int(round(view_h * scale)))
        try:
            renderer = Renderer(supersample=2)
            image = renderer.render(
                self.skin, width=snap_w, height=snap_h, yaw=self.yaw,
                pitch=self.pitch, zoom=self.zoom, slim=self.slim,
                show_outer=self.outer, time_s=self.anim_time, walking=self.walk)
            image.save(path, "PNG")
        except Exception as exc:
            messagebox.showerror(parent=self.root, title="Could not save snapshot",
                                 message=f"Could not save the image:\n{exc}")
            return
        messagebox.showinfo(parent=self.root, title="Snapshot saved",
                            message=f"Saved a {snap_w} × {snap_h} image to:\n{path}")

    def _on_close(self) -> None:
        self._closing = True
        if self._tick_id is not None:
            try:
                self.root.after_cancel(self._tick_id)
            except Exception:
                pass
            self._tick_id = None
        self.root.destroy()


# ---------------------------------------------------------------------------
# Command line interface
# ---------------------------------------------------------------------------

__version__ = "1.0.0"

DESCRIPTION = """\
Minecraft Skin Viewer - parse a Java Edition skin PNG and view it as an
interactive 3D player model.  Loads 64x64 (modern) and 64x32 (legacy) skins,
including slim arms, outer overlay layers and transparent cut-outs.
"""

EPILOG = """\
examples:
  python minecraft_skin_viewer.py                       open the GUI (auto-loads a bundled sample)
  python minecraft_skin_viewer.py KingSkin1.png         open a specific skin in the GUI
  python minecraft_skin_viewer.py oldSteveSkin.png --walk --spin
  python minecraft_skin_viewer.py KingSkin1.png --render king_3d.png --size 900x960
  python minecraft_skin_viewer.py oldSteveSkin.png --render back.png --yaw 180 --walk

GUI controls:
  Drag             orbit the camera          Scroll / +/-   zoom
  R / Home         reset view                Space          auto-rotate
  W                walk animation            H              toggle outer layer
  O                open another skin         S              save a PNG snapshot
  Arrow keys       nudge yaw / pitch         Esc            reset view
"""


def _parse_size(text: str) -> tuple[int, int]:
    """Parse a 'WIDTHxHEIGHT' string, e.g. '900x960'."""
    cleaned = text.lower().replace("×", "x").strip()
    for sep in ("x", ",", "*"):
        if sep in cleaned:
            left, _, right = cleaned.partition(sep)
            try:
                w, h = int(left.strip()), int(right.strip())
            except ValueError:
                break
            if 64 <= w <= 8192 and 64 <= h <= 8192:
                return w, h
            break
    raise argparse.ArgumentTypeError(
        f"invalid size {text!r}; expected WIDTHxHEIGHT between 64 and 8192, e.g. 900x960")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="minecraft_skin_viewer.py",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("skin", nargs="?",
                        help="path to a 64x64 or 64x32 Minecraft skin PNG "
                             "(optional; the GUI asks for a file if omitted)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    out = parser.add_argument_group("offscreen rendering")
    out.add_argument("--render", metavar="OUTPUT.png",
                     help="render one frame to a PNG file and exit without opening a window")
    out.add_argument("--size", metavar="WxH", type=_parse_size, default=(900, 980),
                     help="output image size for --render, e.g. 900x980 (default: 900x980)")
    out.add_argument("--supersample", type=int, choices=(1, 2, 3, 4), default=2,
                     help="anti-aliasing samples per axis for --render (default: 2)")

    cam = parser.add_argument_group("camera and pose")
    cam.add_argument("--yaw", type=float, default=DEFAULT_YAW,
                     help="horizontal orbit angle in degrees; 0 = front, 180 = back "
                          "(default: %(default)s)")
    cam.add_argument("--pitch", type=float, default=DEFAULT_PITCH,
                     help="vertical orbit angle in degrees, negative looks up "
                          "(default: %(default)s)")
    cam.add_argument("--zoom", type=float, default=DEFAULT_ZOOM,
                     help=f"zoom factor between {MIN_ZOOM} and {MAX_ZOOM} (default: %(default)s)")
    pose = cam.add_mutually_exclusive_group()
    pose.add_argument("--walk", action="store_true",
                      help="use the walking pose; in the GUI also start the walk animation")
    pose.add_argument("--stand", dest="walk", action="store_false",
                      help="use the neutral standing pose")
    cam.add_argument("--time", type=float, default=None, metavar="SECONDS",
                     help="animation time for --walk (default: mid-stride snapshot; "
                          "the GUI starts at 0)")
    cam.set_defaults(walk=False)

    model = parser.add_argument_group("model")
    arms = model.add_mutually_exclusive_group()
    arms.add_argument("--slim", dest="slim", action="store_const", const=True, default=None,
                      help="force slim (3 px) arms, e.g. for Alex-style skins")
    arms.add_argument("--classic", dest="slim", action="store_const", const=False,
                      help="force classic (4 px) arms")
    model.add_argument("--no-outer", dest="outer", action="store_false", default=True,
                       help="hide the outer overlay layer (hat, jacket, sleeves, pants)")
    model.add_argument("--no-auto-slim", dest="auto_slim", action="store_false", default=True,
                       help="do not auto-detect slim arms; default to classic unless forced")

    ui = parser.add_argument_group("GUI startup")
    ui.add_argument("--spin", action="store_true",
                    help="start the GUI with auto-rotation enabled")
    return parser


def _find_default_skin() -> Optional[Path]:
    """Locate a sample skin next to the script or in the working directory."""
    script_dir = Path(__file__).resolve().parent
    for folder in (Path.cwd(), script_dir):
        for name in ("oldSteveSkin.png", "KingSkin1.png"):
            candidate = folder / name
            if candidate.is_file():
                return candidate
    return None


def _sanitise_cli_numbers(args: argparse.Namespace) -> None:
    args.yaw = args.yaw % 360.0
    args.pitch = max(MIN_PITCH, min(MAX_PITCH, args.pitch))
    args.zoom = max(MIN_ZOOM, min(MAX_ZOOM, args.zoom))


def _run_render(args: argparse.Namespace, skin: Skin) -> int:
    """Handle --render: produce one high-quality PNG without a window."""
    width, height = args.size
    slim = (bool(args.slim) if args.slim is not None
            else (skin.inferred_slim if args.auto_slim else False))
    if args.walk:
        time_s = WALK_SNAPSHOT_TIME if args.time is None else args.time
    else:
        time_s = 0.0 if args.time is None else args.time

    started = time.perf_counter()
    renderer = Renderer(supersample=args.supersample)
    image = renderer.render(
        skin, width=width, height=height, yaw=args.yaw, pitch=args.pitch,
        zoom=args.zoom, slim=slim, show_outer=args.outer, time_s=time_s,
        walking=bool(args.walk))
    elapsed = time.perf_counter() - started

    output = Path(args.render)
    try:
        if output.parent and not output.parent.exists():
            output.parent.mkdir(parents=True, exist_ok=True)
        image.save(output, "PNG")
    except Exception as exc:
        print(f"error: could not write {output}: {exc}", file=sys.stderr)
        return 1

    arm_label = "slim (3 px)" if slim else "classic (4 px)"
    if args.slim is None and args.auto_slim:
        arm_label += " [auto]" if skin.inferred_slim else " [default]"
    pose_label = f"walking, t={time_s:.2f}s" if args.walk else "standing"
    print(f"Loaded {skin.name}: {skin.width}x{skin.height} "
          f"{'legacy' if skin.legacy else 'modern'} skin")
    print(f"Rendered {width}x{height} (supersample {args.supersample}x) in {elapsed * 1000:.0f} ms")
    print(f"  arms: {arm_label} | outer layer: {'on' if args.outer else 'off'} | pose: {pose_label}")
    print(f"  camera: yaw {args.yaw:.1f} deg, pitch {args.pitch:.1f} deg, zoom {args.zoom:.2f}")
    print(f"Saved {output.resolve()}")
    return 0


def _pick_skin_with_dialog() -> Optional[Path]:
    """Ask for a skin file with a Tk dialog when no path was given."""
    if tk is None or filedialog is None:
        return None
    probe = tk.Tk()
    probe.withdraw()
    try:
        path = filedialog.askopenfilename(
            parent=probe, title="Open Minecraft skin",
            initialdir=str(Path.cwd()),
            filetypes=[("Minecraft skin PNG", "*.png"), ("All files", "*.*")])
    finally:
        probe.destroy()
    return Path(path) if path else None


def _enable_dpi_awareness() -> None:
    """Ask Windows for crisp (non-blurred) Tk text on high-DPI screens."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # system DPI aware
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _run_gui(args: argparse.Namespace, skin: Skin) -> int:
    if tk is None or ImageTk is None:
        print("error: Tkinter is not available in this Python installation.\n"
              "       Use --render OUTPUT.png for offscreen rendering instead.",
              file=sys.stderr)
        return 2

    if args.slim is None and not args.auto_slim:
        skin = replace(skin, inferred_slim=False)

    _enable_dpi_awareness()
    root = tk.Tk()
    app = SkinViewerApp(
        root, skin,
        slim_override=args.slim,
        outer=args.outer,
        yaw=args.yaw, pitch=args.pitch, zoom=args.zoom,
        spin=args.spin, walk=args.walk,
    )
    # Expose the application object on the root so tests and embedding code
    # can drive the viewer programmatically (root.skin_viewer.yaw, ...).
    root.skin_viewer = app  # type: ignore[attr-defined]

    try:
        root.mainloop()
    except KeyboardInterrupt:
        app._on_close()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    _sanitise_cli_numbers(args)

    if args.skin:
        skin_path: Optional[Path] = Path(args.skin)
    else:
        skin_path = _find_default_skin()
        if skin_path is None:
            if not args.render:
                # No sample next to the script: let the user pick a file.
                if tk is None or filedialog is None:
                    parser.error("no skin given and Tkinter is not available; "
                                 "pass a skin path or use --render")
                skin_path = _pick_skin_with_dialog()
                if skin_path is None:
                    print("No skin selected. Nothing to display.")
                    return 0
            else:
                parser.error("no skin given; pass a path to a 64x64 or 64x32 skin PNG")

    try:
        skin = load_skin(skin_path)
    except SkinError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.render:
        return _run_render(args, skin)
    return _run_gui(args, skin)


if __name__ == "__main__":
    raise SystemExit(main())
