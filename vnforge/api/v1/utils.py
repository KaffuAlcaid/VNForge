"""Reusable reverse-engineering and image utilities for VNForge API v1 plugins."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
from io import BytesIO
import os
from pathlib import Path
import struct
import tempfile
from typing import BinaryIO, Literal

import numpy as np
from PIL import Image

from ...decoders.tlg import decode_tlg as _internal_decode_tlg
from ...export import compose as _internal_compose
from ...media import decode as _internal_decode_text, validate_size
from .model import MemoryImageSource, LayerSpec, SheetSpec


def decode_text(data: bytes, *, prefix: bool = False) -> str:
    """Auto-detect and decode UTF-8 / UTF-16 / CP932 / GB18030 and KiriKiri scrambled text."""
    return _internal_decode_text(data, prefix=prefix)


def decode_tlg(source: bytes | BinaryIO) -> Image.Image:
    """Decode a KiriKiri TLG0 / TLG5 / TLG6 image stream into a PIL RGBA Image."""
    if isinstance(source, (bytes, bytearray, memoryview)):
        return _internal_decode_tlg(BytesIO(source))
    return _internal_decode_tlg(source)


def compose_sheet(
    sheet: SheetSpec,
    selected_indices: Sequence[int] | None = None,
    *,
    trim: bool = False,
) -> Image.Image:
    """Composite a SheetSpec using VNForge's standard blending & replace engine."""
    from . import translate_sheet_spec
    from threading import Event

    internal = translate_sheet_spec(sheet)
    ids = tuple(selected_indices) if selected_indices is not None else tuple(internal.defaults())
    return _internal_compose(internal, ids, Event(), trim=trim)


def bake_diff_layers(
    character: str,
    pose_name: str,
    base_name: str,
    base_image: Image.Image,
    expression_frames: Mapping[str, Image.Image],
    *,
    base_group: tuple[str, ...] = ("底图",),
    diff_group: tuple[str, ...] = ("表情",),
    padding: int = 2,
) -> SheetSpec:
    """Convert rendered full-character animation states (e.g. E-mote / Live2D / Spine)
    into a static VNForge SheetSpec with 1 full base layer + minimal rectangular diff patches.

    Uses ``replace=True`` on each diff patch so switching expressions reproduces 100%
    bit-exact pixels of the original rendered frame without carving holes in the base body.
    """
    base_rgba = base_image.convert("RGBA")
    cw, ch = base_rgba.size
    validate_size((cw, ch))
    base_arr = np.asarray(base_rgba, dtype=np.uint8)

    layers: list[LayerSpec] = [
        LayerSpec(
            name=base_name,
            source=MemoryImageSource(f"{pose_name}_{base_name}.png", (cw, ch), lambda im=base_rgba: im.copy()),
            group=base_group,
            x=0,
            y=0,
            visible=True,
            rank=0,
        )
    ]

    # Compute per-expression bounding boxes and a fallback default face box
    diffs: list[tuple[str, tuple[int, int, int, int], Image.Image]] = []
    union_box: list[int] | None = None

    for expr_label, frame_im in expression_frames.items():
        fr_rgba = frame_im.convert("RGBA")
        if fr_rgba.size != (cw, ch):
            raise ValueError(
                f"表情帧 {expr_label} 尺寸 {fr_rgba.size} 与底图 {(cw, ch)} 不一致"
            )
        fr_arr = np.asarray(fr_rgba, dtype=np.uint8)
        changed = np.any(fr_arr != base_arr, axis=-1)
        ys, xs = np.nonzero(changed)
        if len(xs) == 0:
            # Identical to base frame
            diffs.append((expr_label, (0, 0, 0, 0), base_rgba))
            continue
        x1 = max(0, int(xs.min()) - padding)
        y1 = max(0, int(ys.min()) - padding)
        x2 = min(cw, int(xs.max()) + 1 + padding)
        y2 = min(ch, int(ys.max()) + 1 + padding)
        box = (x1, y1, x2, y2)
        if union_box is None:
            union_box = [x1, y1, x2, y2]
        else:
            union_box = [
                min(union_box[0], x1),
                min(union_box[1], y1),
                max(union_box[2], x2),
                max(union_box[3], y2),
            ]
        diffs.append((expr_label, box, fr_rgba.crop(box)))

    if not diffs:
        return SheetSpec(character=character, name=pose_name, size=(cw, ch), layers=layers)

    default_box = tuple(union_box) if union_box is not None else (0, 0, min(cw, 224), min(ch, 224))
    dx1, dy1, dx2, dy2 = default_box
    default_crop = base_rgba.crop(default_box)

    # Card 0 in diff_group represents the base expression
    layers.append(
        LayerSpec(
            name=base_name,
            source=MemoryImageSource(
                f"{pose_name}_{base_name}_face.png",
                (dx2 - dx1, dy2 - dy1),
                lambda im=default_crop: im.copy(),
            ),
            group=diff_group,
            x=dx1,
            y=dy1,
            visible=True,
            replace=True,
            rank=1,
        )
    )

    for idx, (expr_label, box, patch_im) in enumerate(diffs, 2):
        if box == (0, 0, 0, 0):
            layers.append(
                LayerSpec(
                    name=expr_label,
                    source=MemoryImageSource(
                        f"{pose_name}_{expr_label}_face.png",
                        (dx2 - dx1, dy2 - dy1),
                        lambda im=default_crop: im.copy(),
                    ),
                    group=diff_group,
                    x=dx1,
                    y=dy1,
                    visible=False,
                    replace=True,
                    rank=idx,
                )
            )
        else:
            x1, y1, x2, y2 = box
            layers.append(
                LayerSpec(
                    name=expr_label,
                    source=MemoryImageSource(
                        f"{pose_name}_{expr_label}.png",
                        (x2 - x1, y2 - y1),
                        lambda im=patch_im: im.copy(),
                    ),
                    group=diff_group,
                    x=x1,
                    y=y1,
                    visible=False,
                    replace=True,
                    rank=idx,
                )
            )

    return SheetSpec(character=character, name=pose_name, size=(cw, ch), layers=layers)


def pe_architecture(path: Path) -> Literal["x86", "x64"] | None:
    """Detect whether a Windows PE (.exe / .dll) is 32-bit ('x86') or 64-bit ('x64')."""
    try:
        with Path(path).open("rb") as f:
            mz = f.read(64)
            if len(mz) < 64 or mz[:2] != b"MZ":
                return None
            pe_off = struct.unpack_from("<I", mz, 0x3C)[0]
            f.seek(pe_off)
            sig = f.read(6)
            if len(sig) < 6 or sig[:4] != b"PE\x00\x00":
                return None
            machine = struct.unpack_from("<H", sig, 4)[0]
            if machine == 0x014C:
                return "x86"
            if machine == 0x8664:
                return "x64"
    except OSError:
        return None
    return None


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of a file."""
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Atomically write ``data`` to ``path`` using a same-directory temp file."""
    dst = Path(path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".vnf-", dir=dst.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_name, dst)
    finally:
        Path(tmp_name).unlink(missing_ok=True)
