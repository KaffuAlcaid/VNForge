"""Resolve game installations, archives, and loose artwork without inspecting save slots."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import zlib

from .decoders.xp3 import XP3_MAGIC, read_xp3_index
from .media import check, data_root, folder_tag, sanitize_folder_name, sniff, unpacked_dir
from .plugins.dynamic_kirikiri import pe32
from .plugins.static_cli import static_cache_ready, static_decoder

XP3 = XP3_MAGIC
RASTER = {"PNG", "JPEG", "BMP", "WEBP", "TLG0", "TLG5", "TLG6"}
ARCHIVES = {".arc", ".pfs", ".paz", ".xp3", ".pak", ".pac", ".npa", ".pck", ".dat", ".zip"}
GENERIC_GAME_SUBDIRS = {
    "game",
    "games",
    "bin",
    "app",
    "data",
    "files",
    "gamedata",
    "krkr",
}
SKIP = {
    "directx",
    "redist",
    "_commonredist",
    "system volume information",
    "$recycle.bin",
    "node_modules",
    "__pycache__",
    "extractor_log",
    "extractkey_output",
    "stringhashdumper_output",
    "stringhash",
    "log",
}


def gal_folder_name(root: Path) -> str:
    """Resolve the folder name of the galgame installation itself."""
    p = root.resolve()
    dr = data_root().resolve()
    if p != dr and p.is_relative_to(dr):
        rel = p.relative_to(dr).parts
        if rel and rel[0] not in ("_shared", "settings.ini"):
            return sanitize_folder_name(rel[0])

    if p.is_file():
        p = p.parent

    for ancestor in (p, *p.parents):
        if (
            ancestor.name.casefold() in ("extractor_output", "vnforge_output")
            and ancestor.parent.name
        ):
            p = ancestor.parent
            break

    if p.name.casefold() in ("bst", "ev", "cg", "hcg"):
        if p.parent.name.casefold() == "grp":
            p = (
                p.parent.parent.parent
                if p.parent.parent.name.casefold() == "advdata"
                and p.parent.parent.parent.name
                else p.parent.parent
            )
        elif p.parent.name:
            p = p.parent
    elif p.name.casefold() == "g00" and p.parent.name:
        p = p.parent

    cur = p
    for _ in range(3):
        try:
            has_install_marker = any(
                f.is_file()
                and f.suffix.lower() in {".exe", ".xp3", ".pfs", ".arc", ".pak", ".pac", ".npa", ".bin"}
                for f in cur.iterdir()
            )
        except OSError:
            has_install_marker = False
        if has_install_marker:
            p = cur
            break
        if not cur.parent or cur.parent == cur or not cur.parent.name:
            break
        cur = cur.parent

    if p.name.casefold() in GENERIC_GAME_SUBDIRS and p.parent.name:
        p = p.parent

    return folder_tag(p)


def save_component(name: str) -> bool:
    if re.fullmatch(r"(?:save(?:data|game)?s?|backup)(?:[ _.-].*|\d+)?", name, re.I):
        return True
    return any(tok in name for tok in ("存档", "セーブ", "原版备份"))


def ignored(name: str, full_path: Path | None = None) -> bool:
    if name.startswith(".") or name.casefold() in SKIP or save_component(name):
        return True
    if full_path is not None:
        try:
            rp = full_path.resolve()
            dr = data_root().resolve()
            if rp.is_relative_to(dr):
                parts = rp.relative_to(dr).parts
                if len(parts) >= 2 and parts[1].casefold() in ("cache", "maps"):
                    return True
        except OSError:
            pass
    return False


def children(root: Path) -> list[Path]:
    return sorted(
        (
            p
            for p in root.iterdir()
            if not ignored(p.name, p)
            and not p.is_symlink()
            and not getattr(p, "is_junction", lambda: False)()
        ),
        key=lambda p: p.name.casefold(),
    )


@dataclass
class Source:
    kind: str
    path: Path
    games: tuple[Path, ...] = ()
    archives: tuple[Path, ...] = ()
    choices: tuple[Source, ...] = ()
    containers: tuple = ()
    selected_name: str = ""
    asset_mode: str = "sprite"
    plugin_id: str = ""
    reader_index: int = 0


def _plugin_source(hit, target: Path, tag: str, asset_mode: str) -> Source:
    mode, rec, reader, result = hit
    readers = rec.archives if mode == "ext_archive" else rec.decoders
    return Source(
        mode, target, containers=result.containers or (target,), selected_name=tag,
        asset_mode=asset_mode, plugin_id=rec.manifest.id, reader_index=readers.index(reader),
    )


def head(p: Path) -> bytes:
    try:
        with p.open("rb") as f:
            return f.read(64)
    except OSError:
        return b""


def has_sig(p: Path) -> bool:
    return p.with_name(p.name + ".sig").is_file()


def archive_score(p: Path, asset_mode: str = "sprite"):
    s = p.stem.casefold()
    non_art = {
        "bgm",
        "voice",
        "music",
        "sound",
        "script",
        "scene",
        "autoload",
        "se",
        "fonts",
        "video",
        "movie",
        "bgimage",
    }
    if asset_mode == "cg":
        return (
            s == "evimage",
            any(k in s for k in ("evimage", "event", "hcg", "cg", "still", "ev")),
            s in {"graphic", "graphics"},
            s not in (non_art | {"fgimage"}),
            s == "data",
            has_sig(p),
        )
    return (
        s in {"fgimage", "char", "chara"},
        any(
            k in s
            for k in (
                "fgimage",
                "standing",
                "tachie",
                "chara",
                "char",
                "parts",
                "bust",
                "sprite",
                "立绘",
                "立ち絵",
            )
        ),
        s in {"graphic", "graphics"},
        s not in (non_art | {"evimage"}),
        s == "data",
        has_sig(p),
    )


def game_score(p: Path, root: Path):
    stem = re.sub(r"[\W_]", "", p.stem.casefold())
    folder = re.sub(r"[\W_]", "", root.name.casefold())
    has_steam_dll = any(
        (root / dll).is_file() for dll in ("steam_api.dll", "steam_api64.dll")
    )
    is_playable_override = bool(
        re.search(
            r"(?:^|[_ .-])(?:crack|nodrm|chs|cn|patched|launch)$",
            p.stem,
            re.I,
        )
    )
    return (
        has_steam_dll and is_playable_override,
        has_sig(p),
        is_playable_override,
        stem == folder,
        -len(p.name),
    )


def circus(root: Path, stop, asset_mode: str = "sprite"):
    if asset_mode == "cg":
        targets = (
            ("advdata", "grp", "ev"),
            ("advdata", "grp", "cg"),
            ("advdata", "grp", "hcg"),
            ("advdata", "grp", "bg"),
            ("grp", "ev"),
            ("grp", "cg"),
            ("grp", "bg"),
            ("ev",),
            ("cg",),
            (),
        )
        direct_names = {"ev", "cg", "hcg", "bg"}
    else:
        targets = (("advdata", "grp", "bst"), ("grp", "bst"), ("bst",), ())
        direct_names = {"bst"}

    for prefix in targets:
        if not prefix and root.name.casefold() not in direct_names:
            continue
        folder = root
        for part in prefix:
            folder = next(
                (
                    p
                    for p in children(folder)
                    if p.name.casefold() == part and p.is_dir()
                ),
                None,
            )
            if folder is None:
                break
        if folder:
            is_bg_dir = folder.name.casefold() == "bg"
            members = []
            cutins = []
            for p in children(folder):
                check(stop)
                if not p.is_file():
                    continue
                if is_bg_dir and p.stem.lower().startswith(("bg", "map_", "black", "white")):
                    continue
                sig = head(p)[:4]
                if sig == b"CRXB":
                    members.append(p)
                elif sig == b"CRXG":
                    (
                        cutins
                        if re.fullmatch(r"cut\d+[a-z]*", p.stem, re.I)
                        else members
                    ).append(p)
            if members or cutins:
                return Source(
                    "circus",
                    root,
                    containers=tuple(members or cutins),
                    asset_mode=asset_mode,
                )
    return None


def g00_files(folder: Path, stop) -> tuple[Path, ...]:
    found = []
    for p in children(folder):
        check(stop)
        if p.is_file() and p.suffix.lower() == ".g00":
            found.append(p)
    return tuple(found)


def pfs_source(path: Path, origin: Path, stop, asset_mode: str = "sprite"):
    from .decoders.artemis import volumes

    main = path.with_suffix("") if re.fullmatch(r"\.\d{3}", path.suffix) else path
    if parts := volumes(main, stop, asset_mode):
        return Source("artemis", origin, containers=parts, asset_mode=asset_mode)
    return None


def _has_raster_files(folder: Path, stop) -> bool:
    from .intake import files

    if not folder.is_dir() or folder.is_symlink():
        return False
    return any(sniff(head(f)) in RASTER for f in files(folder, stop))


def hx_archive(p: Path) -> bool:
    try:
        with p.open("rb") as f:
            f.seek(11)
            pos = int.from_bytes(f.read(8), "little")
            f.seek(pos)
            flag = f.read(1)
            if flag == b"\x80":
                f.seek(8, 1)
                pos = int.from_bytes(f.read(8), "little")
                f.seek(pos)
                flag = f.read(1)
            if flag == b"\x01":
                f.read(16)
                header = zlib.decompressobj().decompress(f.read(4096), 64)
            elif flag == b"\x00":
                f.read(8)
                header = f.read(64)
            else:
                return False
            return header.startswith((b"Hxv4", b"HXv4", b"hxv4"))
    except (ValueError, OverflowError, OSError, zlib.error):
        return False


def _xp3_needs_dynamic(archive: Path, games: list[Path]) -> bool:
    known_static = any(p.name.casefold() == "dracuriot.exe" for p in games)
    if known_static:
        return False
    if hx_archive(archive):
        return True
    try:
        state, _ = read_xp3_index(archive)
    except (OSError, ValueError):
        return has_sig(archive) or bool(games)
    return state in ("hxv4", "encrypted")


def installation(
    root: Path,
    stop,
    selected: Path | None = None,
    name_hint: str = "",
    asset_mode: str = "sprite",
):
    tag = name_hint or gal_folder_name(root)
    if selected is None:
        from .loader import MANAGER

        if hit := MANAGER.probe_best(root, asset_mode, stop, min_score=85):
            return _plugin_source(hit, root, tag, asset_mode)
    if selected is None and (s := circus(root, stop, asset_mode)):
        s.selected_name = tag
        return s
    archives: list[Path] = []
    games: list[Path] = []
    other: list[Path] = []
    native: list[Path] = []
    bgi: list[Path] = []
    escude_bins: list[Path] = []
    fvp_bins: list[Path] = []
    npa_files: list[Path] = []
    hypack_paks: list[Path] = []
    softpal_pacs: list[Path] = []
    pna = []
    loose_g00: list[Path] = []
    if selected is None:
        sub = next(
            (p for p in children(root) if p.name.casefold() == "g00" and p.is_dir()),
            None,
        )
        if sub or root.name.casefold() == "g00":
            if found := g00_files(sub or root, stop):
                return Source(
                    "g00",
                    root,
                    containers=found,
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
    for p in children(root):
        check(stop)
        if not p.is_file():
            continue
        suffix = p.suffix.lower()
        if suffix == ".exe" and not re.search(
            r"unins|bootstrap|patch|setup|crash|report|チェック|config", p.stem, re.I
        ):
            try:
                if pe32(p):
                    games.append(p)
            except OSError:
                pass
        else:
            b = head(p)
            if b.startswith(XP3):
                archives.append(p)
            elif selected is None and b.startswith(b"pf8") and (
                suffix == ".pfs" or (
                    asset_mode == "cg" and re.search(r"\.pfs\.\d{3}$", p.name, re.I)
                    and not head(p.with_suffix("")).startswith(b"pf8")
                )
            ):
                if s := pfs_source(p, root, stop, asset_mode):
                    s.selected_name = tag
                    return s
                other.append(p)
            elif b.startswith(b"PNAP") and selected is None:
                from .decoders.advhd import loose

                pna.append(loose(p))
            elif suffix == ".g00" or (
                not suffix and b[:1] in (b"\x00", b"\x01", b"\x02")
            ):
                from .decoders.g00 import inspect

                try:
                    inspect(p)
                except (ValueError, OSError):
                    continue
                loose_g00.append(p)
            elif b[:4] in (b"CRXB", b"CRXG"):
                native.append(p)
            elif b[:12] in (b"PackFile    ", b"BURIKO ARC20"):
                from .decoders.bgi import has_images

                if has_images(p, portraits=(asset_mode != "cg")):
                    bgi.append(p)
            elif b[:8] == b"ESC-ARC2" and suffix == ".bin":
                escude_bins.append(p)
            elif suffix == ".bin" and selected is None:
                from .decoders.fvp import is_fvp_image_archive

                if is_fvp_image_archive(p):
                    fvp_bins.append(p)
            elif suffix == ".npa":
                from .decoders.npa import is_npa_archive

                if is_npa_archive(p):
                    npa_files.append(p)
                else:
                    other.append(p)
            elif b[:6] == b"HyPack" and suffix == ".pak":
                from .decoders.hypack import is_hypack_archive

                if is_hypack_archive(p):
                    hypack_paks.append(p)
                else:
                    other.append(p)
            elif b[:4] == b"PAC " and suffix == ".pac":
                from .decoders.pgd import is_softpal_pac

                if is_softpal_pac(p):
                    softpal_pacs.append(p)
                else:
                    other.append(p)
            elif static_decoder(p, b):
                other.append(p)
            elif suffix in ARCHIVES - {".dat"}:
                if asset_mode == "sprite" and (
                    (selected == p and suffix == ".arc")
                    or (selected is None and p.name.casefold() == "graphic.arc")
                ):
                    from .decoders.advhd import event_cgs, portraits

                    if members := portraits(p, stop):
                        return Source(
                            "pna",
                            root,
                            containers=members,
                            selected_name=tag,
                            asset_mode=asset_mode,
                        )
                    if selected == p and (cg_m := event_cgs([p], stop)):
                        return Source(
                            "pna",
                            root,
                            containers=cg_m,
                            selected_name=tag,
                            asset_mode="cg",
                        )
                other.append(p)
    if asset_mode == "cg" and (selected is None or selected.suffix.lower() == ".arc"):
        arc_candidates = (
            [selected]
            if (selected is not None and selected.suffix.lower() == ".arc")
            else [p for p in other if p.suffix.lower() == ".arc"]
        )
        if arc_candidates:
            from .decoders.advhd import event_cgs

            if cg_members := event_cgs(arc_candidates, stop):
                return Source(
                    "pna",
                    root,
                    containers=cg_members,
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
    games.sort(key=lambda p: game_score(p, root), reverse=True)
    if selected is not None:
        archives = [selected] if head(selected).startswith(XP3) else []
        other = [] if archives else [selected]
    elif pna and not archives:
        return Source(
            "pna", root, containers=tuple(pna), selected_name=tag, asset_mode=asset_mode
        )
    elif bgi and not archives:
        return Source(
            "bgi", root, containers=tuple(bgi), selected_name=tag, asset_mode=asset_mode
        )
    elif escude_bins and not archives:
        from .decoders.escude import select_escude_containers

        chosen_esc = (
            (selected,)
            if (selected is not None and selected in escude_bins)
            else select_escude_containers(escude_bins, asset_mode)
        )
        if chosen_esc:
            return Source(
                "escude",
                root,
                containers=chosen_esc,
                selected_name=tag,
                asset_mode=asset_mode,
            )
    elif fvp_bins and not archives:
        from .decoders.fvp import select_fvp_containers

        return Source(
            "fvp",
            root,
            containers=select_fvp_containers(fvp_bins, asset_mode),
            selected_name=tag,
            asset_mode=asset_mode,
        )
    elif npa_files and not archives:
        from .decoders.npa import select_npa_containers

        chosen_npa = select_npa_containers(npa_files, asset_mode)
        if chosen_npa:
            return Source(
                "npa",
                root,
                containers=chosen_npa,
                selected_name=tag,
                asset_mode=asset_mode,
            )
    elif hypack_paks and not archives:
        from .decoders.hypack import select_hypack_containers

        chosen_hy = select_hypack_containers(hypack_paks, asset_mode)
        if chosen_hy:
            return Source(
                "hypack",
                root,
                containers=chosen_hy,
                selected_name=tag,
                asset_mode=asset_mode,
            )
    elif softpal_pacs and not archives:
        from .decoders.pgd import select_pac_containers

        chosen_pac = select_pac_containers(softpal_pacs, asset_mode)
        if chosen_pac:
            return Source(
                "pgd",
                root,
                containers=chosen_pac,
                selected_name=tag,
                asset_mode=asset_mode,
            )
    elif loose_g00 and not archives:
        return Source(
            "g00",
            root,
            containers=tuple(loose_g00),
            selected_name=tag,
            asset_mode=asset_mode,
        )
    elif native and not archives:
        return Source(
            "circus",
            root,
            containers=tuple(native),
            selected_name=tag,
            asset_mode=asset_mode,
        )
    if archives:
        archives.sort(key=lambda p: archive_score(p, asset_mode), reverse=True)
        target = archives[0]
        portable_unpacked = unpacked_dir(tag, target.stem)
        if static_cache_ready(portable_unpacked, target, stop):
            return Source(
                "directory",
                portable_unpacked,
                selected_name=tag,
                asset_mode=asset_mode,
            )
        dynamic = _xp3_needs_dynamic(target, games)
        output_names = (
            ("Restored_Extractor_Output", "StaticHash_Output", "Extractor_Output")
            if dynamic else ("VNForge_Output",)
        )
        for output_name in output_names:
            legacy_unpacked = root / output_name / target.stem
            if (_has_raster_files(legacy_unpacked, stop) if dynamic
                    else static_cache_ready(legacy_unpacked, target, stop)):
                return Source(
                    "directory",
                    legacy_unpacked,
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
        if dynamic and selected is None:
            # Some readers recognize a particular XP3, not its installation folder.
            from .loader import MANAGER

            if hit := MANAGER.probe_best(target, asset_mode, stop, min_score=85):
                return _plugin_source(hit, target, tag, asset_mode)
        return Source(
            "dynamic" if dynamic else "static",
            root,
            tuple(games),
            tuple(archives),
            selected_name=tag,
            asset_mode=asset_mode,
        )
    if selected is None:
        from .loader import MANAGER

        if hit := MANAGER.probe_best(root, asset_mode, stop, min_score=1):
            return _plugin_source(hit, root, tag, asset_mode)
    if other:
        sorted_other = tuple(
            sorted(other, key=lambda p: archive_score(p, asset_mode), reverse=True)
        )
        portable_unpacked = unpacked_dir(tag, sorted_other[0].stem)
        if static_cache_ready(portable_unpacked, sorted_other[0], stop):
            return Source(
                "directory",
                portable_unpacked,
                selected_name=tag,
                asset_mode=asset_mode,
            )
        return Source(
            "static",
            root,
            tuple(games),
            sorted_other,
            selected_name=tag,
            asset_mode=asset_mode,
        )
    return None


def _with_meta(src: Source, tag: str, asset_mode: str) -> Source:
    if not src.selected_name:
        src.selected_name = tag
    src.asset_mode = asset_mode
    return src


def discover(path: str | Path, stop, asset_mode: str = "sprite") -> Source:
    path = Path(path).resolve()
    if not path.exists():
        raise ValueError("找不到所选文件或目录")
    if any(save_component(p) for p in path.parts):
        raise ValueError("这里是游戏存档目录，仅含进度和缩略截图。请打开游戏安装目录。")

    tag = gal_folder_name(path)

    dr = data_root().resolve()
    if path.is_dir() and path != dr and path.is_relative_to(dr):
        rel = path.relative_to(dr).parts
        if len(rel) == 1 and (path / "unpacked").is_dir():
            sub_unpacked = [p for p in (path / "unpacked").iterdir() if p.is_dir()]
            if sub_unpacked:
                sub_unpacked.sort(
                    key=lambda p: archive_score(p, asset_mode), reverse=True
                )
                target_dir = sub_unpacked[0]
            else:
                target_dir = path / "unpacked"
            return Source(
                "directory", target_dir, selected_name=tag, asset_mode=asset_mode
            )

    if path.is_file():
        if path.name.lower().endswith(".xp3.sig"):
            path = path.with_suffix("")
        if not path.is_file():
            raise ValueError("找不到对应的游戏封包")
        b = head(path)
        from .loader import MANAGER

        if hit := MANAGER.probe_best(path, asset_mode, stop, min_score=85):
            return _plugin_source(hit, path, tag, asset_mode)
        if b.startswith(b"pf8"):
            if s := pfs_source(path, path, stop, asset_mode):
                return _with_meta(s, tag, asset_mode)
        if b.startswith(b"PNAP"):
            from .decoders.advhd import loose

            return Source(
                "pna",
                path,
                containers=(loose(path),),
                selected_name=tag,
                asset_mode=asset_mode,
            )
        if path.suffix.lower() == ".g00" or (
            not path.suffix and b[:1] in (b"\x00", b"\x01", b"\x02")
        ):
            from .decoders.g00 import inspect

            inspect(path)
            return Source(
                "g00",
                path,
                containers=(path,),
                selected_name=tag,
                asset_mode=asset_mode,
            )
        if b[:12] in (b"PackFile    ", b"BURIKO ARC20"):
            from .decoders.bgi import has_images

            if has_images(path, portraits=(asset_mode != "cg"), explicit=True):
                return Source(
                    "bgi",
                    path,
                    containers=(path,),
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
        if b[:8] == b"ESC-ARC2" and path.suffix.lower() == ".bin":
            return Source(
                "escude",
                path,
                containers=(path,),
                selected_name=tag,
                asset_mode=asset_mode,
            )
        if path.suffix.lower() == ".npa":
            from .decoders.npa import is_npa_archive

            if is_npa_archive(path):
                return Source(
                    "npa",
                    path,
                    containers=(path,),
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
        if b[:6] == b"HyPack" and path.suffix.lower() == ".pak":
            from .decoders.hypack import is_hypack_archive

            if is_hypack_archive(path):
                return Source(
                    "hypack",
                    path,
                    containers=(path,),
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
        if b[:4] == b"PAC " and path.suffix.lower() == ".pac":
            from .decoders.pgd import is_softpal_pac

            if is_softpal_pac(path):
                return Source(
                    "pgd",
                    path,
                    containers=(path,),
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
        if path.suffix.lower() == ".bin":
            from .decoders.fvp import is_fvp_image_archive

            if is_fvp_image_archive(path):
                return Source(
                    "fvp",
                    path,
                    containers=(path,),
                    selected_name=tag,
                    asset_mode=asset_mode,
                )
        if b[:4] in (b"CRXB", b"CRXG"):
            return Source(
                "circus",
                path,
                containers=(path,),
                selected_name=tag,
                asset_mode=asset_mode,
            )
        if sniff(b, path.suffix) in RASTER or sniff(b, path.suffix).startswith("EXTIMG:"):
            return Source("image", path, selected_name=tag, asset_mode=asset_mode)
        if hit := MANAGER.probe_best(path, asset_mode, stop, min_score=1):
            return _plugin_source(hit, path, tag, asset_mode)
        if path.suffix.lower() == ".exe":
            path = path.parent
        elif (
            b.startswith(XP3)
            or static_decoder(path, b)
            or path.suffix.lower() in ARCHIVES - {".dat"}
            or b.startswith(b"PK\x03\x04")
        ):
            if s := installation(path.parent, stop, path, name_hint=tag, asset_mode=asset_mode):
                return s
            raise ValueError("暂时无法从该封包读取图像。")
        else:
            raise ValueError("暂时无法从该文件读取图像，请打开游戏安装目录或封包。")

    if path.suffix.lower() == ".pna" and any(path.glob("unk_*.png")):
        raise ValueError(
            "该目录仅剩拆散的 PNG 且缺少图层坐标，请打开原游戏的 Graphic.arc 或原始 PNA 文件。"
        )
    if s := installation(path, stop, name_hint=tag, asset_mode=asset_mode):
        return s
    matches = []
    for child in children(path):
        check(stop)
        if not child.is_dir():
            continue
        try:
            found = installation(child, stop, asset_mode=asset_mode)
            if not found:
                dirs = [p for p in children(child) if p.is_dir()]
                if len(dirs) == 1:
                    found = installation(dirs[0], stop, asset_mode=asset_mode)
            if found:
                matches.append(found)
        except (PermissionError, FileNotFoundError):
            continue
    if len(matches) == 1:
        return matches[0]
    if matches:
        return Source(
            "library",
            path,
            choices=tuple(matches),
            selected_name=tag,
            asset_mode=asset_mode,
        )
    return Source("directory", path, selected_name=tag, asset_mode=asset_mode)
