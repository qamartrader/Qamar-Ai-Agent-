"""Supersampled 3D Liquid Glass PNG/PhotoImage sprite renderer using pure NumPy + zlib (zero external deps)."""

from __future__ import annotations

import base64
from pathlib import Path
import struct
import tkinter as tk
from typing import Any
import zlib

import numpy as np


def _rgba_to_photoimage(rgba: np.ndarray, *, master: Any = None) -> tk.PhotoImage:
    """Encodes an (H, W, 4) uint8 RGBA array into a base64 PNG PhotoImage bound cleanly to master."""
    h, w, _ = rgba.shape
    raw = np.empty((h, 1 + w * 4), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgba.reshape(h, w * 4)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw.tobytes(), level=1)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")
    kw: dict[str, Any] = {"data": base64.b64encode(png_bytes).decode("ascii"), "format": "png"}
    if master is not None:
        kw["master"] = master
    return tk.PhotoImage(**kw)


def _finalize_canvas(canvas: np.ndarray, *, master: Any = None) -> tk.PhotoImage:
    out = np.empty_like(canvas)
    out[..., :3] = np.clip(canvas[..., :3], 0.0, 255.0)
    out[..., 3] = np.clip(canvas[..., 3] * 255.0, 0.0, 255.0)
    return _rgba_to_photoimage(out.astype(np.uint8), master=master)


def _rounded_rect_sdf(h: int, w: int, x1: float, y1: float, x2: float, y2: float, r: float) -> np.ndarray:
    """Signed distance field (negative inside, positive outside) for an anti-aliased rounded rectangle."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx = (x1 + x2) * 0.5
    cy = (y1 + y2) * 0.5
    hx = max(1.0, (x2 - x1) * 0.5 - r)
    hy = max(1.0, (y2 - y1) * 0.5 - r)
    qx = np.maximum(np.abs(xx - cx) - hx, 0.0)
    qy = np.maximum(np.abs(yy - cy) - hy, 0.0)
    outside = np.hypot(qx, qy)
    dx = np.abs(xx - cx) - hx
    dy = np.abs(yy - cy) - hy
    inside = np.minimum(np.maximum(dx, dy), 0.0)
    return outside + inside - r


def _composite_over(dst: np.ndarray, src_rgb: tuple[float, float, float] | np.ndarray, alpha: np.ndarray) -> np.ndarray:
    a = np.clip(alpha, 0.0, 1.0)[..., None]
    if isinstance(src_rgb, tuple):
        src = np.array(src_rgb, dtype=np.float32).reshape(1, 1, 3)
    else:
        src = src_rgb
    dst[..., :3] = src * a + dst[..., :3] * (1.0 - a)
    dst[..., 3] = np.clip(a[..., 0] + dst[..., 3] * (1.0 - a[..., 0]), 0.0, 1.0)
    return dst


def make_backdrop_image(w: int, h: int, *, master: Any = None) -> tk.PhotoImage:
    """Deep obsidian-black glass backing with crisp sapphire ambient refraction behind cards."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn = yy / max(1, h - 1)
    xn = xx / max(1, w - 1)

    base_r = 2.0 + 7.0 * np.exp(-((xn - 0.5) ** 2 / 0.30 + (yn - 0.28) ** 2 / 0.22))
    base_g = 4.0 + 16.0 * np.exp(-((xn - 0.5) ** 2 / 0.30 + (yn - 0.28) ** 2 / 0.22))
    base_b = 10.0 + 38.0 * np.exp(-((xn - 0.5) ** 2 / 0.30 + (yn - 0.28) ** 2 / 0.22))

    diag = np.exp(-((0.72 * xn + 0.48 * yn - 0.60) ** 2) / 0.012)
    base_r += 9.0 * diag
    base_g += 22.0 * diag
    base_b += 48.0 * diag

    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0] = np.clip(base_r, 0, 255).astype(np.uint8)
    rgba[..., 1] = np.clip(base_g, 0, 255).astype(np.uint8)
    rgba[..., 2] = np.clip(base_b, 0, 255).astype(np.uint8)
    rgba[..., 3] = 255
    return _rgba_to_photoimage(rgba, master=master)


