import json
import os
import re
import secrets
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def data_dir(value=None):
    path = (ROOT / (value or ".local/runtime")).resolve()
    if ROOT not in path.parents:
        raise ValueError("运行目录须在当前项目内")
    path.mkdir(parents=True, exist_ok=True)
    return path


def profile_path(directory, client):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", client or ""):
        raise ValueError("客户端标识只能包含字母、数字、下划线与连字符")
    return directory / "clients" / (client + ".json")


def write_private(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + secrets.token_hex(6))
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd,"w",encoding="utf-8") as file:
            json.dump(value,file,ensure_ascii=False)
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def runtime_lock(directory):
    """Hold one service per database directory, including across different ports."""
    with (directory/"service.lock").open("a+b") as lock:
        lock.seek(0,2)
        if not lock.tell():
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("这个数据目录的服务已在运行，可用 python memory.py open 打开。") from exc
        yield
