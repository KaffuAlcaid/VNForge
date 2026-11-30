from __future__ import annotations

from io import BytesIO
from struct import Struct

import numpy as np
from PIL import Image

from ..media import validate_size

U32 = Struct("<I")


class Reader:
    def __init__(self, source):
        self.stream = (
            BytesIO(source)
            if isinstance(source, (bytes, memoryview, bytearray))
            else source
        )

    def take(self, n):
        if n > 256 * 1024**2:
            raise ValueError("TLG 数据块过大")
        data = self.stream.read(n)
        if len(data) != n:
            raise ValueError("TLG 数据不完整")
        return data

    def u32(self):
        return U32.unpack(self.take(4))[0]


class SlidingWindow:
    """The on-disk indices are absolute slots within a 4096-byte cyclic dictionary."""

    def __init__(self, initial=bytes(4096)):
        self.history = initial
        self.slot = 0

    def expand(self, data, size):
        buf = bytearray(self.history)
        end = 4096 + size
        i = 0
        while i < len(data):
            flags = data[i]
            i += 1
            if not flags and i + 8 <= len(data):
                buf.extend(data[i : i + 8])
                i += 8
            else:
                for bit in range(8):
                    if i >= len(data):
                        break
                    if flags & (1 << bit):
                        if i + 2 > len(data):
                            raise ValueError("不完整的 LZ 引用")
                        lo, hi = data[i : i + 2]
                        i += 2
                        length = (hi >> 4) + 3
                        if length == 18:
                            if i >= len(data):
                                raise ValueError("缺少 LZ 长度")
                            length += data[i]
                            i += 1
                        src = lo | ((hi & 15) << 8)
                        distance = (self.slot + len(buf) - src) & 4095 or 4096
                        start = len(buf) - distance
                        pattern = buf[start : start + min(length, distance)]
                        buf.extend(
                            (pattern * ((length + len(pattern) - 1) // len(pattern)))[
                                :length
                            ]
                        )
                    else:
                        buf.append(data[i])
                        i += 1
            if len(buf) > end:
                raise ValueError("LZ 数据超过声明大小")
        if len(buf) != end:
            raise ValueError("LZ 解码长度与图层不符")
        self.history = buf[-4096:]
        self.slot = (self.slot + size) & 4095
        return memoryview(buf)[4096:]


def _v5(r, tick):
    channels = r.take(1)[0]
    w, h, rows = r.u32(), r.u32(), r.u32()
    validate_size((w, h))
    if channels not in (3, 4) or not rows:
        raise ValueError("无效的 TLG5 头")
    r.take(4 * ((h + rows - 1) // rows))
    image = np.empty((h, w, 4), np.uint8)
    window = SlidingWindow()
    for y in range(0, h, rows):
        tick()
        block = image[y : y + rows]
        count = len(block) * w
        for plane in (2, 1, 0, 3)[:channels]:
            raw = r.take(1)[0]
            payload = r.take(r.u32())
            if raw == 0:
                payload = window.expand(payload, count)
            if len(payload) != count:
                raise ValueError("无效的 TLG5 通道长度")
            block[:, :, plane] = np.frombuffer(payload, np.uint8).reshape(-1, w)
        block[:, :, 0] += block[:, :, 1]
        block[:, :, 2] += block[:, :, 1]
        values = block[:, :, :channels]
        np.add.accumulate(values, axis=1, dtype=np.uint8, out=values)
        if y:
            values[0] += image[y - 1, :, :channels]
        np.add.accumulate(values, axis=0, dtype=np.uint8, out=values)
        if channels == 3:
            block[:, :, 3] = 255
    return Image.fromarray(image)


_BINS = (
    (3, 7, 15, 27, 63, 108, 223, 448, 130),
    (3, 5, 13, 24, 51, 95, 192, 384, 257),
    (2, 5, 12, 21, 39, 86, 155, 320, 384),
    (2, 3, 9, 18, 33, 61, 129, 258, 511),
)
_RICE = [bytes(k for k, n in enumerate(row) for _ in range(n)) for row in _BINS]
_FILTER_DICT = bytes(
    v for i in range(32) for j in range(16) for v in (i, i, i, i, j, j, j, j)
)


def _residuals(data, nbits, count):
    if not nbits:
        raise ValueError("空的 TLG6 熵编码块")
    data += bytes(8)  # padding for little-endian word lookahead, not consumable bits
    pos, done, acc, phase = 1, 0, 0, 3
    literal = data[0] & 1
    out = bytearray(count)
    word = U32.unpack_from
    while done < count:
        val = word(data, pos // 8)[0] >> (pos % 8)
        if not val:
            raise ValueError("无效的 TLG6 游程")
        bits = (val & -val).bit_length() - 1
        pos += bits + 1
        run = (1 << bits) + ((word(data, pos // 8)[0] >> (pos % 8)) & ((1 << bits) - 1))
        pos += bits
        end = done + run
        if end > count or pos > nbits:
            raise ValueError("TLG6 游程越界")
        if literal:
            while done < end:
                val = word(data, pos // 8)[0] >> (pos % 8)
                if val:
                    q = (val & -val).bit_length() - 1
                    pos += q + 1
                else:
                    q = data[pos // 8 + 4]
                    pos = (pos // 8 + 5) * 8
                if pos > nbits or acc >= 1024:
                    raise ValueError("无效的 TLG6 Rice 编码")
                k = _RICE[phase][acc]
                code = (q << k) | (
                    (word(data, pos // 8)[0] >> (pos % 8)) & ((1 << k) - 1)
                )
                pos += k
                if pos > nbits or code > 255:
                    raise ValueError("TLG6 残差越界")
                mag = code // 2
                out[done] = (mag + 1 if code & 1 else -mag - 1) & 255
                acc += mag
                phase -= 1
                if phase < 0:
                    phase = 3
                    acc //= 2
                done += 1
        done = end
        literal ^= 1
    return np.frombuffer(out, np.uint8)


# Additive decorrelation steps in B,G,R order. Each addition uses the
# result of the preceding step, modulo 256.
_COLOR = (
    (),
    ((2, 1), (0, 1)),
    ((1, 0), (2, 1)),
    ((1, 2), (0, 1)),
    ((0, 2), (1, 0), (2, 1)),
    ((0, 2), (1, 0)),
    ((0, 1),),
    ((1, 0),),
    ((2, 1),),
    ((2, 0), (1, 2), (0, 1)),
    ((0, 2), (1, 2)),
    ((2, 0), (1, 0)),
    ((2, 0), (1, 2)),
    ((0, 1), (2, 0), (1, 2)),
    ((1, 2), (0, 1), (2, 0)),
    ((1, 0), (1, 0), (2, 0), (2, 0)),
)


def _v6(r, tick):
    channels, flags, color, external = r.take(4)
    w, h, max_bits = r.u32(), r.u32(), r.u32()
    validate_size((w, h))
    if channels not in (1, 3, 4) or flags or color or external:
        raise ValueError("不支持的 TLG6 编码参数")
    bx, by = (w + 7) // 8, (h + 7) // 8
    filters = np.frombuffer(
        SlidingWindow(_FILTER_DICT).expand(r.take(r.u32()), bx * by), np.uint8
    ).reshape(by, bx)
    if filters.max() > 31:
        raise ValueError("无效的 TLG6 预测类型")
    residual = np.empty((h, w, channels), np.uint8)
    x = np.arange(w)
    widths = np.minimum(w - (x // 8) * 8, 8)
    for y in range(0, h, 8):
        tick()
        rows = min(8, h - y)
        dy = np.arange(rows)[:, None]
        # Block columns alternate vertical direction; odd image rows run backwards.
        index = (
            (x // 8) * rows * 8
            + np.where(x // 8 % 2, rows - 1 - dy, dy) * widths
            + np.where(dy % 2, widths - 1 - x % 8, x % 8)
        )
        patch = residual[y : y + rows]
        for c in range(channels):
            n = r.u32()
            if n >> 30 or n > max_bits:
                raise ValueError("不支持或无效的 TLG6 位流")
            patch[:, :, c] = _residuals(r.take((n + 7) // 8), n, rows * w)[index]
        if channels > 1:
            types = filters[y // 8, x // 8] >> 1
            for f in np.unique(types):
                if not f:
                    continue
                mask = types == f
                subset = patch[:, mask, :]
                for dst, src in _COLOR[f]:
                    subset[:, :, dst] += subset[:, :, src]
                patch[:, mask, :] = subset
    # Pixels on an anti-diagonal depend only on earlier diagonals. This
    # vectorizes both predictors without breaking carry dependencies at tiles.
    canvas = np.zeros((h + 1, w + 1, channels), np.uint8)
    for d in range(h + w - 1):
        if d % 128 == 0:
            tick()
        ys = np.arange(max(0, d - w + 1), min(d + 1, h))
        xs = d - ys
        left = canvas[ys + 1, xs].astype(np.int16)
        up = canvas[ys, xs + 1].astype(np.int16)
        corner = canvas[ys, xs].astype(np.int16)
        med = left + up - np.clip(corner, np.minimum(left, up), np.maximum(left, up))
        avg = (left + up + 1) // 2
        pred = np.where((filters[ys // 8, xs // 8] & 1)[:, None], avg, med)
        canvas[ys + 1, xs + 1] = pred + residual[ys, xs]
    data = canvas[1:, 1:]
    if channels == 1:
        return Image.fromarray(data[:, :, 0]).convert("RGBA")
    rgba = np.empty((h, w, 4), np.uint8)
    rgba[:, :, :3] = data[:, :, 2::-1]
    rgba[:, :, 3] = data[:, :, 3] if channels == 4 else 255
    return Image.fromarray(rgba)


def decode_tlg(source, *, tick=lambda: None):
    """Read bytes or a binary file-like object; ignore SDS metadata after its payload."""
    r = Reader(source)
    sig = r.take(11)
    if sig == b"TLG0.0\0sds\x1a":
        r = Reader(r.take(r.u32()))
        sig = r.take(11)
    if sig == b"TLG5.0\0raw\x1a":
        return _v5(r, tick)
    if sig == b"TLG6.0\0raw\x1a":
        return _v6(r, tick)
    raise ValueError("无法识别 TLG 图像头")
