"""Small expression proofs in canvas coordinates; full-resolution export stays independent."""

from PIL import Image
from .media import check


def face_preview(sheet, target, fixed, stop, tiles):
    face = sheet.layers[target]
    w, h = face.asset.size
    x, y = face.x, face.y
    focus = getattr(face.asset, "focus_bounds", None)
    if focus and (bounds := focus()):
        left, top, right, bottom = bounds
        x += left
        y += top
        w = right - left
        h = bottom - top
    side = max(52, round(max(w * 1.68, h * 1.65, min(sheet.size) * 0.20)))
    cx = x + w * 0.5
    cy = y + h * 0.38
    x0, y0 = round(cx - side / 2), round(cy - side / 2)
    # Keep the on-screen proof bounded, even for an unusually large full-frame expression.
    edge = min(224, side)
    out = Image.new("RGBA", (edge, edge))
    for i in sorted((*fixed, target)):
        check(stop)
        l = sheet.layers[i]
        lw, lh = l.asset.size
        x = max(x0, l.x, 0)
        y = max(y0, l.y, 0)
        right = min(x0 + side, l.x + lw, sheet.size[0])
        bottom = min(y0 + side, l.y + lh, sheet.size[1])
        if right <= x or bottom <= y:
            continue
        box = (x - l.x, y - l.y, right - l.x, bottom - l.y)
        dx, dy = round((x - x0) * edge / side), round((y - y0) * edge / side)
        size = (
            round((right - x0) * edge / side) - dx,
            round((bottom - y0) * edge / side) - dy,
        )
        if min(size) < 1:
            continue
        key = (l.asset.thumb, box, size, l.opacity)
        chip = tiles.get(key)
        if chip is None:
            with l.asset.open_image() as im:
                chip = im.crop(box).resize(size, Image.Resampling.LANCZOS)
            if l.opacity != 255:
                chip.putalpha(
                    chip.getchannel("A").point(
                        [round(v * l.opacity / 255) for v in range(256)]
                    )
                )
            if i != target:
                tiles[key] = chip
        if getattr(l, "replace", False) and l.opacity == 255:
            out.paste(chip, (dx, dy))
        else:
            out.alpha_composite(chip, (dx, dy))
    return out