def make_glass_card_image(w: int, h: int, *, radius: float = 22.0, master: Any = None) -> tk.PhotoImage:
    """High-craft 3D Liquid Glass card: deep translucent sapphire rim, inner light, specular dome & crystal streaks."""
    pad = 5.0
    sdf = _rounded_rect_sdf(h, w, pad, pad, w - 1 - pad, h - 1 - pad, radius)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / max(1, w - 1)
    yn = yy / max(1, h - 1)

    canvas = np.zeros((h, w, 4), dtype=np.float32)

    # Soft dark elevation shadow + luminous sapphire-ice rim glow
    shadow_sdf = _rounded_rect_sdf(h, w, pad, pad + 2.5, w - 1 - pad, h - 1 - pad + 2.5, radius)
    drop_shadow = np.exp(-np.maximum(shadow_sdf, 0.0) / 3.0) * (shadow_sdf > -1.0) * 0.45
    _composite_over(canvas, (2.0, 6.0, 18.0), drop_shadow)

    halo = np.exp(-np.maximum(sdf, 0.0) / 2.2) * (sdf > -0.8) * 0.55
    _composite_over(canvas, (155.0, 212.0, 255.0), halo)

    inside = np.clip(0.5 - sdf, 0.0, 1.0)

    # Thick sculptural inner-edge sapphire blue shading -> translucent luminous crystal interior
    edge_depth = np.clip(-sdf / 22.0, 0.0, 1.0)
    fill_r = 178.0 + 68.0 * (edge_depth ** 0.72) + 8.0 * (1.0 - yn)
    fill_g = 210.0 + 40.0 * (edge_depth ** 0.72) + 8.0 * (1.0 - yn)
    fill_b = 248.0 + 7.0 * (edge_depth ** 0.72)
    fill_rgb = np.stack([fill_r, fill_g, fill_b], axis=-1)

    # Crisscross crystal light-beam reflections across frosted glass
    flare1 = np.exp(-(((xn * 1.18 - yn * 0.85) - 0.14) ** 2) / 0.0085)
    flare2 = np.exp(-(((xn * 0.88 + yn * 1.04) - 0.94) ** 2) / 0.0065)
    flare3 = np.exp(-(((xn * 1.08 - yn * 0.68) - 0.52) ** 2) / 0.0032)
    flares = np.clip(0.38 * flare1 + 0.30 * flare2 + 0.34 * flare3, 0.0, 0.72)[..., None]
    fill_rgb = fill_rgb * (1.0 - flares) + 255.0 * flares

    # Upper glossy dome highlight & lower inner caustic light
    top_sheen = (np.clip(1.0 - yn / 0.34, 0.0, 1.0) ** 2.1) * 0.42
    bot_glow = np.exp(-((yn - 0.92) ** 2) / 0.012) * 0.22
    glow_mix = np.clip(top_sheen + bot_glow, 0.0, 0.6)[..., None]
    fill_rgb = fill_rgb * (1.0 - glow_mix) + 255.0 * glow_mix

    _composite_over(canvas, fill_rgb, inside * 0.92)

    # Razor-sharp double glass rim: pure white specular edge + inner sapphire reflection bevel
    rim_band = np.exp(-((sdf + 0.9) ** 2) / 1.1) * inside
    corner_shine = np.clip(1.3 - yn * 0.9 + 0.45 * np.abs(xn - 0.5), 0.45, 1.0)
    _composite_over(canvas, (255.0, 255.0, 255.0), rim_band * corner_shine * 0.98)
    inner_bevel = np.exp(-((sdf + 3.0) ** 2) / 2.2) * inside * 0.48
    _composite_over(canvas, (150.0, 206.0, 255.0), inner_bevel)

    return _finalize_canvas(canvas, master=master)


