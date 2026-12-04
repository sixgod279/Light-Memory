"""Build the Windows x64 desktop host from a checked-out project (Python 3.11+)."""
import hashlib
import math
import os
import struct
import subprocess
import urllib.request
import zipfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CACHE = ROOT / ".local" / "desktop-build"
RUNTIME = HERE / "runtime"
WEBVIEW_ASSEMBLIES = ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll")
PACKAGES = {
    "webview2.nupkg": (
        "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/1.0.4314.35/microsoft.web.webview2.1.0.4314.35.nupkg",
        "90778deb1b77e36292828b4b5833c9255c27533f40e0ddd55891ae718944edc4"),
    "python.zip": (
        "https://www.python.org/ftp/python/3.13.12/python-3.13.12-embed-amd64.zip",
        "76f238f606250c87c6beac75dccd35ee99070a13490555936abb6cb64ecce3d0"),
    "tzdata.whl": (
        "https://files.pythonhosted.org/packages/c7/b0/003792df09decd6849a5e39c28b513c06e84436a54440380862b5aeff25d/tzdata-2025.3-py2.py3-none-any.whl",
        "06a47e5700f3081aab02b2e513160914ff0694bce9947d6b76ebd6bf57cfc5d1"),
}


def package(name):
    url, digest = PACKAGES[name]
    path = CACHE / name
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        with urllib.request.urlopen(url, timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("下载文件校验失败：" + name)
        path.write_bytes(data)
    return zipfile.ZipFile(path)


def make_icon():
    # The four-point star follows the mark used in the atlas header.
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    icons = []
    for size in (16, 32, 48, 128, 256):
        scan = bytearray()
        for y in range(size):
            scan.append(0)
            for x in range(size):
                u, v = [abs((i + 0.5) * 2 / size - 1) for i in (x, y)]
                edge = math.hypot(max(u - 0.70, 0), max(v - 0.70, 0))
                star = (u**0.56 + v**0.56)**(1 / 0.56)
                ink = min(1, max(0, (0.76 - star) * size / 2))
                glow = math.exp(-6 * star)
                base = (13 + 24 * glow, 29 + 37 * glow, 45 + 35 * glow)
                scan.extend([round(a + (b - a) * ink) for a, b in zip(base, (251, 205, 126))])
                scan.append(round(255 * min(1, max(0, (0.29 - edge) * size / 2))))
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b""))
        icons.append((size, png))
    offset = 6 + 16 * len(icons)
    index = bytearray(struct.pack("<HHH", 0, 1, len(icons)))
    for size, png in icons:
        index.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    path = CACHE / "light-memory.ico"
    path.write_bytes(index + b"".join(png for _, png in icons))
    path.with_suffix(".png").write_bytes(icons[-1][1])
    return path


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with package("webview2.nupkg") as sdk:
        for lib in WEBVIEW_ASSEMBLIES:
            (RUNTIME / lib).write_bytes(sdk.read("lib/net462/" + lib))
        (RUNTIME / "WebView2Loader.dll").write_bytes(sdk.read("build/native/x64/WebView2Loader.dll"))
        for doc in ("LICENSE.txt", "NOTICE.txt"):
            (RUNTIME / ("WebView2-" + doc)).write_bytes(sdk.read(doc))
    python = RUNTIME / "python"
    with package("python.zip") as embedded:
        embedded.extractall(python)
    with package("tzdata.whl") as wheel:
        wheel.extractall(python / "Lib" / "site-packages")
    (python / "python313._pth").write_text("python313.zip\n.\nLib\\site-packages\n..\\..\\..\n", encoding="ascii")
    build_host(ROOT / "记忆之光.exe")


def build_host(exe):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    icon = make_icon()
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/win32manifest:" + str(HERE / "app.manifest"),
                    "/win32icon:" + str(icon), "/resource:" + str(icon.with_suffix(".png")) + ",LightMemory.Brand.png", "/out:" + str(exe),
                    "/reference:System.Drawing.dll", "/reference:System.Windows.Forms.dll",
                    *["/reference:" + str(RUNTIME / name) for name in WEBVIEW_ASSEMBLIES],
                    str(HERE / "Desktop.cs"), str(HERE / "StartupScreen.cs"), str(HERE / "WindowChrome.cs")], check=True)
    print(exe)


if __name__ == "__main__":
    main()
