"""GOW Texture Tool - lihat dan ganti GFX/PAL/warna lampu God of War 1 & 2 (PS2)."""
import json
import os
import queue
import struct
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, colorchooser

from PIL import Image, ImageChops, ImageTk

SEC = 2048

# Saat jadi exe (--onedir), folder data ada di _internal/data
DATA_DIR = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "data")
CFG = {
    "nama_toc_di_iso": "GODOFWAR.TOC",
    "nama_pak": "PART{n}.PAK",
    "toc_cadangan": ["gow1.toc", "gow2.toc"],
    "gow2_batas_pak": 10000000,
    "gow1_tag_awal_wad": [888, 999],
    "gow1_tag_jumlah": 24,
    "gow2_tag_jumlah": 0,
    "gfx_magic": 12,
}
CFG_ERROR = ""
try:
    with open(os.path.join(DATA_DIR, "config.json"), encoding="utf-8-sig") as _fh:
        CFG.update(json.load(_fh))
except FileNotFoundError:
    pass
except (OSError, ValueError) as _exc:
    CFG_ERROR = f"config.json rusak, dipakai setelan bawaan: {_exc}"


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


def cstr(b):
    return b.split(b"\0")[0].decode("latin1")


def read_at(fh, off, size):
    fh.seek(off)
    return fh.read(size)