def make_glass_row_image(
    w: int,
    h: int,
    *,
    radius: float = 13.0,
    variant: str = "ice",
    master: Any = None,
) -> tk.PhotoImage:
    """Inner translucent liquid-glass capsule row: 'gold', 'ice', 'hover', or 'alert'."""
    pad = 1.5
    sdf = _rounded_rect_sdf(h, w, pad, pad, w - 1 - pad, h - 1 - pad, radius)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / max(1, w - 1)
    yn = yy / max(1, h - 1)
    inside = np.clip(0.5 - sdf, 0.0, 1.0)
    canvas = np.zeros((h, w, 4), dtype=np.float32)

    if variant == "gold":
        glow_l = np.exp(-((xn - 0.12) ** 2) / 0.15)
        glow_r = np.exp(-((xn - 0.90) ** 2) / 0.10)
        fill_r = np.full_like(yn, 255.0)
        fill_g = 228.0 + 20.0 * (1.0 - glow_l) - 18.0 * yn
        fill_b = 152.0 + 62.0 * (1.0 - np.maximum(glow_l, glow_r)) - 18.0 * yn
        rgb = np.stack([fill_r, fill_g, fill_b], axis=-1)
        flare = np.exp(-(((xn * 1.4 - yn * 0.5) - 0.62) ** 2) / 0.014)[..., None] * 0.50
        rgb = rgb * (1.0 - flare) + 255.0 * flare
        _composite_over(canvas, rgb, inside * 0.95)
        rim = np.exp(-((sdf + 0.9) ** 2) / 1.0) * inside
        _composite_over(canvas, (251.0, 191.0, 36.0), rim * 0.96)
        top_edge = np.exp(-((sdf + 1.3) ** 2) / 1.1) * inside * np.clip(1.0 - yn * 1.5, 0.0, 1.0)
        _composite_over(canvas, (255.0, 255.0, 255.0), top_edge * 0.92)
    elif variant == "alert":
        fill_r = np.full_like(yn, 254.0)
        fill_g = 216.0 + 18.0 * (1.0 - yn)
        fill_b = 218.0 + 18.0 * (1.0 - yn)
        rgb = np.stack([fill_r, fill_g, fill_b], axis=-1)
        _composite_over(canvas, rgb, inside * 0.94)
        rim = np.exp(-((sdf + 0.9) ** 2) / 1.1) * inside
        _composite_over(canvas, (239.0, 68.0, 68.0), rim * 0.95)
    elif variant == "hover":
        fill_r = 234.0 + 16.0 * (1.0 - yn)
        fill_g = 244.0 + 10.0 * (1.0 - yn)
        fill_b = np.full_like(yn, 255.0)
        rgb = np.stack([fill_r, fill_g, fill_b], axis=-1)
        _composite_over(canvas, rgb, inside * 0.92)
        rim = np.exp(-((sdf + 0.9) ** 2) / 1.1) * inside
        _composite_over(canvas, (96.0, 165.0, 250.0), rim * 0.95)
    else:
        fill_r = 212.0 + 28.0 * (1.0 - yn)
        fill_g = 230.0 + 20.0 * (1.0 - yn)
        fill_b = np.full_like(yn, 254.0)
        rgb = np.stack([fill_r, fill_g, fill_b], axis=-1)
        flare = np.exp(-(((xn * 1.3 - yn * 0.5) - 0.48) ** 2) / 0.015)[..., None] * 0.35
        rgb = rgb * (1.0 - flare) + 255.0 * flare
        _composite_over(canvas, rgb, inside * 0.86)
        rim = np.exp(-((sdf + 0.9) ** 2) / 1.1) * inside
        _composite_over(canvas, (255.0, 255.0, 255.0), rim * np.clip(1.15 - yn * 0.75, 0.35, 0.98))

    return _finalize_canvas(canvas, master=master)


