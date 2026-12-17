"""Build dist/Archipelogger-<version>.exe (one file, opens the window).

    pip install -e ".[build]"
    python packaging/build.py
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from archipelogger import __version__  # noqa: E402

BUILD = ROOT / "build"
DIST = ROOT / "dist"
ICON = ROOT / "archipelogger" / "assets" / "archipelogger.ico"
SEP = ";" if sys.platform == "win32" else ":"

VERSION_INFO = """\
VSVersionInfo(
  ffi=FixedFileInfo(filevers={nums}, prodvers={nums}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('ProductName', 'Archipelogger'),
      StringStruct('FileDescription', 'Archipelogger: Archipelago events to Twitch chat'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('ProductVersion', '{version}'),
      StringStruct('OriginalFilename', 'Archipelogger.exe'),
      StringStruct('InternalName', 'Archipelogger')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def version_numbers(version: str) -> tuple[int, int, int, int]:
    nums = [int(n) for n in re.findall(r"\d+", version.split("rc")[0].split("a")[0].split("b")[0])][:3]
    nums += [0] * (3 - len(nums))
    rc = re.search(r"rc(\d+)", version)
    return (*nums, int(rc.group(1)) if rc else 0)


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    version_file = BUILD / "version_info.txt"
    version_file.write_text(VERSION_INFO.format(nums=version_numbers(__version__), version=__version__),
                            encoding="utf-8")
    name = f"Archipelogger-{__version__}"
    PyInstaller.__main__.run([
        str(ROOT / "packaging" / "launcher.py"),
        "--name", name,
        "--onefile",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--icon", str(ICON),
        "--version-file", str(version_file),
        "--add-data", f"{ICON}{SEP}archipelogger/assets",
        "--add-data", f"{ROOT / 'archipelogger' / 'overlay' / 'static'}{SEP}archipelogger/overlay/static",
        "--collect-submodules", "archipelogger",
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "pyinstaller"),
        "--specpath", str(BUILD),
    ])
    exe = DIST / (name + (".exe" if sys.platform == "win32" else ""))
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    # LF line ending, so `sha256sum -c` accepts the file on every platform.
    (DIST / f"{exe.name}.sha256").write_bytes(f"{digest}  {exe.name}\n".encode())
    shutil.copyfile(ROOT / "config.example.toml", DIST / "config.example.toml")
    print(f"\nBuilt {exe} ({exe.stat().st_size / 1e6:.1f} MB)\nSHA-256 {digest}")


if __name__ == "__main__":
    main()
