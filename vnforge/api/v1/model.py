"""Data models and lazy image sources for VNForge Plugin API v1."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import KW_ONLY, dataclass, field
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path

from PIL import Image

from ...media import validate_size


class ImageSource:
    """Base protocol for lazy RGBA image providers in VNForge API v1."""

    label_path: Path
    size: tuple[int, int]

    def open_image(self) -> Image.Image:
        raise NotImplementedError

    def open_thumb(self) -> Image.Image:
        im = self.open_image()
        box = im.getchannel("A").getbbox()
        if box and box != (0, 0, *im.size):
            im = im.crop(box)
        im.thumbnail((224, 224), Image.Resampling.LANCZOS)
        return im


@dataclass(frozen=True)
class FileImageSource(ImageSource):
    """Lazy image backed by an on-disk raster file (PNG/WebP/BMP/JPEG)."""

    path: Path
    size: tuple[int, int] = (0, 0)
    thumb_path: Path | None = None

    def __post_init__(self) -> None:
        p = Path(self.path)
        object.__setattr__(self, "path", p)
        if self.size == (0, 0):
            with Image.open(p) as im:
                validate_size(im.size)
                object.__setattr__(self, "size", im.size)
        else:
            validate_size(self.size)

    @property
    def label_path(self) -> Path:
        return self.path

    def open_image(self) -> Image.Image:
        with Image.open(self.path) as im:
            return im.convert("RGBA")

    def open_thumb(self) -> Image.Image:
        if self.thumb_path is not None and Path(self.thumb_path).is_file():
            with Image.open(self.thumb_path) as im:
                return im.convert("RGBA")
        return super().open_thumb()


@lru_cache(maxsize=48)
def _cached_slice_decode(
    archive: Path,
    stamp: int,
    offset: int,
    length: int,
    decoder: Callable[[bytes], Image.Image | bytes] | None,
) -> Image.Image:
    if archive.stat().st_mtime_ns != stamp:
        raise ValueError("封包文件已变更，请重新打开游戏")
    with archive.open("rb") as f:
        f.seek(offset)
        raw = f.read(length)
    if decoder is not None:
        decoded = decoder(raw)
        if isinstance(decoded, Image.Image):
            return decoded.convert("RGBA")
        raw = decoded
    with Image.open(BytesIO(raw)) as im:
        return im.convert("RGBA")


@dataclass(frozen=True)
class ArchiveSliceSource(ImageSource):
    """Zero-extraction slice inside an archive file, decoded on demand with LRU caching."""

    archive: Path
    offset: int
    length: int
    size: tuple[int, int]
    virtual_name: str = ""
    decoder: Callable[[bytes], Image.Image | bytes] | None = None
    stamp: int = 0

    def __post_init__(self) -> None:
        arc = Path(self.archive)
        object.__setattr__(self, "archive", arc)
        validate_size(self.size)
        if not self.stamp and arc.is_file():
            object.__setattr__(self, "stamp", arc.stat().st_mtime_ns)

    @property
    def label_path(self) -> Path:
        vname = self.virtual_name or f"slice_{self.offset}_{self.length}.png"
        return self.archive.parent / self.archive.stem / vname

    def open_image(self) -> Image.Image:
        return _cached_slice_decode(
            self.archive,
            self.stamp,
            self.offset,
            self.length,
            self.decoder,
        ).copy()


@dataclass(frozen=True)
class CroppedImageSource(ImageSource):
    """Sub-rectangle of another ImageSource, optionally masked by another source's alpha."""

    base: ImageSource
    crop_box: tuple[int, int, int, int]
    virtual_name: str = ""
    alpha_mask_source: ImageSource | None = None
    alpha_mask_box: tuple[int, int, int, int] | None = None

    @property
    def size(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.crop_box
        return (x2 - x1, y2 - y1)

    @property
    def label_path(self) -> Path:
        if self.virtual_name:
            return self.base.label_path.parent / self.virtual_name
        x1, y1, x2, y2 = self.crop_box
        return self.base.label_path.with_name(
            f"{self.base.label_path.stem}_{x1}_{y1}_{x2}_{y2}.png"
        )

    def open_image(self) -> Image.Image:
        out = self.base.open_image().crop(self.crop_box)
        if self.alpha_mask_source is not None:
            mask_im = self.alpha_mask_source.open_image()
            if self.alpha_mask_box is not None:
                mask_im = mask_im.crop(self.alpha_mask_box)
            if mask_im.size == out.size:
                out.putalpha(mask_im.getchannel("A"))
        return out


@dataclass(frozen=True)
class CachedImageSource(ImageSource):
    """Renders once via ``render_fn`` and persists losslessly to ``cache_png`` for instant reuse."""

    cache_png: Path
    size: tuple[int, int]
    render_fn: Callable[[], Image.Image]

    def __post_init__(self) -> None:
        object.__setattr__(self, "cache_png", Path(self.cache_png))
        validate_size(self.size)

    @property
    def label_path(self) -> Path:
        return self.cache_png

    def open_image(self) -> Image.Image:
        if self.cache_png.is_file():
            try:
                with Image.open(self.cache_png) as im:
                    return im.convert("RGBA")
            except OSError:
                self.cache_png.unlink(missing_ok=True)
        rgba = self.render_fn().convert("RGBA")
        validate_size(rgba.size)
        self.cache_png.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_png.with_name(
            f".tmp-{os.getpid()}-{id(self)}-{self.cache_png.name}"
        )
        try:
            rgba.save(tmp, "PNG", compress_level=1)
            os.replace(tmp, self.cache_png)
        except OSError:
            tmp.unlink(missing_ok=True)
        return rgba


@dataclass(frozen=True)
class MemoryImageSource(ImageSource):
    """In-memory procedural/dynamic RGBA image provider."""

    name: str
    size: tuple[int, int]
    render_fn: Callable[[], Image.Image]

    def __post_init__(self) -> None:
        validate_size(self.size)

    @property
    def label_path(self) -> Path:
        return Path(self.name)

    def open_image(self) -> Image.Image:
        return self.render_fn().convert("RGBA")


@dataclass(frozen=True)
class ProbeResult:
    """Bid score returned during the Probe phase (1..100). Higher score wins."""

    score: int
    label: str = ""
    containers: tuple[Path, ...] = ()
    detail: str = ""


@dataclass(frozen=True)
class LayerSpec:
    """Public layer descriptor in API v1. New fields are strictly keyword-only with defaults."""

    name: str
    source: ImageSource
    group: tuple[str, ...] = ("原图",)
    _: KW_ONLY
    x: int = 0
    y: int = 0
    opacity: int = 255
    visible: bool = True
    replace: bool = False
    rank: int | None = None
    match: str = "插件"
    focus_box: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class VariantSpec:
    """Outfit & camera-scale variant descriptor under a single Pose SheetSpec."""

    outfit: str
    sheet: SheetSpec
    _: KW_ONLY
    scale: str = "标准"


@dataclass
class SheetSpec:
    """Public canvas/pose descriptor in API v1."""

    character: str
    name: str
    size: tuple[int, int]
    layers: Sequence[LayerSpec] = field(default_factory=tuple)
    _: KW_ONLY
    source: Path | None = None
    variants: Sequence[VariantSpec] = field(default_factory=tuple)


@dataclass(frozen=True)
class SingleExportRequest:
    """Payload passed to ExporterPlugin.export_single()."""

    destination: Path
    character: str
    pose_name: str
    canvas_size: tuple[int, int]
    selected_indices: tuple[int, ...]
    trim: bool
    _compose_fn: Callable[[bool], Image.Image] = field(repr=False)
    _sheet_obj: object = field(default=None, repr=False)

    def compose(self, *, trim: bool | None = None) -> Image.Image:
        """Render the currently selected layer stack into a single RGBA PIL Image."""
        use_trim = self.trim if trim is None else trim
        return self._compose_fn(use_trim)

    @property
    def active_layers(self) -> list[tuple[str, tuple[str, ...], int, int, int, bool, Image.Image]]:
        """Return [(name, group, x, y, opacity, replace, rgba_image), ...] bottom-to-top."""
        out = []
        if self._sheet_obj is None:
            return out
        for idx in self.selected_indices:
            l = self._sheet_obj.layers[idx]
            with l.asset.open_image() as im:
                out.append((l.name, l.group, l.x, l.y, l.opacity, getattr(l, "replace", False), im.convert("RGBA")))
        return out


@dataclass(frozen=True)
class BatchExportRequest:
    """Payload passed to ExporterPlugin.export_batch()."""

    output_dir: Path
    items: Sequence[SingleExportRequest]
    trim: bool