def make_gel_button_image(
    w: int,
    h: int,
    *,
    theme: str = "green",
    hover: bool = False,
    pressed: bool = False,
    master: Any = None,
) -> tk.PhotoImage:
    """3D gel/glass capsule with jewel gradient, glossy upper dome crescent, glowing rim & tactile press."""
    pad = 3.5 if pressed else 3.0
    y_shift = 1.2 if pressed else 0.0
    radius = (h - 2 * pad) * 0.5
    sdf = _rounded_rect_sdf(h, w, pad, pad + y_shift, w - 1 - pad, h - 1 - pad + y_shift * 0.3, radius)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / max(1, w - 1)
    yn = yy / max(1, h - 1)
    inside = np.clip(0.5 - sdf, 0.0, 1.0)
    canvas = np.zeros((h, w, 4), dtype=np.float32)

    palettes = {
        "green": ((4, 96, 36), (34, 218, 94), (175, 255, 205), (34, 197, 94)),
        "green_soft": ((195, 246, 216), (232, 253, 240), (74, 222, 128), (34, 197, 94)),
        "red": ((118, 8, 20), (236, 28, 44), (255, 168, 178), (239, 68, 68)),
        "aqua": ((118, 188, 248), (212, 240, 255), (255, 255, 255), (96, 165, 250)),
        "chat_off": ((168, 224, 242), (230, 249, 255), (255, 255, 255), (56, 189, 248)),
        "chat_on": ((150, 242, 190), (222, 253, 234), (134, 239, 172), (34, 197, 94)),
        "mic_off": ((152, 192, 235), (222, 238, 254), (255, 255, 255), (96, 165, 250)),
        "mic_on": ((12, 152, 62), (48, 228, 108), (187, 247, 208), (34, 197, 94)),
    }
    dark_c, bright_c, rim_c, halo_c = palettes.get(theme, palettes["aqua"])

    halo_strength = 0.28 if pressed else (0.58 if hover else 0.40)
    halo = np.exp(-np.maximum(sdf, 0.0) / 2.2) * (sdf > -0.8) * halo_strength
    _composite_over(canvas, halo_c, halo)

    center_bloom = np.exp(-((xn - 0.5) ** 2 / 0.25 + (yn - 0.56) ** 2 / 0.32))
    edge_factor = np.clip(-sdf / (h * 0.42), 0.0, 1.0)
    delta = -0.10 if pressed else (0.14 if hover else 0.0)
    mix = np.clip(0.38 * center_bloom + 0.62 * edge_factor + delta, 0.0, 1.0)[..., None]
    core_rgb = (
        np.array(dark_c, dtype=np.float32).reshape(1, 1, 3) * (1.0 - mix)
        + np.array(bright_c, dtype=np.float32).reshape(1, 1, 3) * mix
    )

    diag = np.exp(-(((xn * 1.4 - yn * 0.6) - 0.28) ** 2) / 0.014)[..., None] * 0.25
    core_rgb = core_rgb * (1.0 - diag) + 255.0 * diag

    gloss_lim = 0.42 if pressed else 0.48
    gloss_mask = (np.clip((gloss_lim - yn) / 0.40, 0.0, 1.0) ** 1.6)
    gloss_x = np.exp(-((xn - 0.5) ** 2) / 0.44)
    gloss = (gloss_mask * gloss_x * (0.44 if pressed else 0.66))[..., None]
    core_rgb = core_rgb * (1.0 - gloss) + 255.0 * gloss

    bottom_caustic = (np.exp(-((yn - 0.87) ** 2) / 0.009) * inside * 0.26)[..., None]
    core_rgb = core_rgb * (1.0 - bottom_caustic) + np.array(rim_c, dtype=np.float32) * bottom_caustic

    _composite_over(canvas, core_rgb, inside * 0.97)

    rim_band = np.exp(-((sdf + 0.9) ** 2) / 1.0) * inside
    top_spec = np.clip(1.18 - yn * 0.92, 0.35, 1.0)
    _composite_over(canvas, rim_c, rim_band * 0.96)
    _composite_over(canvas, (255.0, 255.0, 255.0), rim_band * top_spec * 0.80)

    return _finalize_canvas(canvas, master=master)


def make_radio_orb_image(size: int = 24, *, selected: bool = True, master: Any = None) -> tk.PhotoImage:
    """3D amber-gold glowing sphere (selected) or frosted sapphire-rimmed crystal orb."""
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    c = (size - 1) * 0.5
    r = size * 0.41
    dist = np.hypot(xx - c, yy - c)
    sdf = dist - r
    inside = np.clip(0.5 - sdf, 0.0, 1.0)
    canvas = np.zeros((size, size, 4), dtype=np.float32)

    nx = (xx - c) / max(1.0, r)
    ny = (yy - c) / max(1.0, r)

    if selected:
        halo = np.exp(-np.maximum(sdf, 0.0) / 1.6) * (sdf > -0.5) * 0.62
        _composite_over(canvas, (251, 191, 36), halo)
        spec_dist = np.hypot(nx + 0.30, ny + 0.32)
        radial = np.clip(1.0 - dist / r, 0.0, 1.0)
        rgb = np.stack(
            list(
                np.broadcast_arrays(
                    220.0 + 35.0 * radial,
                    108.0 + 118.0 * radial,
                    10.0 + 96.0 * np.clip(1.0 - spec_dist, 0.0, 1.0),
                )
            ),
            axis=-1,
        )
        glint = np.exp(-(spec_dist**2) / 0.12)[..., None] * 0.88
        rgb = rgb * (1.0 - glint) + 255.0 * glint
        _composite_over(canvas, rgb, inside)
        rim = np.exp(-((sdf + 0.8) ** 2) / 0.9) * inside * 0.90
        _composite_over(canvas, (255, 245, 200), rim)
    else:
        rgb = np.stack(
            [
                192.0 + 58.0 * np.clip(-ny, 0.0, 1.0),
                216.0 + 38.0 * np.clip(-ny, 0.0, 1.0),
                250.0 * np.ones_like(nx),
            ],
            axis=-1,
        )
        _composite_over(canvas, rgb, inside * 0.88)
        rim = np.exp(-((sdf + 1.0) ** 2) / 1.1) * inside * 0.95
        _composite_over(canvas, (52, 110, 215), rim)
        glint = np.exp(-((nx + 0.32) ** 2 + (ny + 0.34) ** 2) / 0.13) * inside * 0.88
        _composite_over(canvas, (255, 255, 255), glint)

    return _finalize_canvas(canvas, master=master)


