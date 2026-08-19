"""Unit sprite service: serve unit images straight from the game files.

Two sources, checked in order:

  1. Enabled sprite mods — the .dm files of the mods the current game runs
     (from the .trn settings) are parsed for #selectmonster/#newmonster +
     #spr1 blocks, and their .tga/.png images are served from the mod folder
     (Steam Workshop or the AppData mods dir). So a sprite mod shows exactly
     what the game shows.
  2. The base game's data/monster.trs sprite archive (Illwinter's "TCSF"
     format, RGB565 with RLE packing; sprite index = 2 * monster id for the
     idle sprite). Format knowledge from the dominions-tools /
     trsmodder projects (GPL-3.0).

Everything is decoded to PNG in pure stdlib (zlib for the PNG stream).
Black pixels are the game's transparency convention and pure magenta is the
shadow color; both are mapped to alpha here so sprites sit cleanly on any
background.
"""
from __future__ import annotations

import glob
import os
import re
import struct
import threading
import zlib

DOM6_APPID = "2511500"


# ---------------------------------------------------------------------------
# locating game + mod folders
# ---------------------------------------------------------------------------
def _steam_roots():
    roots = []
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            roots.append(os.path.join(base, "Steam"))
    roots += [r"C:\Steam", os.path.expanduser("~/.steam/steam"),
              os.path.expanduser("~/.local/share/Steam")]
    # extra library folders from the main install's libraryfolders.vdf
    out = []
    for r in roots:
        if not os.path.isdir(r):
            continue
        out.append(r)
        vdf = os.path.join(r, "steamapps", "libraryfolders.vdf")
        if os.path.isfile(vdf):
            try:
                with open(vdf, "r", encoding="utf-8", errors="replace") as f:
                    for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                        p = m.group(1).replace("\\\\", "\\")
                        if os.path.isdir(p):
                            out.append(p)
            except OSError:
                pass
    # dedupe, keep order
    seen, uniq = set(), []
    for r in out:
        k = os.path.normcase(os.path.normpath(r))
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def find_game_data_dir():
    """The Dominions6/data folder of the installed game (monster.trs lives here)."""
    for root in _steam_roots():
        d = os.path.join(root, "steamapps", "common", "Dominions6", "data")
        if os.path.isfile(os.path.join(d, "monster.trs")):
            return d
    return None


def find_mod_dirs():
    """Folders that may contain .dm mod files (AppData mods + Steam Workshop)."""
    dirs = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        d = os.path.join(appdata, "Dominions6", "mods")
        if os.path.isdir(d):
            dirs.append(d)
    for root in _steam_roots():
        w = os.path.join(root, "steamapps", "workshop", "content", DOM6_APPID)
        if os.path.isdir(w):
            dirs.append(w)
    return dirs


# ---------------------------------------------------------------------------
# .dm mod parsing: monster id -> sprite image path
# ---------------------------------------------------------------------------
_DM_SELECT = re.compile(r'^#(?:selectmonster|newmonster)\s+(\d+)', re.I)
_DM_SELECT_NAME = re.compile(r'^#selectmonster\s+"([^"]+)"', re.I)
_DM_SPR1 = re.compile(r'^#spr1\s+"([^"]+)"', re.I)
_DM_END = re.compile(r'^#end\b', re.I)