# ---------------------------------------------------------------- ISO9660
def read_volume(fh, path, base, out):
    pvd = read_at(fh, base + 16 * SEC, SEC)
    if pvd[1:6] != b"CD001":
        return 0

    def walk(lba, size, depth):
        d = read_at(fh, base + lba * SEC, size)
        p = 0
        while p < len(d):
            n = d[p]
            if not n:
                p = (p // SEC + 1) * SEC
                continue
            ext, sz, flags, nl = u32(d, p + 2), u32(d, p + 10), d[p + 25], d[p + 32]
            raw = d[p + 33:p + 33 + nl]
            if raw not in (b"\0", b"\1"):
                name = raw.decode("latin1").split(";")[0].upper()
                if flags & 2:
                    if depth < 8:
                        walk(ext, sz, depth + 1)
                else:
                    out.setdefault(name, (path, base + ext * SEC, sz))
            p += n

    walk(u32(pvd, 158), u32(pvd, 166), 0)
    return u32(pvd, 80)


def read_iso(path):
    out = {}
    with open(path, "rb") as fh:
        sectors = read_volume(fh, path, 0, out)
        if not sectors:
            raise ValueError("Bukan ISO9660 (tidak ada tanda CD001).")
        if sectors * SEC < os.path.getsize(path):  # layer 2 DVD9
            read_volume(fh, path, (sectors - 16) * SEC, out)
    return out


# ---------------------------------------------------------------- TOC
def parse_toc(b):
    """Hasil: (versi_game, [(nama, ukuran, [(pak, offset), ...])])."""
    if len(b) < 24:
        raise ValueError("File TOC terlalu kecil.")
    if b[2]:  # GOW1: nama[12], pak, ukuran, sektor
        files = {}
        p = 0
        while p + 24 <= len(b) and b[p]:
            name = cstr(b[p:p + 12])
            pak, size, sector = struct.unpack_from("<III", b, p + 12)
            files.setdefault(name, (name, size, []))[2].append((pak, sector * SEC))
            p += 24
        return 1, list(files.values())
    count = u32(b, 0)
    table = 4 + count * 36
    if not count or table > len(b):
        raise ValueError("TOC tidak dikenali.")
    raw = []
    for i in range(count):
        name, size, n, start = struct.unpack_from("<24sIII", b, 4 + i * 36)
        values = [u32(b, table + (start + k) * 4) for k in range(n)]
        raw.append((cstr(name), size, values))
    split = CFG["gow2_batas_pak"]
    indexed = any(v >= split for _, _, vs in raw for v in vs)
    return 2, [
        (name, size, [(v // split, v % split * SEC) if indexed else (-1, v * SEC) for v in vs])
        for name, size, vs in raw
    ]


def segments(paks, pak, off, size):
    """Ubah lokasi TOC menjadi potongan [(path, offset, panjang)]."""
    i = pak
    if i < 0:  # offset absolut melewati semua PAK
        i = 0
        while i < len(paks) and off >= paks[i][2]:
            off -= paks[i][2]
            i += 1
    segs = []
    while size > 0:
        if i >= len(paks):
            return None
        path, base, length = paks[i]
        take = min(size, length - off)
        if take <= 0:
            return None
        segs.append((path, base + off, take))
        size -= take
        off = 0
        i += 1
        if size > 0 and pak >= 0:
            return None
    return segs


# ---------------------------------------------------------------- WAD / GFX
def gfx_info(head, size):
    if size < 24 or len(head) < 24:
        return None
    magic, w, full_h, enc, bpp, n = struct.unpack_from("<6I", head)
    if magic != CFG["gfx_magic"] or not (w and full_h and n) or full_h % n:
        return None
    h = full_h // n
    if w > 4096 or h > 4096 or bpp not in (4, 8, 16, 24, 32):
        return None
    length = w * h * bpp // 8
    if 24 + length * n > size:
        return None
    return {"w": w, "h": h, "enc": enc, "bpp": bpp, "n": n, "len": length}


def scan_wad(read, total):
    """read(offset, ukuran) -> bytes. Hanya header yang dibaca, jadi cepat."""
    entries = []
    p = 0
    count_tag = None
    while p + 32 <= total:
        head = read(p, 32)
        if len(head) < 32:
            break
        tag, _, size = struct.unpack_from("<HHI", head)
        if count_tag is None:
            count_tag = CFG["gow1_tag_jumlah"] if tag in CFG["gow1_tag_awal_wad"] else CFG["gow2_tag_jumlah"]
        if tag == count_tag:  # "size" di sini jumlah entitas, bukan panjang data
            size = 0
        if p + 32 + size > total:
            break
        entries.append({"name": cstr(head[8:32]), "off": p + 32, "size": size, "idx": len(entries)})
        p += 32 + (size + 15) // 16 * 16
    return entries


def graphics(entries, read):
    out = []
    for e in entries:
        if e["name"].startswith(("GFX_", "PAL_")):
            info = gfx_info(read(e["off"], 24), e["size"])
            if info:
                out.append({**e, **info})
    return out


LIGHT_COLOR = 0x2C  # 3 float RGB; kekuatan cahaya ada di 0x38 dan tidak diubah


def lights(entries, read):
    return [dict(e) for e in entries
            if e["size"] in (0x54, 0x58) and u32(read(e["off"], 4), 0) == 6]


def light_rgb(data):
    """Warna lampu sebagai (r, g, b) 0..255."""
    return tuple(max(0, min(255, round(v * 255))) for v in struct.unpack_from("<3f", data, LIGHT_COLOR))


def set_light_rgb(data, rgb):
    out = bytearray(data)
    struct.pack_into("<3f", out, LIGHT_COLOR, *(v / 255 for v in rgb))
    return bytes(out)


def menu_preview(rgb):
    """Gambar menu utama GOW 1 dengan lampu api berwarna rgb. None kalau data tidak ada."""
    try:
        base = Image.open(os.path.join(DATA_DIR, "preview_dasar.png")).convert("RGB")
        k = Image.open(os.path.join(DATA_DIR, "preview_cahaya.png")).convert("L")
    except OSError:
        return None
    light = ImageChops.multiply(Image.merge("RGB", (k, k, k)), Image.new("RGB", base.size, tuple(rgb)))
    return ImageChops.add(base, light)


def find_pairs(entries, items, read):
    def find(name, before):
        match = [i for i in items if i["name"] == name]
        earlier = [i for i in match if i["idx"] < before]
        return earlier[-1] if earlier else (match[0] if match else None)

    pairs = []
    for e in entries:  # entri TXR menunjuk pasangan GFX dan PAL
        if e["size"] == 0x58:
            d = read(e["off"], 0x58)
            if u32(d, 0) == 7:
                g, p = find(cstr(d[4:28]), e["idx"]), find(cstr(d[28:52]), e["idx"])
                if g and p:
                    pairs.append((g, p))
    for g in items:
        if g["name"].startswith("GFX_") and not any(a is g for a, _ in pairs):
            p = find("PAL_" + g["name"][4:], 1 << 30)
            if p:
                pairs.append((g, p))
    return pairs


def swizzle_pal(i):
    return i % 8 + ((0, 2, 1, 3)[(i >> 3) % 4] + (i >> 5) * 4) * 8


def swizzle_tex(x, y, w):
    block = (y & ~15) * w + (x & ~15) * 2
    sel = (((y + 2) >> 2) & 1) * 4
    pos_y = (((y & ~3) >> 1) + (y & 1)) & 7
    return block + pos_y * w * 2 + ((x + sel) & 7) * 4 + ((y >> 1) & 1) + ((x >> 2) & 2)


def pal_positions(pal, frame):
    """Posisi byte (di dalam entri) untuk tiap indeks warna."""
    count = pal["w"] * pal["h"]
    base = 24 + frame * pal["len"]
    swz = pal["h"] in (16, 32)
    return [base + (swizzle_pal(i) if swz else i) * 4 for i in range(count)]


def palette(data, pal, frame):
    out = []
    for p in pal_positions(pal, frame):
        r, g, b, a = data[p:p + 4]
        out.append((r, g, b, min(255, round(a * 255 / 128))))  # alpha PS2 0..128
    return out


def layout(g):
    """Posisi byte tiap piksel di dalam data satu frame (-1 = di luar data)."""
    w, h = g["w"], g["h"]
    if g["bpp"] == 4:
        return [i >> 1 for i in range(w * h)]
    if g["enc"] & 2:
        return list(range(w * h))
    out = [swizzle_tex(x, y, w) for y in range(h) for x in range(w)]
    return [v if v < g["len"] else -1 for v in out]


def indexes(data, g, frame):
    base = 24 + frame * g["len"]
    four = g["bpp"] == 4
    out = []
    for i, at in enumerate(layout(g)):
        if at < 0:
            out.append(0)
        elif four:
            v = data[base + at]
            out.append(v >> 4 if i & 1 else v & 15)
        else:
            out.append(data[base + at])
    return out


def render(data, g, frame=0, pal_data=None, pal=None, pal_frame=0):
    """data = isi entri GFX. Hasil: gambar RGBA."""
    size = (g["w"], g["h"])
    base = 24 + frame * g["len"]
    if g["bpp"] <= 8:
        colors = palette(pal_data, pal, pal_frame)
        colors += [(255, 0, 255, 255)] * (256 - len(colors))
        raw = b"".join(bytes(colors[i]) for i in indexes(data, g, frame))
    elif g["bpp"] in (24, 32):
        step = g["bpp"] // 8
        raw = bytearray()
        for p in range(base, base + g["len"], step):
            raw += data[p:p + 3]
            raw.append(min(255, round(data[p + 3] * 255 / 128)) if step == 4 else 255)
        raw = bytes(raw)
    else:
        raise ValueError("Format 16 bpp belum didukung.")
    return Image.frombytes("RGBA", size, raw)


def nearest(colors, c):
    def dist(i):
        o = colors[i]
        if o[3] == 0 and c[3] == 0:
            return 0
        return (o[0] - c[0]) ** 2 + (o[1] - c[1]) ** 2 + (o[2] - c[2]) ** 2 + 2 * (o[3] - c[3]) ** 2

    return min(range(len(colors)), key=dist)


def encode(img, data, g, frame=0, pal_data=None, pal=None, pal_frame=0, new_palette=False):
    """Masukkan gambar ke entri. Hasil: (gfx_baru, pal_baru_atau_None). Ukuran tetap."""
    img = img.convert("RGBA")
    if img.size != (g["w"], g["h"]):
        img = img.resize((g["w"], g["h"]), Image.LANCZOS)
    raw = img.tobytes()
    px = [tuple(raw[i:i + 4]) for i in range(0, len(raw), 4)]
    out = bytearray(data)
    base = 24 + frame * g["len"]

    if g["bpp"] > 8:
        if g["bpp"] not in (24, 32):
            raise ValueError("Format 16 bpp belum didukung.")
        step = g["bpp"] // 8
        for i, c in enumerate(px):
            p = base + i * step
            out[p:p + 3] = bytes(c[:3])
            if step == 4:
                out[p + 3] = round(c[3] * 128 / 255)
        return bytes(out), None

    colors = palette(pal_data, pal, pal_frame)
    new_pal = None
    if new_palette:
        limit = min(1 << g["bpp"], len(colors))
        q = img.quantize(limit, method=Image.Quantize.FASTOCTREE)
        flat = q.getpalette("RGBA")
        colors = [tuple(flat[i:i + 4]) for i in range(0, len(flat), 4)][:limit]
        fill = len(palette(pal_data, pal, pal_frame))
        colors += [(0, 0, 0, 255)] * (fill - len(colors))
        new_pal = bytearray(pal_data)
        for p, c in zip(pal_positions(pal, pal_frame), colors):
            new_pal[p:p + 4] = bytes((c[0], c[1], c[2], round(c[3] * 128 / 255)))
        new_pal = bytes(new_pal)
        colors = palette(new_pal, pal, pal_frame)
    colors = colors[:1 << g["bpp"]]

    old = indexes(data, g, frame)
    cache = {}
    for i, (at, c) in enumerate(zip(layout(g), px)):
        if at < 0:
            continue
        idx = old[i]
        # piksel yang tidak berubah tetap memakai indeks lama
        if new_palette or idx >= len(colors) or colors[idx] != c:
            if c not in cache:
                cache[c] = nearest(colors, c)
            idx = cache[c]
        p = base + at
        if g["bpp"] == 8:
            out[p] = idx
        elif i & 1:
            out[p] = (out[p] & 0x0F) | (idx << 4)
        else:
            out[p] = (out[p] & 0xF0) | idx
    return bytes(out), new_pal


def toc_score(toc, paks):
    """Seberapa cocok TOC dengan PAK: jumlah WAD contoh yang headernya benar."""
    try:
        game, entries = parse_toc(toc)
        tags = CFG["gow1_tag_awal_wad"] if game == 1 else [21]
        score = 0
        for name, size, places in [e for e in entries if e[0].upper().endswith(".WAD")]:
            segs = segments(paks, places[0][0], places[0][1], size)
            if segs:
                with open(segs[0][0], "rb") as fh:
                    head = read_at(fh, segs[0][1], 32)
                score += len(head) == 32 and struct.unpack_from("<H", head)[0] in tags
        return score
    except (ValueError, struct.error, OSError):
        return 0


def data_toc(paks):
    """Pilih TOC dari folder data yang paling cocok dengan PAK."""
    best, best_score = None, 0
    for name in CFG["toc_cadangan"]:
        try:
            with open(os.path.join(DATA_DIR, name), "rb") as fh:
                toc = fh.read()
        except OSError:
            continue
        score = toc_score(toc, paks)
        if score > best_score:
            best, best_score = toc, score
    return best


# ---------------------------------------------------------------- Proyek
class Project:
    def __init__(self):
        self.files = []     # [{"name", "size", "copies": [segments]}]
        self.patches = {}   # path -> {offset: bytes}
        self.dirty = False
        self.info = ""

    def load(self, iso=None, toc_path=None, loose=()):
        directory = read_iso(iso) if iso else {}
        for path in loose:
            directory[os.path.basename(path).upper()] = (path, 0, os.path.getsize(path))
        toc = None
        if toc_path:
            with open(toc_path, "rb") as fh:
                toc = fh.read()
        elif CFG["nama_toc_di_iso"].upper() in directory:
            path, off, size = directory[CFG["nama_toc_di_iso"].upper()]
            with open(path, "rb") as fh:
                toc = read_at(fh, off, size)
        paks = []
        while (name := CFG["nama_pak"].format(n=len(paks) + 1).upper()) in directory:
            paks.append(directory[name])
        if not toc and paks:
            toc = data_toc(paks)

        files = []
        info = ""
        if toc and paks:
            game, entries = parse_toc(toc)
            bad = 0
            for name, size, places in entries:
                copies = [s for s in (segments(paks, p, o, size) for p, o in places) if s]
                if copies:
                    files.append({"name": name, "size": size, "copies": copies})
                else:
                    bad += 1
            info = f"GOW {game}: {len(files)} file di {len(paks)} PAK"
            if bad:
                info += f", {bad} di luar jangkauan (PAK kurang atau TOC tidak cocok)"
        elif iso:
            raise ValueError("PART1.PAK tidak ada di ISO." if not paks else "GODOFWAR.TOC tidak ada. Pilih file TOC.")
        for path in loose:
            if path.lower().endswith(".wad"):
                size = os.path.getsize(path)
                files.append({"name": os.path.basename(path), "size": size, "copies": [[(path, 0, size)]]})
        if not files:
            raise ValueError("Tidak ada yang bisa dibuka. PAK perlu file TOC-nya juga.")
        self.files = sorted(files, key=lambda f: f["name"])
        self.patches = {}
        self.info = info or f"{len(files)} WAD lepas"

    def read(self, f, off, size):
        """Baca bagian dari salinan pertama, termasuk perubahan yang belum disimpan."""
        out = bytearray()
        pos = 0
        for path, base, length in f["copies"][0]:
            a, z = max(off, pos), min(off + size, pos + length)
            if a < z:
                start = base + a - pos
                with open(path, "rb") as fh:
                    chunk = bytearray(read_at(fh, start, z - a))
                for o, b in self.patches.get(path, {}).items():
                    x, y = max(o, start), min(o + len(b), start + len(chunk))
                    if x < y:
                        chunk[x - start:y - start] = b[x - o:y - o]
                out += chunk
            pos += length
        return bytes(out)

    def write(self, f, off, data):
        """Semua salinan file di PAK ikut diganti."""
        for segs in f["copies"]:
            pos = 0
            for path, base, length in segs:
                a, z = max(off, pos), min(off + len(data), pos + length)
                if a < z:
                    self.patches.setdefault(path, {})[base + a - pos] = bytes(data[a - off:z - off])
                pos += length
        self.dirty = True

    def original(self, f, off, size):
        """Isi dari file sumber, tanpa perubahan."""
        clean = Project()
        return clean.read(f, off, size)

    def save(self, source, target, progress):
        if os.path.exists(target) and os.path.samefile(source, target):
            raise ValueError("Jangan menimpa file asli. Pilih nama lain.")
        total, done = os.path.getsize(source), 0
        with open(source, "rb") as src, open(target, "wb") as dst:
            while chunk := src.read(8 << 20):
                dst.write(chunk)
                done += len(chunk)
                progress(done * 100 / total)
            for off, data in self.patches[source].items():
                dst.seek(off)
                dst.write(data)


# ---------------------------------------------------------------- GUI
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("GOW Texture Tool")
        self.geometry("1150x750")
        self.project = Project()
        self.toc_path = None
        self.source = (None, [])
        self.wad = None
        self.found = {}    # nama WAD -> daftar nama GFX/PAL (None = belum dipindai)
        self.job = 0
        self.busy = False
        self.events = queue.Queue()
        self.photo = None
        self.build()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.poll)
        if CFG_ERROR:
            self.status.set(CFG_ERROR)

    def build(self):
        bar = ttk.Frame(self, padding=6)
        bar.pack(fill="x")
        for text, cmd in (("Buka ISO", self.open_iso), ("Pilih TOC", self.open_toc),
                          ("Buka PAK / WAD", self.open_loose), ("Simpan hasil", self.save),
                          ("Batalkan perubahan", self.revert)):
            ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=2)
        self.progress = ttk.Progressbar(bar, length=180)
        self.progress.pack(side="right")

        self.status = tk.StringVar(value="Buka ISO God of War 1 atau 2.")
        ttk.Label(self, textvariable=self.status, padding=(8, 2)).pack(side="bottom", fill="x")

        panes = ttk.PanedWindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)

        left = ttk.Frame(panes, padding=4)
        panes.add(left, weight=1)
        self.query = tk.StringVar()
        self.query.trace_add("write", lambda *_: self.fill_wads())
        ttk.Label(left, text="Cari WAD / nama file:").pack(anchor="w")
        ttk.Entry(left, textvariable=self.query).pack(fill="x")
        self.only = tk.BooleanVar(value=True)
        ttk.Checkbutton(left, text="Hanya WAD yang punya GFX/PAL/lampu", variable=self.only,
                        command=self.fill_wads).pack(anchor="w")
        box = ttk.Frame(left)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("gfx", "pal", "lampu"), selectmode="browse")
        self.tree.heading("#0", text="WAD")
        self.tree.column("#0", width=190)
        for col, text in (("gfx", "GFX"), ("pal", "PAL"), ("lampu", "Lampu")):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=45, anchor="e", stretch=False)
        scroll = ttk.Scrollbar(box, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select_wad)

        right = ttk.Frame(panes)
        panes.add(right, weight=3)
        self.canvas = tk.Canvas(right, highlightthickness=0)
        scroll = ttk.Scrollbar(right, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(fill="both", expand=True)
        self.list = ttk.Frame(self.canvas, padding=6)
        window = self.canvas.create_window(0, 0, window=self.list, anchor="nw")
        self.list.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.bind_all("<MouseWheel>", self.wheel)

    def wheel(self, event):
        if str(event.widget).startswith(str(self.canvas)) and self.list.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    # ---------- membuka
    def discard_ok(self):
        if self.busy:
            messagebox.showinfo("Tunggu", "Masih menyimpan file.")
            return False
        return not self.project.dirty or messagebox.askyesno("Perubahan belum disimpan", "Buang perubahan?")

    def open_iso(self):
        if self.discard_ok():
            path = filedialog.askopenfilename(filetypes=[("ISO PS2", "*.iso *.bin"), ("Semua", "*.*")])
            if path:
                self.load((path, []))

    def open_loose(self):
        if self.discard_ok():
            paths = filedialog.askopenfilenames(filetypes=[("PAK / WAD", "*.pak *.wad"), ("Semua", "*.*")])
            if paths:
                self.load((None, list(paths)))

    def open_toc(self):
        if self.discard_ok():
            path = filedialog.askopenfilename(filetypes=[("TOC", "*.toc"), ("Semua", "*.*")])
            if path:
                self.toc_path = path
                if self.source[0] or self.source[1]:
                    self.load(self.source)
                else:
                    self.status.set("TOC dipilih. Sekarang buka ISO atau PAK.")

    def load(self, source):
        project = Project()
        try:
            project.load(source[0], self.toc_path, source[1])
        except Exception as exc:
            messagebox.showerror("Gagal membuka", str(exc))
            return
        self.project, self.source, self.wad = project, source, None
        self.clear()
        self.found = {f["name"]: None for f in project.files if f["name"].upper().endswith(".WAD")}
        self.fill_wads()
        self.job += 1
        threading.Thread(target=self.scan, args=(project, self.job), daemon=True).start()

    def scan(self, project, job):
        wads = [f for f in project.files if f["name"].upper().endswith(".WAD")]
        handles = {}

        def reader(f):
            def read(off, size):
                out = b""
                pos = 0
                for path, base, length in f["copies"][0]:
                    a, z = max(off, pos), min(off + size, pos + length)
                    if a < z:
                        if path not in handles:
                            handles[path] = open(path, "rb")
                        out += read_at(handles[path], base + a - pos, z - a)
                    pos += length
                return out
            return read

        try:
            for n, f in enumerate(wads, 1):
                if job != self.job:
                    return
                try:
                    read = reader(f)
                    entries = scan_wad(read, f["size"])
                    names = [i["name"] for i in graphics(entries, read)]
                    names += ["LAMPU:" + i["name"] for i in lights(entries, read)]
                except Exception:
                    names = []
                self.events.put(("scan", job, f["name"], names, n, len(wads)))
        finally:
            for fh in handles.values():
                fh.close()

    def poll(self):
        changed = False
        while not self.events.empty():
            ev = self.events.get()
            if ev[0] == "scan" and ev[1] == self.job:
                _, _, name, names, n, total = ev
                self.found[name] = names
                self.progress["value"] = n * 100 / total
                changed = changed or n % 10 == 0 or n == total
                have = sum(1 for v in self.found.values() if v)
                self.status.set(f"{self.project.info} · memindai {n}/{total} WAD · {have} punya isi"
                                if n < total else f"{self.project.info} · {have} dari {total} WAD punya GFX/PAL/lampu")
            elif ev[0] == "save":
                self.progress["value"] = ev[1]
            elif ev[0] == "saved":
                self.busy = False
                if ev[1]:
                    messagebox.showerror("Gagal menyimpan", ev[1])
                else:
                    self.project.dirty = False
                    messagebox.showinfo("Selesai", "File tersimpan. File asli tidak diubah.")
        if changed:
            self.fill_wads()
        self.after(100, self.poll)

    def fill_wads(self):
        q = self.query.get().upper()
        selected = self.tree.selection()
        top = self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        for name, names in self.found.items():
            if self.only.get() and names is not None and not names:
                continue
            if q and q not in name.upper() and not any(q in n.upper() for n in names or ()):
                continue
            counts = ("…", "…", "…") if names is None else tuple(
                sum(n.startswith(p) for n in names) for p in ("GFX_", "PAL_", "LAMPU:"))
            self.tree.insert("", "end", iid=name, text=name, values=counts)
        if selected and self.tree.exists(selected[0]):
            self.tree.selection_set(selected[0])
        self.tree.yview_moveto(top)

    # ---------- isi WAD
    def clear(self):
        for child in self.list.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)

    def select_wad(self, _=None):
        sel = self.tree.selection()
        if not sel or (self.wad and self.wad["file"]["name"] == sel[0]):
            return
        self.open_wad(next(f for f in self.project.files if f["name"] == sel[0]))

    def open_wad(self, f):
        try:
            data = self.project.read(f, 0, f["size"])
            read = lambda off, size: data[off:off + size]
            entries = scan_wad(read, len(data))
            items = graphics(entries, read)
            self.wad = {"file": f, "items": items, "lights": lights(entries, read), "pairs": find_pairs(entries, items, read)}
        except Exception as exc:
            messagebox.showerror("Gagal membuka WAD", str(exc))
            return
        self.clear()
        head = ttk.Frame(self.list)
        head.pack(fill="x", pady=(0, 6))
        ttk.Label(head, text=f"{f['name']}  ({len(f['copies'])} salinan)", font=("", 12, "bold")).pack(side="left")
        ttk.Button(head, text="Ekspor WAD", command=self.export_wad).pack(side="right")
        if not items and not self.wad["lights"]:
            ttk.Label(self.list, text="Tidak ada GFX, PAL, atau lampu di WAD ini.").pack(anchor="w")
        if self.wad["lights"]:
            ttk.Label(self.list, text="Warna lampu", font=("", 11, "bold")).pack(anchor="w", pady=(10, 4))
            self.same = tk.BooleanVar(value=True)
            ttk.Checkbutton(self.list, text="Ganti juga lampu lain yang warnanya sama",
                            variable=self.same).pack(anchor="w")
            self.swatches = []
            self.preview = None
            lamps = self.wad["lights"]
            fire = [i for i in lamps if i["name"] == "PSdirLite"][-1:] + [i for i in lamps if i["name"] == "PSdirLite1"]
            self.fire = fire
            if "R_SHELL" in f["name"].upper() and len(fire) == 2 and menu_preview((0, 0, 0)):
                self.preview = ttk.Label(self.list)
                self.preview.pack(anchor="w", pady=(0, 4))
                ttk.Label(self.list, text=f"Perkiraan menu utama. Mengikuti lampu api "
                          f"#{fire[0]['idx']:04d} dan #{fire[1]['idx']:04d} saja.").pack(anchor="w", pady=(0, 6))
            for item in self.wad["lights"]:
                self.light_row(item)
        if items:
            ttk.Label(self.list, text="GFX / PAL", font=("", 11, "bold")).pack(anchor="w", pady=(10, 4))
        for item in items:
            row = ttk.Frame(self.list)
            row.pack(fill="x", pady=1)
            view = ttk.Frame(row, padding=6)
            text = f"{item['name']}    {item['w']}×{item['h']}  {item['bpp']} bpp"
            ttk.Button(row, text=text, command=lambda i=item, v=view: self.toggle(i, v)).pack(fill="x")

    def light_row(self, item):
        row = ttk.Frame(self.list)
        row.pack(fill="x", pady=2)
        swatch = tk.Label(row, width=6, relief="solid", borderwidth=1)
        swatch.pack(side="left")
        ttk.Label(row, text=f"#{item['idx']:04d}  {item['name']}", width=28).pack(side="left", padx=8)
        ttk.Button(row, text="Pilih warna", command=lambda: self.pick_color(item)).pack(side="left")
        ttk.Button(row, text="Warna asli", command=lambda: self.reset_color(item)).pack(side="left", padx=4)
        self.swatches.append((item, swatch))
        self.paint()

    def paint(self):
        for item, swatch in self.swatches:
            swatch.configure(bg="#%02x%02x%02x" % light_rgb(self.entry(item)))
        if self.preview:
            colors = [light_rgb(self.entry(i)) for i in self.fire]
            mixed = tuple(sum(c) // len(colors) for c in zip(*colors))
            photo = ImageTk.PhotoImage(menu_preview(mixed))
            self.preview.configure(image=photo)
            self.preview.image = photo

    def pick_color(self, item):
        current = light_rgb(self.entry(item))
        rgb, _ = colorchooser.askcolor("#%02x%02x%02x" % current, title=f"Warna {item['name']}")
        if not rgb:
            return
        rgb = tuple(int(v) for v in rgb)
        if rgb == current:
            return
        targets = [item]
        if self.same.get():
            targets = [i for i in self.wad["lights"] if light_rgb(self.entry(i)) == current]
        for target in targets:
            self.project.write(self.wad["file"], target["off"], set_light_rgb(self.entry(target), rgb))
        self.paint()
        self.status.set(f"{len(targets)} lampu diganti. Klik 'Simpan hasil' kalau sudah selesai.")

    def reset_color(self, item):
        f = self.wad["file"]
        original = self.project.original(f, item["off"], item["size"])
        if original != self.entry(item):
            self.project.write(f, item["off"], original)
            self.paint()
            self.status.set(f"{item['name']} kembali ke warna asli. Klik 'Simpan hasil' untuk menyimpan.")

    def toggle(self, item, view):
        if view.winfo_ismapped():
            view.pack_forget()
            return
        view.pack(fill="x")
        self.show(item, view, {})

    def entry(self, item):
        return self.project.read(self.wad["file"], item["off"], item["size"])

    def show(self, item, view, state):
        for child in view.winfo_children():
            child.destroy()
        is_pal = item["name"].startswith("PAL_")
        pairs = self.wad["pairs"]
        linked = [(g if is_pal else p) for g, p in pairs if (p if is_pal else g) is item]
        prefix = "GFX_" if is_pal else "PAL_"
        choices = linked + [i for i in self.wad["items"] if i["name"].startswith(prefix) and i not in linked]
        if "other" not in state:
            state.update(other=choices[0] if choices else None, frame=0, pframe=0, new=tk.BooleanVar())
        gfx, pal = (state["other"], item) if is_pal else (item, state["other"])

        bar = ttk.Frame(view)
        bar.pack(fill="x", pady=(0, 4))

        def combo(label, values, current, setter):
            ttk.Label(bar, text=label).pack(side="left")
            box = ttk.Combobox(bar, values=values, state="readonly", width=max(6, max(map(len, values))))
            box.current(current)
            box.bind("<<ComboboxSelected>>", lambda e: (setter(box.current()), self.show(item, view, state)))
            box.pack(side="left", padx=(2, 8))

        if choices and (is_pal or item["bpp"] <= 8):
            combo("Gambar:" if is_pal else "Palet:", [c["name"] for c in choices], choices.index(state["other"]),
                  lambda i: state.update(other=choices[i], frame=0, pframe=0))
        for key, target, label in (("frame", gfx, "Frame:"), ("pframe", pal, "Palet ke:")):
            if target and target["n"] > 1:
                combo(label, [str(i + 1) for i in range(target["n"])], state[key],
                      lambda i, k=key: state.update({k: i}))

        if is_pal:
            self.show_swatches(item, view, state)
        if not gfx or (gfx["bpp"] <= 8 and not pal):
            ttk.Label(view, text="Tidak ada pasangan gambar/palet.").pack(anchor="w")
            return
        try:
            img = render(self.entry(gfx), gfx, state["frame"],
                         self.entry(pal) if pal else None, pal, state["pframe"])
        except Exception as exc:
            ttk.Label(view, text=str(exc)).pack(anchor="w")
            return

        actions = ttk.Frame(view)
        actions.pack(fill="x", pady=(0, 4))
        ttk.Button(actions, text="Ekspor PNG", command=lambda: self.export_png(img, gfx["name"])).pack(side="left")
        ttk.Button(actions, text="Replace gambar",
                   command=lambda: self.replace(item, view, state, gfx, pal)).pack(side="left", padx=4)
        if gfx["bpp"] <= 8:
            ttk.Checkbutton(actions, text="Buat palet baru dari gambar", variable=state["new"]).pack(side="left")

        back = Image.new("RGBA", img.size, (110, 110, 110, 255))  # latar untuk transparansi
        back.alpha_composite(img)
        photo = ImageTk.PhotoImage(back)
        label = ttk.Label(view, image=photo)
        label.image = photo
        label.pack(anchor="w")

    def show_swatches(self, pal, view, state):
        colors = palette(self.entry(pal), pal, state["pframe"])
        grid = tk.Canvas(view, width=16 * 22, height=((len(colors) + 15) // 16) * 22, highlightthickness=0)
        grid.pack(anchor="w", pady=4)
        for i, c in enumerate(colors):
            x, y = i % 16 * 22, i // 16 * 22
            grid.create_rectangle(x, y, x + 20, y + 20, fill="#%02x%02x%02x" % c[:3], outline="#000")

        def click(event):
            i = event.y // 22 * 16 + event.x // 22
            if 0 <= i < len(colors):
                rgb, _ = colorchooser.askcolor("#%02x%02x%02x" % colors[i][:3], title=f"Warna #{i}")
                if rgb:
                    data = bytearray(self.entry(pal))
                    p = pal_positions(pal, state["pframe"])[i]
                    data[p:p + 3] = bytes(int(v) for v in rgb)
                    self.project.write(self.wad["file"], pal["off"], data)
                    self.show(pal, view, state)

        grid.bind("<Button-1>", click)
        ttk.Label(view, text="Klik kotak warna untuk menggantinya.").pack(anchor="w")

    # ---------- ubah dan simpan
    def replace(self, item, view, state, gfx, pal):
        path = filedialog.askopenfilename(filetypes=[("Gambar", "*.png *.bmp *.jpg *.jpeg *.tga"), ("Semua", "*.*")])
        if not path:
            return
        try:
            img = Image.open(path)
            if img.size != (gfx["w"], gfx["h"]) and not messagebox.askyesno(
                    "Ukuran beda", f"Gambar {img.width}×{img.height}, harus {gfx['w']}×{gfx['h']}. Ubah ukuran?"):
                return
            new = gfx["bpp"] <= 8 and state["new"].get()
            used = sum(1 for _, p in self.wad["pairs"] if p is pal)
            if new and used > 1 and not messagebox.askyesno(
                    "Palet dipakai bersama", f"Palet ini dipakai {used} gambar, warna semuanya ikut berubah. Lanjut?"):
                return
            data, new_pal = encode(img, self.entry(gfx), gfx, state["frame"],
                                   self.entry(pal) if pal else None, pal, state["pframe"], new)
        except Exception as exc:
            messagebox.showerror("Gagal replace", str(exc))
            return
        self.project.write(self.wad["file"], gfx["off"], data)
        if new_pal:
            self.project.write(self.wad["file"], pal["off"], new_pal)
        self.show(item, view, state)
        self.status.set(f"{gfx['name']} diganti. Klik 'Simpan hasil' kalau sudah selesai.")

    def export_png(self, img, name):
        path = filedialog.asksaveasfilename(initialfile=name + ".png", defaultextension=".png")
        if path:
            img.save(path)

    def export_wad(self):
        f = self.wad["file"]
        path = filedialog.asksaveasfilename(initialfile=f["name"])
        if not path:
            return
        sources = {seg[0] for segs in f["copies"] for seg in segs}
        if os.path.exists(path) and any(os.path.samefile(path, s) for s in sources):
            messagebox.showerror("Nama dipakai", "Jangan menimpa file sumber.")
            return
        data = self.project.read(f, 0, f["size"])
        with open(path, "wb") as fh:
            fh.write(data)

    def save(self):
        if self.busy:
            return
        if not self.project.patches:
            messagebox.showinfo("Simpan", "Belum ada perubahan.")
            return
        jobs = []
        for source in self.project.patches:
            stem, ext = os.path.splitext(os.path.basename(source))
            target = filedialog.asksaveasfilename(initialfile=f"{stem}_mod{ext}", defaultextension=ext)
            if not target:
                return
            jobs.append((source, target))
        self.busy = True
        self.status.set("Menyimpan… jangan tutup tool ini.")
        project = self.project

        def work():
            try:
                for source, target in jobs:
                    project.save(source, target, lambda v: self.events.put(("save", v)))
                self.events.put(("saved", None))
            except Exception as exc:
                self.events.put(("saved", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def revert(self):
        if self.project.patches and not self.busy and messagebox.askyesno("Batalkan", "Buang semua perubahan?"):
            self.project.patches = {}
            self.project.dirty = False
            if self.wad:
                self.open_wad(self.wad["file"])

    def close(self):
        if self.discard_ok():
            self.destroy()


if __name__ == "__main__":
    App().mainloop()