def make_switch_track_image(w: int = 50, h: int = 24, *, on: bool = True, master: Any = None) -> tk.PhotoImage:
    pad = 1.5
    radius = (h - 2 * pad) * 0.5
    sdf = _rounded_rect_sdf(h, w, pad, pad, w - 1 - pad, h - 1 - pad, radius)
    yy, _xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn = yy / max(1, h - 1)
    inside = np.clip(0.5 - sdf, 0.0, 1.0)
    canvas = np.zeros((h, w, 4), dtype=np.float32)

    if on:
        rgb = np.stack(
            [
                12.0 + 32.0 * yn,
                144.0 + 64.0 * yn,
                54.0 + 34.0 * yn,
            ],
            axis=-1,
        )
        _composite_over(canvas, rgb, inside)
        rim = np.exp(-((sdf + 0.9) ** 2) / 1.0) * inside * 0.85
        _composite_over(canvas, (134, 239, 172), rim)
    else:
        rgb = np.stack(
            [
                142.0 + 50.0 * yn,
                164.0 + 46.0 * yn,
                192.0 + 40.0 * yn,
            ],
            axis=-1,
        )
        _composite_over(canvas, rgb, inside)
        rim = np.exp(-((sdf + 0.9) ** 2) / 1.0) * inside * 0.80
        _composite_over(canvas, (226, 238, 252), rim)

    return _finalize_canvas(canvas, master=master)


def make_switch_knob_image(size: int = 20, *, master: Any = None) -> tk.PhotoImage:
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    c = (size - 1) * 0.5
    r = size * 0.42
    dist = np.hypot(xx - c, yy - c)
    sdf = dist - r
    inside = np.clip(0.5 - sdf, 0.0, 1.0)
    canvas = np.zeros((size, size, 4), dtype=np.float32)

    shadow = np.exp(-np.maximum(dist - r * 0.95, 0.0) / 1.4) * 0.38
    _composite_over(canvas, (15, 23, 42), shadow)
    shade = np.clip(1.0 - (yy / size) * 0.20, 0.78, 1.0)
    rgb = np.stack([252.0 * shade, 254.0 * shade, 255.0 * np.ones_like(shade)], axis=-1)
    _composite_over(canvas, rgb, inside)
    return _finalize_canvas(canvas, master=master)


def make_logo_badge_image(logo_path: str | Path, size: int = 48, *, master: Any = None) -> tk.PhotoImage | None:
    """Renders a high-quality Lanczos-scaled circular logo PhotoImage with soft drop shadow."""
    p = Path(logo_path)
    if not p.exists():
        return None
    try:
        import av  # type: ignore

        container = av.open(str(p))
        fr = next(container.decode(video=0))
        rgba = fr.to_ndarray(format="rgba").astype(np.float32)
        container.close()
        a = rgba[:, :, 3:4] / 255.0
        premult = np.concatenate([rgba[:, :, :3] * a, rgba[:, :, 3:4]], axis=2)
        pre_u8 = np.clip(premult, 0, 255).astype(np.uint8)
        vf = av.VideoFrame.from_ndarray(pre_u8, format="rgba")
        scaled = vf.reformat(width=size, height=size, format="rgba", interpolation="LANCZOS").to_ndarray()
        out_f = scaled.astype(np.float32)
        oa = np.maximum(out_f[:, :, 3:4], 1e-4) / 255.0
        unpre = np.clip(out_f[:, :, :3] / oa, 0, 255)
        unpre[out_f[:, :, 3] < 2] = 0
        res = np.zeros((size, size, 4), dtype=np.uint8)
        res[:, :, :3] = unpre.astype(np.uint8)
        res[:, :, 3] = scaled[:, :, 3]
        return _rgba_to_photoimage(res, master=master)
    except Exception:
        return None
