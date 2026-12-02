"""Build Pure and Full Windows portable distributions for VNForge."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

EXCLUDED_MODULES = [
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "xmlrpc",
    "ssl",
    "_ssl",
    "sqlite3",
    "http",
    "email",
    "setuptools",
    "pkg_resources",
    "PIL._avif",
    "PIL.AvifImagePlugin",
    "PIL.ImageTk",
    "PIL.SpiderImagePlugin",
    "PIL.PdfImagePlugin",
    "PIL.PdfParser",
    "numpy.random",
    "numpy.fft",
    "numpy.polynomial",
    "numpy.testing",
    "numpy.f2py",
    "numpy.matlib",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQml",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtCharts",
    "PySide6.QtGraphs",
    "PySide6.QtDataVisualization",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtDesigner",
    "PySide6.QtNetwork",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtOpenGL",
    "PySide6.QtDBus",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtStateMachine",
    "PySide6.QtScxml",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtHttpServer",
    "PySide6.QtRemoteObjects",
]

HIDDEN_IMPORTS = [
    "vnforge.api",
    "vnforge.api.v1",
    "vnforge.api.v1.model",
    "vnforge.api.v1.plugins",
    "vnforge.api.v1.context",
    "vnforge.api.v1.utils",
    "vnforge.loader",
    "vnforge.marketplace",
    "vnforge.plugin_ui",
    "vnforge.mdk",
    "vnforge.plugins.static_cli",
    "vnforge.plugins.dynamic_kirikiri",
    "vnforge.decoders.tlg",
    "vnforge.decoders.xp3",
    "vnforge.decoders.g00",
    "vnforge.decoders.circus",
    "vnforge.decoders.artemis",
    "vnforge.decoders.advhd",
    "vnforge.decoders.bgi",
    "vnforge.decoders.fvp",
    "vnforge.decoders.escude",
    "vnforge.decoders.npa",
    "vnforge.decoders.hypack",
    "vnforge.decoders.pgd",
    "PySide6.QtSvg",
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def render_app_icon(ico_path: Path) -> None:
    _app = QGuiApplication.instance() or QGuiApplication([])
    qim = QImage(256, 256, QImage.Format.Format_RGBA8888)
    qim.fill(Qt.GlobalColor.transparent)
    painter = QPainter(qim)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    bg_grad = QLinearGradient(0, 0, 256, 256)
    bg_grad.setColorAt(0.0, QColor("#222533"))
    bg_grad.setColorAt(1.0, QColor("#14161E"))
    painter.setBrush(bg_grad)
    painter.setPen(QPen(QColor("#383D56"), 4))
    painter.drawRoundedRect(QRectF(12, 12, 232, 232), 54, 54)

    for dy, fill, stroke in [
        (34, "#373A6B", "#5B5FA8"),
        (8, "#4F52B8", "#818CF8"),
        (-18, "#6366F1", "#C7D2FE"),
    ]:
        path = QPainterPath()
        cy = 128 + dy
        path.moveTo(128, cy - 42)
        path.lineTo(200, cy)
        path.lineTo(128, cy + 42)
        path.lineTo(56, cy)
        path.closeSubpath()
        painter.setBrush(QColor(fill))
        painter.setPen(
            QPen(
                QColor(stroke),
                4.5,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(path)
    painter.end()

    pil_im = Image.frombytes("RGBA", (256, 256), qim.bits().tobytes())
    ico_path.parent.mkdir(parents=True, exist_ok=True)
    pil_im.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def prune_runtime(app_dir: Path) -> None:
    """Remove unused Qt C++ subsystems, Mesa software GL, AVIF codec, and non-zh translations."""
    rt = app_dir / "runtime"
    pyside = rt / "PySide6"

    patterns = [
        "opengl32sw.dll",
        "Qt6Quick*.dll",
        "Qt6Qml*.dll",
        "Qt6Pdf*.dll",
        "Qt6Network*.dll",
        "Qt6OpenGL*.dll",
        "Qt6VirtualKeyboard*.dll",
        "Qt6ShaderTools*.dll",
        "plugins/imageformats/qpdf.dll",
        "plugins/imageformats/qicns.dll",
        "plugins/imageformats/qtga.dll",
        "plugins/imageformats/qwbmp.dll",
        "plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll",
        "plugins/generic/qtuiotouchplugin.dll",
    ]
    for pat in patterns:
        for f in pyside.glob(pat):
            if f.is_file():
                f.unlink()

    trans_dir = pyside / "translations"
    if trans_dir.is_dir():
        for qm in trans_dir.glob("*.qm"):
            if "zh_CN" not in qm.name:
                qm.unlink()

    for extra_pat in ("PIL/_avif*.pyd", "libssl*.dll", "_ssl.pyd"):
        for f in rt.glob(extra_pat):
            if f.is_file():
                f.unlink()


def smoke_test_exe(app_dir: Path) -> None:
    exe = app_dir / "VNForge.exe"
    if not exe.is_file():
        raise FileNotFoundError(f"Missing frozen executable: {exe}")
    proc = subprocess.Popen(
        [str(exe)],
        cwd=app_dir,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
    )
    try:
        proc.wait(timeout=2.5)
        raise RuntimeError(f"VNForge.exe exited prematurely with code {proc.returncode}")
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=5)
    shutil.rmtree(app_dir / "data", ignore_errors=True)


def zip_app_folder(stage_dist: Path, app_dir: Path, zip_out: Path) -> None:
    zip_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = zip_out.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file in sorted(app_dir.rglob("*")):
            if file.is_file():
                arcname = file.relative_to(stage_dist).as_posix()
                zf.write(file, arcname)
    os.replace(tmp_zip, zip_out)


def archive_name(edition: str) -> str:
    label = "Pure" if edition == "pure" else "Full"
    return f"VNForge-{label}.zip"


def copy_tools_into(tools_src: Path, tools_dst: Path) -> None:
    if not tools_src.is_dir():
        raise FileNotFoundError(
            f"Tools directory not found: {tools_src}. Run 'python scripts/fetch_tools.py' first."
        )
    tools_dst.mkdir(parents=True, exist_ok=True)
    allowed = {"YuaExtract", "arc_unpacker", "THIRD_PARTY_NOTICES.txt", "NOTICE.txt",
               "YuaExtract-AGPL-3.0.txt", "YuaExtract-Detours-LICENSE.txt",
               "YuaExtract-WebView2-LICENSE.txt", "GPL-3.0.txt",
               "arc_unpacker-LICENSE.txt", "arc_unpacker-THANKS.txt"}
    for item in tools_src.iterdir():
        if item.name not in allowed:
            continue
        dst = tools_dst / item.name
        if item.is_dir():
            shutil.copytree(item, dst)
        else:
            shutil.copy2(item, dst)

    for required in (
        tools_dst / "YuaExtract" / "YuaExtract.exe",
        tools_dst / "arc_unpacker" / "arc_unpacker.exe",
    ):
        if not required.is_file():
            raise FileNotFoundError(f"Full edition missing required tool binary: {required}")


def build_distributions(
    edition: str,
    out_dir: Path,
    tools_dir: Path,
    version: str | None,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    built_zips: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="vnforge-pkg-") as tmp:
        work = Path(tmp)
        ico = work / "VNForge.ico"
        render_app_icon(ico)
        print("[1/4] Rendered multi-size vector VNForge.ico")

        stage_dist = work / "dist"
        rthook_args: list[str] = []
        if version:
            clean_ver = version.lstrip("v").strip()
            if clean_ver:
                rthook = work / "rthook_version.py"
                rthook.write_text(
                    f'import os\nos.environ.setdefault("VNFORGE_VERSION", {clean_ver!r})\n',
                    encoding="utf-8",
                )
                rthook_args = ["--runtime-hook", str(rthook)]

        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onedir",
            "--noconsole",
            "--name",
            "VNForge",
            "--contents-directory",
            "runtime",
            "--icon",
            str(ico),
            "--distpath",
            str(stage_dist),
            "--workpath",
            str(work / "build"),
            "--specpath",
            str(work / "spec"),
            *rthook_args,
            *[arg for h in HIDDEN_IMPORTS for arg in ("--hidden-import", h)],
            *[arg for ex in EXCLUDED_MODULES for arg in ("--exclude-module", ex)],
            str(REPO_ROOT / "VNForge.py"),
        ]
        print("[2/4] Building standalone runtime with PyInstaller...")
        subprocess.run(cmd, cwd=REPO_ROOT, check=True)

        app_dir = stage_dist / "VNForge"
        prune_runtime(app_dir)
        shutil.copy2(REPO_ROOT / "LICENSE", app_dir / "LICENSE")
        shutil.copy2(REPO_ROOT / "README.md", app_dir / "README.md")
        shutil.copytree(REPO_ROOT / "docs", app_dir / "docs")

        smoke_test_exe(app_dir)
        print("[3/4] Offscreen startup smoke-test passed.")

        if edition in ("pure", "both"):
            if (app_dir / "tools").exists():
                shutil.rmtree(app_dir / "tools")
            pure_zip = out_dir / archive_name("pure")
            print(f"[4/4] Compressing Pure edition -> {pure_zip.name}")
            zip_app_folder(stage_dist, app_dir, pure_zip)
            built_zips.append(pure_zip)

        if edition in ("full", "both"):
            copy_tools_into(tools_dir, app_dir / "tools")
            full_zip = out_dir / archive_name("full")
            print(f"[4/4] Compressing Full edition -> {full_zip.name}")
            zip_app_folder(stage_dist, app_dir, full_zip)
            built_zips.append(full_zip)

    sums_path = out_dir / "SHA256SUMS.txt"
    lines = [f"{sha256_file(zp)}  {zp.name}" for zp in built_zips]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for zp in built_zips:
        mib = zp.stat().st_size / (1024 * 1024)
        print(f"[READY] {zp} ({mib:.2f} MiB)")
    return built_zips


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Pure and/or Full portable zips for VNForge.")
    parser.add_argument(
        "--edition",
        choices=["pure", "full", "both"],
        default="both",
        help="Which edition(s) to package (default: both)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=REPO_ROOT / "dist",
        help="Output directory for built zip archives (default: ./dist)",
    )
    parser.add_argument(
        "--tools-dir",
        type=Path,
        default=REPO_ROOT / "tools",
        help="Directory containing verified VNForge-tools (default: ./tools)",
    )
    parser.add_argument(
        "--version",
        type=str,
        default=None,
        help="Optional release version tag (e.g. v0.1.0 or 0.1.0)",
    )
    args = parser.parse_args()
    build_distributions(args.edition, args.out_dir, args.tools_dir, args.version)


if __name__ == "__main__":
    main()
