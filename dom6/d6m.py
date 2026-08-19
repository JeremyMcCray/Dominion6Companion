"""Parse and render Dominions 6 .d6m binary map images.

Reverse-engineered from real game files (v6.37). Layout, all little-endian:

    0x00  u32  magic 0x000DB775
    0x04  u32  version (3)
    0x08  u32  width   (== #mapsize in the .map)
    0x0c  u32  height
    0x10  10 unknown bytes (zero in every sample)
    0x1a  u32  count1 (unknown; larger than the province count)
    0x1e  u32  nprov  (number of provinces on this plane)
    0x22  nprov * 12-byte province records, in local-province-id order (record i
          is province i+1):  u16 x, u16 y, u32 terrain-mask, u32 unknown.
          (x, y) is the province's anchor — where the game draws its name/flag —
          and the terrain mask matches the .map's #terrain line exactly.
    ....  elevation plane: width*height i16.  Negative = under water, positive =
          land height.  -32000 is a sentinel for painted linear features (roads
          on land / trenches at sea).
    ....  province plane: width*height u16 — the local province id owning each
          pixel (1..nprov).  Pixel-perfect province shapes and borders.
    tail  4 unknown bytes

So a .d6m is a heightfield plus a province-id field; the game renders its pretty
terrain from these at runtime.  This module renders them too: a shaded
hypsometric terrain PNG (with baked province borders and roads) and a
lossless province-id PNG (id = R + 256*G) the browser can use for pixel-exact
hover/click/tinting.  Rendering uses numpy when available (fast) and falls back
to pure stdlib (slow but identical layout); results are cached on disk.
"""
from __future__ import annotations

import os
import struct
import zlib

MAGIC = 0x000DB775
SENTINEL = -32000
RENDER_VERSION = 3  # bump to invalidate cached renders

try:
    import numpy as _np
except Exception:  # noqa
    _np = None


class D6MError(Exception):
    pass


class D6M:
    """Parsed .d6m: header + province anchors; planes are sliced lazily."""

    def __init__(self, path: str):
        self.path = path
        with open(path, "rb") as f:
            self.data = f.read()
        d = self.data
        if len(d) < 0x22:
            raise D6MError("file too small")
        magic, version, w, h = struct.unpack_from("<IIII", d, 0)
        if magic != MAGIC:
            raise D6MError(f"bad magic {magic:#x}")
        self.version = version
        self.width, self.height = w, h
        self.nprov = struct.unpack_from("<I", d, 0x1E)[0]
        self.anchors = []  # index i -> province i+1: (x, y, terrain_mask)
        off = 0x22
        for i in range(self.nprov):
            x, y, terr, _unk = struct.unpack_from("<HHII", d, off + i * 12)
            self.anchors.append((x, y, terr))
        self.elev_off = off + self.nprov * 12
        self.prov_off = self.elev_off + w * h * 2
        if len(d) < self.prov_off + w * h * 2:
            raise D6MError("file truncated (planes incomplete)")

    def elev_plane(self):
        """Elevation as a flat i16 sequence (numpy array if available)."""
        if _np is not None:
            return _np.frombuffer(self.data, dtype="<i2", count=self.width * self.height,
                                  offset=self.elev_off)
        import array
        a = array.array("h")
        a.frombytes(self.data[self.elev_off:self.prov_off])
        return a

    def prov_plane(self):
        """Province ids as a flat u16 sequence (numpy array if available)."""
        if _np is not None:
            return _np.frombuffer(self.data, dtype="<u2", count=self.width * self.height,
                                  offset=self.prov_off)
        import array
        a = array.array("H")
        a.frombytes(self.data[self.prov_off:self.prov_off + self.width * self.height * 2])
        return a


# ---------------------------------------------------------------------------
# PNG writing (stdlib only)
# ---------------------------------------------------------------------------
def _chunk(tag: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + tag + payload
            + struct.pack(">I", zlib.crc32(tag + payload)))


