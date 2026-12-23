"""Pre-render Siri Sheet inspired optical glass sphere orb sprites (transparent animated WebP).

Inspired by the 'Siri Sheet' concept from https://github.com/amunozdev/voiceorbs:
  "Glass sphere with a luminous sheet of light inside; the rim refracts and splits color."

Pure stdlib math + Pillow (no numpy/WebGL dependency required).
Outputs:
  - assets/orb/orb_idle.webp     (128x128 RGBA, 32 frames, calm breathing loop)
  - assets/orb/orb_working.webp  (128x128 RGBA, 32 frames, energetic caustic loop)
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "assets" / "orb"


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge0 == edge1:
        return 0.0
    t = _clamp01((x - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


def _render_frame(size: int, phase: float, *, mode: str = "idle") -> Image.Image:
    """Render one anti-aliased RGBA frame of the Siri Sheet glass sphere."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    buf = bytearray(size * size * 4)

    is_work = mode == "working"
    radius = 0.92
    aa_band = 2.4 / float(size) * 2.0
    inv_half = 2.0 / float(size)

    # Keep sheets undulating horizontally in BOTH modes (never rotate 360° like a spinner!)
    amp_base = 0.28 if is_work else 0.19
    sharp_base = 6.8 if is_work else 8.8
    intensity = 1.56 if is_work else 1.12
    rim_boost = 1.38 if is_work else 0.96
    rot_ang = math.sin(phase) * 0.16 if is_work else math.sin(phase) * 0.12
    cos_r = math.cos(rot_ang)
    sin_r = math.sin(rot_ang)
    # Slow breathing pulse on sphere scale
    breath = 1.0 + (0.032 if is_work else 0.015) * math.sin(phase * (2.0 if is_work else 1.0))
    eff_r = radius * breath

    # Sheet palette: (R, G, B) linear glow weights
    s0_col = (0.18, 0.72, 1.00)  # electric cyan-blue
    s1_col = (0.86, 0.32, 1.00)  # prism magenta-violet
    s2_col = (1.00, 0.62, 0.34)  # subtle warm amber refraction

    p1 = phase
    p2 = phase * 2.0
    ptr = 0

    for py in range(size):
        ny_raw = (py + 0.5) * inv_half - 1.0
        for px in range(size):
            nx_raw = (px + 0.5) * inv_half - 1.0
            dist = math.hypot(nx_raw, ny_raw)

            # 100% transparent outside sphere with anti-aliased edge mask
            if dist >= eff_r + aa_band:
                ptr += 4
                continue

            alpha_mask = _smoothstep(eff_r + aa_band, eff_r - aa_band, dist)
            if alpha_mask <= 0.002:
                ptr += 4
                continue

            # Normalized sphere coordinates
            sx = nx_raw / eff_r
            sy = ny_raw / eff_r
            r2 = sx * sx + sy * sy
            if r2 > 1.0:
                r2 = 1.0
            sz = math.sqrt(1.0 - r2)
            r_norm = math.sqrt(r2)

            # Deep obsidian-indigo glass interior (#04060D -> #0A0D1C)
            cr = 0.018 + 0.016 * (1.0 - r_norm)
            cg = 0.024 + 0.024 * (1.0 - r_norm)
            cb = 0.048 + 0.046 * (1.0 - r_norm)

            # Rotate interior sheet coordinates smoothly
            rx = sx * cos_r - sy * sin_r
            ry = sx * sin_r + sy * cos_r

            # Subtle lens refraction bends sheet coordinates toward the rim
            lens_k = 1.0 + 0.24 * r2
            lx = rx * lens_k
            ly = ry * (1.0 + 0.14 * r2)

            # Pinch envelope (Siri ribbon gracefully converges near sphere edges)
            env = max(0.0, 1.0 - rx * rx * 0.92)
            pinch = env ** 0.72

            # 3 harmonious undulating luminous sheets inside the sphere
            y0 = math.sin(lx * 3.1 + p1) * amp_base * pinch + math.cos(lx * 1.9 - p1) * (amp_base * 0.38) * pinch
            y1 = math.sin(lx * 2.6 - p1 + 1.9) * (amp_base * 1.08) * pinch + math.sin(lx * 4.2 + p2) * (amp_base * 0.22) * pinch
            y2 = math.cos(lx * 3.4 + p1 + 3.8) * (amp_base * 0.78) * pinch + math.sin(lx * 2.0 - p2) * (amp_base * 0.30) * pinch

            # Soft volumetric glow around each folded sheet
            d0 = abs(ly - y0)
            d1 = abs(ly - y1)
            d2 = abs(ly - y2)

            g0 = math.exp(-d0 * sharp_base) * (0.55 + 0.65 * env) * intensity
            g1 = math.exp(-d1 * (sharp_base * 0.94)) * (0.48 + 0.62 * env) * intensity
            g2 = math.exp(-d2 * (sharp_base * 1.15)) * (0.36 + 0.56 * env) * intensity

            # Broad silky internal caustic scatter
            scat = math.exp(-(ry * ry) * 2.8) * (0.18 + 0.18 * math.sin(lx * 2.2 + p1)) * env * intensity
            cr += g0 * s0_col[0] + g1 * s1_col[0] + g2 * s2_col[0] + scat * 0.22
            cg += g0 * s0_col[1] + g1 * s1_col[1] + g2 * s2_col[1] + scat * 0.55
            cb += g0 * s0_col[2] + g1 * s1_col[2] + g2 * s2_col[2] + scat * 0.95

            # White-hot luminous core where sheets overlap horizontally
            overlap = (g0 * g1 + g1 * g2 + g0 * g2) * 0.34
            cr += overlap * 0.95
            cg += overlap * 0.98
            cb += overlap * 1.05

            # Chromatic Fresnel glass rim refraction (splits RGB at slightly shifted angles/radii)
            ang = math.atan2(sy, sx)
            fresnel_r = (_clamp01(1.0 - sz + 0.03)) ** 2.65
            fresnel_g = (_clamp01(1.0 - sz)) ** 2.95
            fresnel_b = (_clamp01(1.0 - sz - 0.02)) ** 3.25

            swirl_r = 0.55 + 0.45 * math.sin(ang * 2.0 + p1 * (2.0 if is_work else 1.0) + 0.8)
            swirl_g = 0.55 + 0.45 * math.sin(ang * 2.0 - p1 + 2.5)
            swirl_b = 0.60 + 0.40 * math.cos(ang * 2.0 + p1 + 0.2)

            cr += fresnel_r * (0.58 * swirl_r + 0.22 * swirl_g) * rim_boost
            cg += fresnel_g * (0.68 * swirl_g + 0.30 * swirl_b) * rim_boost
            cb += fresnel_b * (0.92 * swirl_b + 0.28 * swirl_r) * rim_boost

            # Soft upper-left curved glass specular reflection
            dx_sp = sx + 0.34
            dy_sp = sy + 0.38
            spec = math.exp(-(dx_sp * dx_sp + dy_sp * dy_sp) * 9.5) * (0.36 if is_work else 0.30)
            cr += spec * 0.92
            cg += spec * 0.96
            cb += spec * 1.00

            # Smooth filmic tone-mapping (Reinhard-like) so bright highlights stay silky
            cr = cr / (1.0 + cr * 0.58)
            cg = cg / (1.0 + cg * 0.58)
            cb = cb / (1.0 + cb * 0.58)

            # Slight gamma lift for crisp appearance on dark Obsidian Poni
            cr = _clamp01(cr) ** 0.88
            cg = _clamp01(cg) ** 0.88
            cb = _clamp01(cb) ** 0.88

            buf[ptr] = int(cr * 255.0 + 0.5)
            buf[ptr + 1] = int(cg * 255.0 + 0.5)
            buf[ptr + 2] = int(cb * 255.0 + 0.5)
            buf[ptr + 3] = int(alpha_mask * 255.0 + 0.5)
            ptr += 4

    img.frombytes(bytes(buf))
    return img


def build_sprite(
    out_path: Path,
    *,
    size: int = 128,
    frames: int = 32,
    duration_ms: int = 50,
    mode: str = "idle",
) -> None:
    rendered: list[Image.Image] = []
    for i in range(frames):
        phase = (math.tau * i) / float(frames)
        rendered.append(_render_frame(size, phase, mode=mode))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    rendered[0].save(
        out_path,
        format="WEBP",
        save_all=True,
        append_images=rendered[1:],
        duration=duration_ms,
        loop=0,
        lossless=False,
        quality=86,
        method=4,
    )
    kb = out_path.stat().st_size / 1024.0
    print(f"Generated {out_path.name}: {size}x{size}, {frames} frames, {kb:.1f} KB")


def main() -> None:
    build_sprite(OUT_DIR / "orb_idle.webp", size=128, frames=32, duration_ms=52, mode="idle")
    build_sprite(OUT_DIR / "orb_working.webp", size=128, frames=32, duration_ms=34, mode="working")


if __name__ == "__main__":
    main()
