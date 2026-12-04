"""Open an owner session on this project's service; only the desktop host reads stdout."""
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from memory_light.adapter import remote
from memory_light.paths import data_dir


def existing_session(directory):
    try:
        owner = json.loads((directory / "service.json").read_text(encoding="utf-8-sig"))
        return remote(owner, "browser.open", {})["url"] + "?view=atlas"
    except (OSError, ValueError, KeyError):
        return None


def open_session(directory):
    url = existing_session(directory)
    if url:
        return url
    # Choose the usual port where possible. Another local vault may already use it.
    port = 8765
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            port = 0
    command = [sys.executable, "-B", "-X", "utf8", str(ROOT / "memory.py"),
               "--data", str(directory), "serve", "--port", str(port)]
    worker = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        url = existing_session(directory)
        if url:
            return url
        # A concurrent launcher may still be initializing the winning instance.
        time.sleep(0.25 if worker.poll() is None else 0.5)
    raise RuntimeError("无法启动本地记忆库。请检查项目目录的写入权限和可用空间。")


if __name__ == "__main__":
    try:
        print(open_session(data_dir(sys.argv[1] if len(sys.argv) == 2 else None)))
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