def parse_dm_sprites(dm_path, name_to_id=None):
    """Map {monster id: absolute image path} from one .dm mod file."""
    out = {}
    cur = None
    dm_dir = os.path.dirname(dm_path)
    try:
        with open(dm_path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("--"):
                    continue
                m = _DM_SELECT.match(line)
                if m:
                    cur = int(m.group(1))
                    continue
                m = _DM_SELECT_NAME.match(line)
                if m:
                    cur = (name_to_id or {}).get(m.group(1).lower())
                    continue
                if _DM_END.match(line):
                    cur = None
                    continue
                m = _DM_SPR1.match(line)
                if m and cur is not None:
                    rel = m.group(1).replace("\\", "/")
                    for base in (dm_dir, os.path.dirname(dm_dir)):
                        p = os.path.normpath(os.path.join(base, rel))
                        if os.path.isfile(p):
                            out[cur] = p
                            break
    except OSError:
        pass
    return out


# ---------------------------------------------------------------------------
# PNG encoding (stdlib)
# ---------------------------------------------------------------------------
def _png_encode(w, h, rgba_rows):
    def chunk(tag, payload):
        c = tag + payload
        return struct.pack(">I", len(payload)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + bytes(r) for r in rgba_rows)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


_SHADOW = (0, 0, 0, 90)  # what pure magenta (the game's shadow color) becomes


def _autocrop(w, h, rows):
    """Trim fully-transparent borders so sprites scale to a sensible size in
    the UI (game sprites carry a lot of empty canvas around the figure)."""
    x0, y0, x1, y1 = w, h, -1, -1
    for y, row in enumerate(rows):
        for x in range(w):
            if row[x * 4 + 3]:
                if x < x0: x0 = x
                if x > x1: x1 = x
                if y < y0: y0 = y
                y1 = y
    if x1 < 0:  # completely empty
        return w, h, rows
    nw, nh = x1 - x0 + 1, y1 - y0 + 1
    if nw == w and nh == h:
        return w, h, rows
    return nw, nh, [rows[y][x0 * 4:(x1 + 1) * 4] for y in range(y0, y1 + 1)]


def _is_placeholder(rows):
    """monster.trs uses tiny single-color text sprites ("C0M", "TROOP", "HERO",
    "SUM") for units without their own art — mounts mostly. Real sprites have
    many colors; the text stamps have one."""
    colors = set()
    opaque = 0
    for row in rows:
        for x in range(0, len(row), 4):
            if row[x + 3] == 255:
                opaque += 1
                colors.add(bytes(row[x:x + 3]))
                if len(colors) > 2:
                    return False
    return opaque < 400


def _colorkey_if_opaque(rows):
    """The game treats pure black as transparent and pure magenta as a shadow
    in sprites without real alpha. Apply that convention only when the image
    has no transparency of its own."""
    for row in rows:
        for x in range(3, len(row), 4):
            if row[x] != 255:
                return rows
    out = []
    for row in rows:
        nr = bytearray(row)
        for x in range(0, len(nr), 4):
            r, g, b = nr[x], nr[x + 1], nr[x + 2]
            if r == 0 and g == 0 and b == 0:
                nr[x:x + 4] = b"\x00\x00\x00\x00"
            elif r >= 248 and b >= 248 and g <= 7:
                nr[x:x + 4] = bytes(_SHADOW)
        out.append(nr)
    return out


def _rgb565_rgba(p):
    if p == 0:
        return (0, 0, 0, 0)
    r = (p & 0xF800) >> 8
    g = (p & 0x07E0) >> 3
    b = (p & 0x001F) << 3
    r |= r >> 5
    g |= g >> 6
    b |= b >> 5
    if r >= 248 and b >= 248 and g == 0:
        return _SHADOW
    return (r, g, b, 255)


# ---------------------------------------------------------------------------
# TGA -> PNG (mod sprites; stdlib)
# ---------------------------------------------------------------------------
def tga_to_png(data):
    """Decode a TGA (types 2/10, 16/24/32 bpp) to PNG bytes, applying the
    game's black=transparent / magenta=shadow convention when there is no
    alpha channel. Returns None if the format isn't supported."""
    if len(data) < 18:
        return None
    idlen, cmaptype, imgtype = data[0], data[1], data[2]
    w = struct.unpack_from("<H", data, 12)[0]
    h = struct.unpack_from("<H", data, 14)[0]
    bpp = data[16]
    desc = data[17]
    if imgtype not in (2, 10) or cmaptype != 0 or bpp not in (16, 24, 32):
        return None
    if not w or not h or w > 2048 or h > 2048:
        return None
    off = 18 + idlen
    n = w * h
    bypp = bpp // 8
    px = bytearray()
    if imgtype == 2:
        need = n * bypp
        if len(data) < off + need:
            return None
        px = data[off:off + need]
    else:  # RLE
        px = bytearray()
        i = off
        while len(px) < n * bypp and i < len(data):
            hdr = data[i]
            i += 1
            cnt = (hdr & 0x7F) + 1
            if hdr & 0x80:
                px += data[i:i + bypp] * cnt
                i += bypp
            else:
                px += data[i:i + cnt * bypp]
                i += cnt * bypp
        if len(px) < n * bypp:
            return None

    def pixel(j):
        if bpp == 32:
            return (px[j + 2], px[j + 1], px[j], px[j + 3])
        if bpp == 24:
            return (px[j + 2], px[j + 1], px[j], 255)
        v = px[j] | (px[j + 1] << 8)  # 16bpp ARGB1555
        return ((((v >> 10) & 0x1F) << 3), (((v >> 5) & 0x1F) << 3),
                ((v & 0x1F) << 3), 255)

    rows = []
    xs = range(w - 1, -1, -1) if desc & 0x10 else range(w)  # bit4: right-to-left
    for y in range(h):
        row = bytearray()
        base = y * w * bypp
        for x in xs:
            row += bytes(pixel(base + x * bypp))
        rows.append(row)
    if not (desc & 0x20):  # bottom-up origin -> flip
        rows.reverse()
    rows = _colorkey_if_opaque(rows)
    w, h, rows = _autocrop(w, h, rows)
    return _png_encode(w, h, rows)


# ---------------------------------------------------------------------------
# minimal PNG decode (mod .png sprites; enough for 8-bit RGB/RGBA, no interlace)
# ---------------------------------------------------------------------------
def _png_rows(data):
    """Decode a PNG to (w, h, RGBA rows), or None if it's an exotic flavor."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i, w, h, depth, ctype, interlace, idat = 8, 0, 0, 0, 0, 0, b""
    while i + 8 <= len(data):
        ln = struct.unpack_from(">I", data, i)[0]
        tag = data[i + 4:i + 8]
        body = data[i + 8:i + 8 + ln]
        if tag == b"IHDR":
            w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
        i += 12 + ln
    if depth != 8 or ctype not in (2, 6) or interlace or not w or not h:
        return None
    n = 4 if ctype == 6 else 3
    try:
        raw = zlib.decompress(idat)
    except zlib.error:
        return None
    stride = w * n
    if len(raw) < h * (stride + 1):
        return None
    rows = []
    prev = bytearray(stride)
    pos = 0
    for _ in range(h):
        ft = raw[pos]
        cur = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if ft == 1:
            for x in range(n, stride):
                cur[x] = (cur[x] + cur[x - n]) & 0xFF
        elif ft == 2:
            for x in range(stride):
                cur[x] = (cur[x] + prev[x]) & 0xFF
        elif ft == 3:
            for x in range(stride):
                a = cur[x - n] if x >= n else 0
                cur[x] = (cur[x] + ((a + prev[x]) >> 1)) & 0xFF
        elif ft == 4:
            for x in range(stride):
                a = cur[x - n] if x >= n else 0
                b = prev[x]
                c = prev[x - n] if x >= n else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[x] = (cur[x] + pr) & 0xFF
        elif ft != 0:
            return None
        prev = cur
        if n == 3:
            rgba = bytearray()
            for x in range(0, stride, 3):
                rgba += cur[x:x + 3] + b"\xff"
            rows.append(rgba)
        else:
            rows.append(cur)
    return w, h, rows


def reprocess_png(data):
    """Colorkey + autocrop a mod PNG; falls back to the raw file bytes."""
    try:
        decoded = _png_rows(data)
    except (struct.error, IndexError, ValueError):
        decoded = None
    if not decoded:
        return data
    w, h, rows = decoded
    rows = _colorkey_if_opaque(rows)
    w, h, rows = _autocrop(w, h, rows)
    return _png_encode(w, h, rows)


# ---------------------------------------------------------------------------
# TRS archive (base game sprites)
# ---------------------------------------------------------------------------
class TrsFile:
    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            self.data = f.read()
        d = self.data
        if d[:4] != b"TCSF":
            raise ValueError("not a TRS file")
        self.count = struct.unpack_from(">H", d, 4)[0]
        ver = struct.unpack_from(">H", d, 6)[0]
        if ver not in (2, 3):
            raise ValueError(f"unsupported TRS version {ver}")
        self.scan = struct.unpack_from(">H", d, 8)[0]

    def sprite_png(self, index):
        r = self.sprite_rows(index)
        if not r:
            return None
        w, h, rows = _autocrop(*r)
        return _png_encode(w, h, rows)

    def sprite_rows(self, index):
        if index < 0 or index >= self.count:
            return None
        d = self.data
        off = 12 + 12 * index
        w, h = d[off] or 256, d[off + 1] or 256
        unp = struct.unpack_from(">I", d, off + 4)[0]
        pak = struct.unpack_from(">I", d, off + 8)[0]
        if pak:
            pixels = self._unpack(pak, h)
            rows = []
            for y in range(h):
                row = bytearray()
                base = y * self.scan
                for x in range(w):
                    row += bytes(_rgb565_rgba(pixels[base + x]))
                rows.append(row)
        elif unp:
            rows = []
            o = unp
            for y in range(h):
                row = bytearray()
                for x in range(w):
                    row += bytes(_rgb565_rgba(struct.unpack_from(">H", d, o)[0]))
                    o += 2
                rows.append(row)
        else:
            return None
        return w, h, rows

    def _unpack(self, off, height):
        """RLE 'Spooky Sprites' packing: chunks of (blank-run, pixel-run)."""
        d = self.data
        chunks = struct.unpack_from(">H", d, off)[0] + 1
        off += 2
        recorded = 0
        out = []
        for _ in range(chunks):
            so = struct.unpack_from(">H", d, off)[0] // 2
            off += 2
            if self.scan < so:
                so += recorded
                recorded = 0
            else:
                recorded += so
            out.extend([0] * so)
            pc = struct.unpack_from(">H", d, off)[0]
            off += 2
            if pc & 0x8000:
                continue
            pc += 1
            out.extend(struct.unpack_from(f">{pc}H", d, off))
            off += pc * 2
            recorded += pc
        need = self.scan * height
        if len(out) < need:
            out.extend([0] * (need - len(out)))
        return out


# ---------------------------------------------------------------------------
# the service
# ---------------------------------------------------------------------------
class SpriteService:
    """Resolves a monster id to a PNG, preferring enabled sprite mods."""

    # vanilla art for units whose monster.trs slot is only a text placeholder
    # (bare mounts, mostly) — the dom6inspector project's per-id extractions
    FALLBACK_URL = ("https://raw.githubusercontent.com/larzm42/dom6inspector/"
                    "main/images/sprites/{id:04d}_1.png")

    def __init__(self, data_dir=None, name_to_id=None, cache_dir=None,
                 mount_ids=None):
        self.data_dir = data_dir or find_game_data_dir()
        self.name_to_id = name_to_id or {}
        self.cache_dir = cache_dir
        # bare mounts: their monster.trs slot holds unrelated art (the game
        # composes them differently), so never trust the TRS for these ids
        self.mount_ids = mount_ids or set()
        self.lock = threading.Lock()
        self._trs = None
        self._trs_failed = False
        self._mod_map = {}          # monster id -> image path
        self._mods_key = None       # which enabled-mod list the map was built for
        self._cache = {}            # monster id -> png bytes (or None = known miss)
        self._offline = False       # set after a failed fallback download

    def set_enabled_mods(self, mod_filenames):
        """Rebuild the mod override map when the game's mod list changes."""
        key = tuple(sorted((m or "").lower() for m in (mod_filenames or [])))
        with self.lock:
            if key == self._mods_key:
                return
            self._mods_key = key
            self._mod_map = {}
            self._cache = {}
            if not key:
                return
            wanted = set(key)
            for d in find_mod_dirs():
                for dm in glob.glob(os.path.join(d, "**", "*.dm"), recursive=True):
                    if os.path.basename(dm).lower() in wanted:
                        # later mods in the load order win; glob order is close
                        # enough since sprite claims rarely collide
                        self._mod_map.update(parse_dm_sprites(dm, self.name_to_id))

    def _base_trs(self):
        if self._trs is None and not self._trs_failed:
            try:
                if self.data_dir:
                    self._trs = TrsFile(os.path.join(self.data_dir, "monster.trs"))
                else:
                    self._trs_failed = True
            except (OSError, ValueError):
                self._trs_failed = True
        return self._trs

    def sprite_png(self, monster_id):
        """PNG bytes for a monster id, or None. Thread-safe, cached."""
        try:
            monster_id = int(monster_id)
        except (TypeError, ValueError):
            return None
        with self.lock:
            if monster_id in self._cache:
                return self._cache[monster_id]
            png = None
            path = self._mod_map.get(monster_id)
            if path:
                png = self._load_mod_image(path)
            if png is None and monster_id not in self.mount_ids:
                trs = self._base_trs()
                if trs:
                    try:
                        r = trs.sprite_rows(monster_id * 2)
                    except (struct.error, IndexError):
                        r = None
                    if r and not _is_placeholder(r[2]):
                        w, h, rows = _autocrop(*r)
                        png = _png_encode(w, h, rows)
            if png is None:
                png = self._fallback_sprite(monster_id)
            if len(self._cache) > 4000:
                self._cache.clear()
            self._cache[monster_id] = png
            return png

    def _fallback_sprite(self, monster_id):
        """dom6inspector's vanilla art for placeholder slots; disk-cached."""
        cached = None
        if self.cache_dir:
            cached = os.path.join(self.cache_dir, f"{monster_id}.png")
            if os.path.isfile(cached):
                try:
                    with open(cached, "rb") as f:
                        return f.read()
                except OSError:
                    pass
        if self._offline:
            return None
        try:
            import urllib.request
            import urllib.error
            with urllib.request.urlopen(
                    self.FALLBACK_URL.format(id=monster_id), timeout=4) as r:
                data = r.read()
        except urllib.error.HTTPError:
            return None  # this one unit has no art there; keep trying others
        except Exception:  # noqa - network down: stop trying for this session
            self._offline = True
            return None
        png = reprocess_png(data)
        if cached:
            try:
                os.makedirs(self.cache_dir, exist_ok=True)
                with open(cached, "wb") as f:
                    f.write(png)
            except OSError:
                pass
        return png

    @staticmethod
    def _load_mod_image(path):
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext == ".png":
            return reprocess_png(data)
        if ext in (".tga", ".rgb"):
            return tga_to_png(data)
        return None