def write_png_rgb(path: str, w: int, h: int, filtered: bytes):
    """filtered = h scanlines, each: 1 filter byte + w*3 RGB bytes."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = zlib.compress(filtered, 6)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(_chunk(b"IHDR", ihdr))
        f.write(_chunk(b"IDAT", body))
        f.write(_chunk(b"IEND", b""))


def _filter_up(rgb) -> bytes:
    """PNG 'Up' filter over an (h, w, 3) uint8 numpy array — big compression win."""
    h = rgb.shape[0]
    out = _np.zeros((h, rgb.shape[1] * 3 + 1), dtype=_np.uint8)
    out[:, 0] = 2  # Up
    flat = rgb.reshape(h, -1)
    out[0, 0] = 0  # first row: None filter
    out[0, 1:] = flat[0]
    out[1:, 1:] = flat[1:] - flat[:-1]
    return out.tobytes()


# ---------------------------------------------------------------------------
# Terrain rendering
# ---------------------------------------------------------------------------
# terrain-mask bits (same values as mapfile.TERRAIN_BITS)
_T_SEA, _T_FRESH, _T_HIGHLAND = 4, 8, 16
_T_SWAMP, _T_WASTE, _T_FOREST, _T_FARM = 32, 64, 128, 256
_T_DEEPSEA, _T_CAVE, _T_GORGE = 2048, 4096, 8192
_T_KELP = 268435456
_T_MOUNTAINS = 8388608

# province tints layered over the elevation coloring: (r, g, b, strength)
_TINTS = [
    (_T_FOREST,   (58, 92, 48),    0.32),
    (_T_WASTE,    (172, 150, 104), 0.34),
    (_T_SWAMP,    (88, 100, 68),   0.34),
    (_T_FARM,     (148, 166, 88),  0.30),
    (_T_HIGHLAND, (128, 118, 100), 0.16),
    (_T_MOUNTAINS, (138, 128, 116), 0.16),
    (_T_CAVE,     (112, 96, 108),  0.22),
    (_T_GORGE,    (96, 84, 92),    0.18),
    (_T_KELP,     (52, 108, 96),   0.30),
    (_T_DEEPSEA,  (20, 38, 66),    0.28),
]

# elevation color stops: (elev, (r, g, b))
_LAND_STOPS = [(0, (178, 175, 128)), (250, (142, 160, 98)), (1200, (118, 148, 88)),
               (2600, (100, 126, 78)), (3800, (140, 126, 96)), (5000, (132, 124, 116)),
               (6200, (168, 164, 158)), (7600, (222, 221, 218))]
_WATER_STOPS = [(0, (94, 142, 162)), (-300, (70, 116, 142)), (-900, (48, 86, 120)),
                (-1800, (32, 62, 98)), (-3200, (20, 42, 74))]
# cave walls: negative elevation outside water provinces on the underworld plane
_ROCK_STOPS = [(0, (96, 84, 74)), (-400, (74, 64, 58)), (-1200, (56, 48, 45)),
               (-2400, (40, 34, 33)), (-3600, (28, 24, 24))]
_ROAD_RGB = (108, 86, 56)
_BORDER_MUL = 0.55


def _is_water_mask(anchors):
    """Per-local-id: is the province a water province (sea / lake / deep sea)?"""
    water = [False]  # id 0 = no province
    for (_x, _y, terr) in anchors:
        water.append(bool(terr & (_T_SEA | _T_DEEPSEA | _T_FRESH | _T_KELP)))
    return water


def _is_fresh_mask(anchors):
    """Per-local-id: freshwater province (river/lake) without a sea bit."""
    fresh = [False]
    for (_x, _y, terr) in anchors:
        fresh.append(bool(terr & _T_FRESH) and not terr & (_T_SEA | _T_DEEPSEA))
    return fresh


def _tint_table(anchors):
    """Per-local-id blended tint -> (r, g, b, strength)."""
    out = [(0.0, 0.0, 0.0, 0.0)]
    for (_x, _y, terr) in anchors:
        r = g = b = s = 0.0
        n = 0
        for bit, (tr, tg, tb), st in _TINTS:
            if terr & bit:
                r += tr; g += tg; b += tb; s += st; n += 1
        if n:
            out.append((r / n, g / n, b / n, min(0.5, s / n)))
        else:
            out.append((0.0, 0.0, 0.0, 0.0))
    return out


# ---------------------------------------------------------------------------
# Terrain feature glyphs (trees, peaks, tufts…) — numpy fast path only.
# The game renders its map from the same heightfield at runtime, drawing sprite
# features per province terrain; we mimic that look with procedural glyphs
# stamped on a jittered grid, deterministic per map.
# ---------------------------------------------------------------------------
def _glyph_tree(s: int):
    """Conifer: shaded canopy triangle + trunk. Returns (rgb(gh,gw,3), alpha)."""
    gh, gw = s + 2, s | 1
    rgb = _np.zeros((gh, gw, 3), dtype=_np.float32)
    a = _np.zeros((gh, gw), dtype=_np.float32)
    cx = gw // 2
    for y in range(s):
        half = max(0, int((y / max(1, s - 1)) * cx + 0.3))
        for x in range(cx - half, cx + half + 1):
            lit = x < cx  # light from the west
            rgb[y, x] = (52, 84, 42) if lit else (30, 54, 28)
            a[y, x] = 1.0
    rgb[0, cx] = (64, 98, 50); a[0, cx] = 1.0
    for y in range(s, gh):  # trunk
        rgb[y, cx] = (66, 50, 30); a[y, cx] = 1.0
    if gw > 3:  # base shadow
        rgb[gh - 1, cx + 1] = (20, 26, 18); a[gh - 1, cx + 1] = 0.5
    return rgb, a


def _glyph_peak(s: int, snow: bool = True):
    """Mountain peak: lit west face, shadowed east face, optional snow cap."""
    gh, gw = s, (2 * s - 1) | 1
    rgb = _np.zeros((gh, gw, 3), dtype=_np.float32)
    a = _np.zeros((gh, gw), dtype=_np.float32)
    cx = gw // 2
    for y in range(gh):
        half = int((y / max(1, gh - 1)) * cx + 0.3)
        for x in range(cx - half, cx + half + 1):
            if snow and y < gh * 0.34 and abs(x - cx) <= half:
                rgb[y, x] = (226, 228, 232)
            elif x < cx:
                rgb[y, x] = (142, 136, 128)
            else:
                rgb[y, x] = (86, 80, 74)
            a[y, x] = 1.0
    # ridge line
    for y in range(gh):
        half = int((y / max(1, gh - 1)) * cx + 0.3)
        rgb[y, min(gw - 1, cx + half)] = (60, 56, 52)
    return rgb, a


def _glyph_tuft(kind: str):
    """3x3 marks: swamp reeds / waste rocks / kelp fronds."""
    rgb = _np.zeros((4, 3, 3), dtype=_np.float32)
    a = _np.zeros((4, 3), dtype=_np.float32)
    if kind == "swamp":
        col = (44, 66, 40); hi = (74, 100, 56)
        for x in range(3):
            rgb[1 + (x == 1) * -1 + 1, x] = col; a[1 + (x == 1) * -1 + 1, x] = 0.9
        rgb[0, 1] = hi; a[0, 1] = 0.9
        rgb[3, 1] = col; a[3, 1] = 0.9
    elif kind == "waste":
        rgb[2, 0] = (98, 84, 62); a[2, 0] = 0.9
        rgb[2, 1] = (140, 122, 92); a[2, 1] = 0.9
        rgb[1, 1] = (168, 150, 116); a[1, 1] = 0.9
    else:  # kelp
        for y in range(4):
            rgb[y, 1 if y % 2 else 0 + 1] = (52, 118, 96); a[y, 1 if y % 2 else 1] = 0.8
    return rgb, a


def _scatter(rng, h, w, spacing):
    """Jittered-grid sample points over the whole map."""
    ys = _np.arange(spacing // 2, h - 1, spacing)
    xs = _np.arange(spacing // 2, w - 1, spacing)
    if not len(ys) or not len(xs):
        return _np.empty(0, _np.int64), _np.empty(0, _np.int64)
    gx, gy = _np.meshgrid(xs, ys)
    j = max(1, int(spacing * 0.75))
    py = _np.clip(gy + rng.integers(-j, j + 1, gy.shape), 0, h - 1).ravel()
    px = _np.clip(gx + rng.integers(-j, j + 1, gx.shape), 0, w - 1).ravel()
    return py, px


def _stamp(rgb, py, px, glyph, h, w):
    """Alpha-blend a glyph onto rgb at each (py, px) anchor (glyph top-center)."""
    grgb, ga = glyph
    gh, gw = ga.shape
    if not len(py):
        return
    order = _np.argsort(py)          # painter's order: lower trees drawn last
    py, px = py[order], px[order]
    ys = py[:, None, None] + _np.arange(gh)[None, :, None] - gh + 1
    xs = px[:, None, None] + _np.arange(gw)[None, None, :] - gw // 2
    ok = (ys >= 0) & (ys < h) & (xs >= 0) & (xs < w)
    idx = (_np.clip(ys, 0, h - 1) * w + _np.clip(xs, 0, w - 1))
    a = _np.broadcast_to(ga[None], (len(py), gh, gw)) * ok
    flat = rgb.reshape(-1, 3)
    ii = idx.ravel(); aa = a.ravel()
    keep = aa > 0
    ii = ii[keep]; aa = aa[keep][:, None]
    cc = _np.broadcast_to(grgb[None], (len(py), gh, gw, 3)).reshape(-1, 3)[keep]
    flat[ii] = flat[ii] * (1 - aa) + cc * aa


def _noise_at(rng, h, w, py, px, cell):
    """Smooth value noise sampled at points only (bilinear over a coarse grid)."""
    gh, gw = h // cell + 2, w // cell + 2
    g = rng.random((gh, gw)).astype(_np.float32)
    fy = py / cell; fx = px / cell
    y0 = fy.astype(_np.int64); x0 = fx.astype(_np.int64)
    ty = fy - y0
    tx = fx - x0
    n = (g[y0, x0] * (1 - ty) * (1 - tx) + g[y0, x0 + 1] * (1 - ty) * tx
         + g[y0 + 1, x0] * ty * (1 - tx) + g[y0 + 1, x0 + 1] * ty * tx)
    return n


def _draw_features(rgb, d6m, ids_c, filled, in_water_prov, road, style):
    """Stamp per-terrain features: trees, peaks, swamp/waste marks, kelp, waves.

    Random Dom6 maps carry almost no forest/farm terrain bits — the game scatters
    its vegetation procedurally from the heightfield at runtime. We mimic that:
    noise-clumped trees over all land (denser where a forest bit IS set on
    hand-made maps), plus elevation-driven rock ridges, on top of the per-bit
    features (mountains, swamp, waste, kelp, farms).
    """
    h, w = filled.shape
    rng = _np.random.default_rng((w * 73856093) ^ (h * 19349663))
    terr_by_id = _np.zeros(len(_is_water_mask(d6m.anchors)), dtype=_np.int64)
    for i, (_x, _y, t) in enumerate(d6m.anchors):
        terr_by_id[i + 1] = t
    tmap = terr_by_id[ids_c]

    land = (filled > 0) & ~in_water_prov & ~road
    scale = max(7, min(15, round(min(w, h) / 220)))

    def keep(py, px, mask):
        m = mask[py, px]
        return py[m], px[m]

    # -- trees: noise-clumped scatter over all land below the treeline ------
    py, px = _scatter(rng, h, w, int(scale * 0.95))
    treeline = 4400
    ok = land[py, px] & (filled[py, px] < treeline)
    py, px = py[ok], px[ok]
    if len(py):
        t_here = tmap[py, px]
        n = _noise_at(rng, h, w, py, px, cell=int(scale * 8))
        density = _np.clip(n * 2.1 - 0.55, 0.04, 0.95)        # clumps on plains
        density = _np.where((t_here & _T_FOREST) > 0, 0.95, density)   # true forests
        density = _np.where((t_here & _T_FARM) > 0, density * 0.25, density)
        density = _np.where((t_here & (_T_WASTE | _T_SWAMP)) > 0, density * 0.15, density)
        density = _np.where((t_here & _T_MOUNTAINS) > 0, density * 0.45, density)
        if style == "under":
            density *= 0.3                                     # sparse cave growth
        pick = rng.random(len(py)) < density
        _stamp(rgb, py[pick], px[pick], _glyph_tree(scale), h, w)

    # -- mountains: bit-flagged provinces get big snow peaks (two sizes) ----
    for spacing, size, snow in ((3.6, 1.9, True), (3.2, 1.3, True)):
        py, px = _scatter(rng, h, w, int(scale * spacing))
        py, px = keep(py, px, ((tmap & _T_MOUNTAINS) > 0) & land)
        _stamp(rgb, py, px, _glyph_peak(max(4, int(scale * size)), snow=snow), h, w)
    # highlands and high-elevation ridges (any province): smaller bare peaks
    py, px = _scatter(rng, h, w, int(scale * 3.0))
    hi = (((tmap & _T_HIGHLAND) > 0) | (filled > 4800)) & ((tmap & _T_MOUNTAINS) == 0) & land
    py, px = keep(py, px, hi)
    _stamp(rgb, py, px, _glyph_peak(max(3, int(scale * 1.0)), snow=False), h, w)

    # -- swamp reeds / waste rocks -----------------------------------------
    py, px = _scatter(rng, h, w, int(scale * 1.6))
    py, px = keep(py, px, ((tmap & _T_SWAMP) > 0) & land)
    _stamp(rgb, py, px, _glyph_tuft("swamp"), h, w)
    py, px = _scatter(rng, h, w, int(scale * 2.4))
    py, px = keep(py, px, ((tmap & _T_WASTE) > 0) & land)
    _stamp(rgb, py, px, _glyph_tuft("waste"), h, w)

    # -- kelp forests under water ------------------------------------------
    water = in_water_prov & (filled < 0)
    py, px = _scatter(rng, h, w, int(scale * 2.0))
    py, px = keep(py, px, ((tmap & _T_KELP) > 0) & water)
    _stamp(rgb, py, px, _glyph_tuft("kelp"), h, w)

    # -- farmland field plots: subtle checkered brightness ------------------
    farm = ((tmap & _T_FARM) > 0) & land
    if farm.any():
        yy = (_np.arange(h) // 14)[:, None]
        xx = (_np.arange(w) // 22)[None, :]
        checker = (((yy + xx) % 2).astype(_np.float32) * 0.07 - 0.035)
        rgb[farm] *= (1.0 + checker[farm])[:, None]

    # -- sea: sparse wave dashes -------------------------------------------
    deep = water & (filled < -40)
    py, px = _scatter(rng, h, w, int(scale * 2.6))
    py, px = keep(py, px, deep)
    if len(py):
        wl = max(3, scale // 3)
        for dx in range(wl):
            xs = _np.clip(px + dx, 0, w - 1)
            c = rgb[py, xs]
            rgb[py, xs] = c * 0.75 + _np.array([196, 214, 224], _np.float32) * 0.25


def render_terrain_np(d6m: D6M, style: str = "surface") -> bytes:
    """Render the shaded terrain map; returns PNG bytes. Requires numpy."""
    w, h = d6m.width, d6m.height
    elev = d6m.elev_plane().reshape(h, w).astype(_np.float32)
    ids = d6m.prov_plane().reshape(h, w)

    water_by_id = _np.array(_is_water_mask(d6m.anchors), dtype=bool)
    ids_c = _np.minimum(ids, len(water_by_id) - 1)
    in_water_prov = water_by_id[ids_c]

    sent = elev == SENTINEL
    road = sent & ~in_water_prov
    # fill sentinel pixels from their neighbourhood so shading has no cliffs
    filled = _np.where(sent, _np.nan, elev)
    for _ in range(3):
        holes = _np.isnan(filled)
        if not holes.any():
            break
        acc = _np.zeros_like(filled)
        cnt = _np.zeros_like(filled)
        for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            sh = _np.roll(filled, (dy, dx), axis=(0, 1))
            ok = ~_np.isnan(sh)
            acc[ok] += sh[ok]
            cnt += ok
        fix = holes & (cnt > 0)
        filled[fix] = acc[fix] / cnt[fix]
    filled = _np.nan_to_num(filled, nan=-2500.0)

    # base color from elevation (piecewise-linear stops)
    def ramp(vals, stops):
        xs = _np.array([s[0] for s in stops], dtype=_np.float32)
        order = _np.argsort(xs)
        xs = xs[order]
        cols = _np.array([stops[i][1] for i in order], dtype=_np.float32)
        out = _np.empty(vals.shape + (3,), dtype=_np.float32)
        for c in range(3):
            out[..., c] = _np.interp(vals, xs, cols[:, c])
        return out

    land_rgb = ramp(_np.maximum(filled, 0), _LAND_STOPS)
    # rivers, lakes and freshwater provinces read as bright shallow water (the
    # game draws rivers light blue); true sea provinces keep the full depth ramp
    is_deep = filled < 0
    fresh_by_id = _np.array(_is_fresh_mask(d6m.anchors), dtype=bool)
    river = is_deep & (~in_water_prov | fresh_by_id[ids_c])
    wdepth = _np.where(river, _np.maximum(filled, -180.0), filled)
    water_rgb = ramp(_np.minimum(wdepth, 0), _WATER_STOPS)
    rgb = _np.where(is_deep[..., None], water_rgb, land_rgb)
    if style == "under":
        # negative elevation outside water provinces is solid cave rock, not sea
        rock_rgb = ramp(_np.minimum(filled, 0), _ROCK_STOPS)
        rock = is_deep & ~in_water_prov
        rgb = _np.where(rock[..., None], rock_rgb, rgb)

    # province terrain tint
    tt = _np.array(_tint_table(d6m.anchors), dtype=_np.float32)
    tint = tt[ids_c]  # (h, w, 4)
    s = tint[..., 3:4]
    rgb = rgb * (1 - s) + tint[..., :3] * s

    # hillshade (light from the north-west), on lightly smoothed elevation
    sm = filled
    sm = (sm + _np.roll(sm, 1, 0) + _np.roll(sm, -1, 0)
          + _np.roll(sm, 1, 1) + _np.roll(sm, -1, 1)) / 5.0
    gy, gx = _np.gradient(sm)
    shade = 1.0 + (-gx - gy) * 0.012
    _np.clip(shade, 0.74, 1.22, out=shade)
    rgb *= shade[..., None]

    # roads / painted paths
    rgb[road] = _np.array(_ROAD_RGB, dtype=_np.float32) * shade[road, None]

    # coastline: light foam rim where sea/lake provinces touch land
    water_px = (filled < 0) & in_water_prov
    land_px = ~(filled < 0)
    near_land = _np.zeros_like(water_px)
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        near_land |= _np.roll(land_px, (dy, dx), axis=(0, 1))
    foam = water_px & near_land
    rgb[foam] = rgb[foam] * 0.45 + _np.array([210, 224, 228], _np.float32) * 0.55

    # per-terrain features: forests, peaks, swamp/waste marks, kelp, waves
    _draw_features(rgb, d6m, ids_c, filled, in_water_prov, road, style)

    # baked province borders (roll wraps, matching wraparound maps):
    # a crisp dark line plus a softer 1px shoulder, like the game's map pen
    border = (ids != _np.roll(ids, 1, axis=1)) | (ids != _np.roll(ids, 1, axis=0))
    shoulder = (_np.roll(border, 1, axis=1) | _np.roll(border, 1, axis=0)) & ~border
    rgb[shoulder] *= 0.8
    rgb[border] *= _BORDER_MUL

    if style == "under":
        rgb *= _np.array([0.72, 0.66, 0.78], dtype=_np.float32)

    rgb8 = _np.clip(rgb, 0, 255).astype(_np.uint8)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = zlib.compress(_filter_up(rgb8), 6)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", body) + _chunk(b"IEND", b""))


def render_ids_np(d6m: D6M) -> bytes:
    """Province-id plane as a lossless RGB PNG: id = R + 256*G. Requires numpy."""
    w, h = d6m.width, d6m.height
    ids = d6m.prov_plane().reshape(h, w)
    rgb = _np.zeros((h, w, 3), dtype=_np.uint8)
    rgb[..., 0] = ids & 0xFF
    rgb[..., 1] = ids >> 8
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = zlib.compress(_filter_up(rgb), 6)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", body) + _chunk(b"IEND", b""))


# ---------------------------------------------------------------------------
# Pure-python fallback (slow — used only when numpy is missing; results cached)
# ---------------------------------------------------------------------------
def _render_terrain_py(d6m: D6M, style: str = "surface") -> bytes:
    import array
    w, h = d6m.width, d6m.height
    elev = d6m.elev_plane()
    ids = d6m.prov_plane()
    water_by_id = _is_water_mask(d6m.anchors)
    tints = _tint_table(d6m.anchors)

    def ramp_lut(stops, lo, hi, steps=512):
        xs = sorted(stops)
        lut = []
        for i in range(steps):
            v = lo + (hi - lo) * i / (steps - 1)
            for (x0, c0), (x1, c1) in zip(xs, xs[1:]):
                if v <= x1:
                    t = 0 if x1 == x0 else (v - x0) / (x1 - x0)
                    t = max(0.0, min(1.0, t))
                    lut.append(tuple(c0[k] + (c1[k] - c0[k]) * t for k in range(3)))
                    break
            else:
                lut.append(tuple(float(c) for c in xs[-1][1]))
        return lut

    land_lut = ramp_lut(_LAND_STOPS, 0, 8000)
    water_lut = ramp_lut(_WATER_STOPS, -3600, 0)
    rock_lut = ramp_lut(_ROCK_STOPS, -3600, 0)
    umul = (0.72, 0.66, 0.78) if style == "under" else (1.0, 1.0, 1.0)

    out = bytearray()
    prev_row_ids = None
    for y in range(h):
        row = bytearray([0])  # filter: None
        base = y * w
        row_ids = ids[base:base + w]
        prev_id = row_ids[w - 1]  # wraparound parity with the numpy path
        for x in range(w):
            pid = row_ids[x]
            e = elev[base + x]
            water_prov = pid < len(water_by_id) and water_by_id[pid]
            if e == SENTINEL:
                if water_prov:
                    r, g, b = water_lut[0]
                else:
                    r, g, b = _ROAD_RGB
            elif e < 0:
                i = max(0, min(511, int((e + 3600) * 511 / 3600)))
                lut = rock_lut if (style == "under" and not water_prov) else water_lut
                r, g, b = lut[i]
            else:
                i = max(0, min(511, int(e * 511 / 8000)))
                r, g, b = land_lut[i]
            tr, tg, tb, s = tints[pid] if pid < len(tints) else (0, 0, 0, 0)
            if s:
                r = r * (1 - s) + tr * s
                g = g * (1 - s) + tg * s
                b = b * (1 - s) + tb * s
            if pid != prev_id or (prev_row_ids is not None and prev_row_ids[x] != pid):
                r *= _BORDER_MUL; g *= _BORDER_MUL; b *= _BORDER_MUL
            row += bytes((min(255, int(r * umul[0])), min(255, int(g * umul[1])),
                          min(255, int(b * umul[2]))))
            prev_id = pid
        prev_row_ids = row_ids
        out += row
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = zlib.compress(bytes(out), 6)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", body) + _chunk(b"IEND", b""))


def _render_ids_py(d6m: D6M) -> bytes:
    w, h = d6m.width, d6m.height
    ids = d6m.prov_plane()
    out = bytearray()
    for y in range(h):
        row = bytearray([0])
        base = y * w
        for x in range(w):
            pid = ids[base + x]
            row += bytes((pid & 0xFF, pid >> 8, 0))
        out += row
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = zlib.compress(bytes(out), 6)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr)
            + _chunk(b"IDAT", body) + _chunk(b"IEND", b""))


def render_terrain(d6m: D6M, style: str = "surface") -> bytes:
    if _np is not None:
        return render_terrain_np(d6m, style)
    return _render_terrain_py(d6m, style)


def render_ids(d6m: D6M) -> bytes:
    if _np is not None:
        return render_ids_np(d6m)
    return _render_ids_py(d6m)


# ---------------------------------------------------------------------------
# Disk cache
# ---------------------------------------------------------------------------
def cached_render(d6m_path: str, cache_dir: str, kind: str, style: str = "surface") -> str:
    """Render (or reuse) the PNG for a .d6m; returns the cached file path."""
    os.makedirs(cache_dir, exist_ok=True)
    st = os.stat(d6m_path)
    stem = os.path.splitext(os.path.basename(d6m_path))[0]
    name = f"{stem}.{st.st_mtime_ns}.{st.st_size}.v{RENDER_VERSION}.{style}.{kind}.png"
    out = os.path.join(cache_dir, name)
    if os.path.exists(out):
        return out
    # drop stale renders of the same map
    for old in os.listdir(cache_dir):
        if old.startswith(stem + ".") and old.endswith(f".{style}.{kind}.png"):
            try:
                os.remove(os.path.join(cache_dir, old))
            except OSError:
                pass
    d6m = D6M(d6m_path)
    png = render_terrain(d6m, style) if kind == "terrain" else render_ids(d6m)
    tmp = out + ".tmp"
    with open(tmp, "wb") as f:
        f.write(png)
    os.replace(tmp, out)
    return out
