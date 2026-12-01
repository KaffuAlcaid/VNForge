from __future__ import annotations

import os
import re
import struct
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from .media import check, validate_size


def compose(sheet, selected, stop, trim=False):
    validate_size(sheet.size)
    out = Image.new("RGBA", sheet.size)
    for i in sorted(set(selected)):
        check(stop)
        l = sheet.layers[i]
        with l.asset.open_image() as im:
            im.load()
            if l.opacity != 255:
                im.putalpha(
                    im.getchannel("A").point(
                        [round(a * l.opacity / 255) for a in range(256)]
                    )
                )
            if getattr(l, "replace", False) and l.opacity == 255:
                out.paste(im, (l.x, l.y))
            else:
                out.alpha_composite(im, (l.x, l.y))
    if trim:
        box = out.getchannel("A").getbbox()
        out = out.crop(box) if box else Image.new("RGBA", (1, 1))
    check(stop)
    return out


@contextmanager
def destination(path, stop):
    check(stop)
    fd, name = tempfile.mkstemp(prefix=".vnforge-", dir=path.parent)
    try:
        with os.fdopen(fd, "w+b") as f:
            yield f
        check(stop)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def png(path, sheet, selected, stop, trim=False):
    out = compose(sheet, selected, stop, trim)
    with destination(path, stop) as f:
        out.save(f, "PNG")


def filename(s):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")[:85].rstrip(" .")
    if not s or re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", s, re.I):
        s = "_" + s
    return s


def batch(folder, queue, stop, progress, workers, trim):
    # Reserve a new directory for this run, including when two jobs start together.
    for n in range(1, 1000000):
        out = folder / f"VNForge-{n:03d}"
        try:
            out.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise ValueError("无法创建新的批次目录")
    errors = []
    pad = max(4, len(str(len(queue))))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
        tasks = {}
        for i, (s, ids) in enumerate(queue, 1):
            check(stop)
            p = (
                out
                / f"{i:0{pad}d}-{filename(s.name + '-' + '-'.join(s.layers[k].name for k in ids))}.png"
            )
            tasks[pool.submit(png, p, s, ids, stop, trim)] = p
        try:
            for i, task in enumerate(as_completed(tasks), 1):
                check(stop)
                try:
                    task.result()
                except Exception as e:
                    errors.append(f"{tasks[task].name}：{e}")
                progress(i, len(tasks), "批量导出 PNG")
        finally:
            if stop.is_set():
                for t in tasks:
                    t.cancel()
    if errors:
        raise RuntimeError(
            f"{out} 中有 {len(errors)} 项失败：\n" + "\n".join(errors[:5])
        )
    return out


def pack(fmt, *v):
    return struct.pack(">" + fmt, *v)


def psd(path, sheet, selected, stop, progress=lambda *args: None):
    """PSD v1, RGB/8, ZIP-compressed editable planes and merged transparency."""
    validate_size(sheet.size)
    selected = set(selected)
    records = []
    groups = ()
    # Close and reopen a group if the source stack interleaves two branches;
    # stacking order and the merged preview must stay identical.
    for i, l in enumerate(sheet.layers):
        common = 0
        while (
            common < min(len(groups), len(l.group))
            and groups[common] == l.group[common]
        ):
            common += 1
        for g in reversed(groups[common:]):
            records.append((g, 1, None))
        for g in l.group[common:]:
            records.append(("</Layer group>", 3, None))
        groups = l.group
        records.append((l.name, 0, i))
    for g in reversed(groups):
        records.append((g, 1, None))
    if not 0 < len(records) < 32768:
        raise ValueError("超出 PSD v1 的图层数量限制")
    with destination(path, stop) as f:

        def placeholder():
            pos = f.tell()
            f.write(b"\0" * 4)
            return pos

        def patch(pos, n):
            if n >= 2**31:
                raise ValueError("超过 PSD v1 的 2 GiB 限制")
            end = f.tell()
            f.seek(pos)
            f.write(pack("I", n))
            f.seek(end)

        w, h = sheet.size
        f.write(
            b"8BPS"
            + pack("H", 1)
            + b"\0" * 6
            + pack("HIIHH", 4, h, w, 8, 3)
            + b"\0" * 8
        )
        mask_len = placeholder()
        info_len = placeholder()
        f.write(pack("h", -len(records)))
        offsets = []
        for name, divider, i in records:
            check(stop)
            l = sheet.layers[i] if i is not None else None
            x, y = l.x if l else 0, l.y if l else 0
            lw, lh = l.asset.size if l else (0, 0)
            f.write(pack("iiiiH", y, x, y + lh, x + lw, 4))
            loc = []
            for cid in (-1, 0, 1, 2):
                f.write(pack("h", cid))
                loc.append(placeholder())
            offsets.append(loc)
            f.write(
                b"8BIM"
                + (b"pass" if divider == 1 else b"norm")
                + bytes(
                    (l.opacity if l else 255, 0, 2 if l and i not in selected else 0, 0)
                )
            )
            pascal = name.encode("mac_roman", "replace")[:255]
            extra = b"\0" * 8 + bytes((len(pascal),)) + pascal
            extra += b"\0" * (-len(extra) % 4)
            namebytes = name.encode("utf-16-be")
            data = pack("I", len(namebytes) // 2) + namebytes
            extra += b"8BIMluni" + pack("I", len(data)) + data
            if divider:
                data = pack("I", divider) + (b"8BIMpass" if divider == 1 else b"")
                extra += b"8BIMlsct" + pack("I", len(data)) + data
            f.write(pack("I", len(extra)) + extra)
        for j, ((_, _, i), loc) in enumerate(zip(records, offsets), 1):
            check(stop)
            if i is None:
                for pos in loc:
                    patch(pos, 2)
                    f.write(b"\0\0")
            else:
                with sheet.layers[i].asset.open_image() as im:
                    for band, pos in zip("ARGB", loc):
                        check(stop)
                        data = zlib.compress(im.getchannel(band).tobytes(), 1)
                        patch(pos, 2 + len(data))
                        f.write(b"\0\x02" + data)
            progress(j, len(records), "写入 PSD 图层和分组")
        if (f.tell() - info_len - 4) % 2:
            f.write(b"\0")
        patch(info_len, f.tell() - info_len - 4)
        f.write(b"\0" * 4)
        patch(mask_len, f.tell() - mask_len - 4)
        out = compose(sheet, selected, stop)
        alpha = out.getchannel("A")
        matte = Image.new("RGB", sheet.size, "white")
        matte.paste(out, mask=alpha)
        f.write(b"\0\0")
        for plane in (*matte.split(), alpha):
            check(stop)
            f.write(plane.tobytes())
        if f.tell() >= 2**31:
            raise ValueError("超过 PSD v1 的 2 GiB 限制")
