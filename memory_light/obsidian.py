"""Build an owner-requested Obsidian reading view from a consistent SQLite snapshot."""

import hashlib
import importlib.util
import json
import os
import re
import tempfile
import uuid
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from .paths import ROOT


VIEW = "20-记忆之光"
STATES = {"active": "生效", "inbox": "待入", "review": "待复核"}
MARKER = b"<!-- light-memory generated v1 "


def _vault_tools():
    script = ROOT / ".agents/skills/light-memory/scripts/vault_tool.py"
    spec = importlib.util.spec_from_file_location("light_memory_vault_tool", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _uri(path):
    return "obsidian://open?path=" + quote(str(path), safe="")


def _label(value):
    return re.sub(r"([\\\[\]])", r"\\\1", " ".join(value.split()))


def _folder(parent, name):
    target = parent / name
    if target.resolve() != target:
        raise ValueError("阅读目录包含重定向路径：" + str(target))
    target.mkdir(parents=True, exist_ok=True)
    return target


def _filename(identity):
    # Older databases may have externally supplied IDs. Never interpret an ID as a path.
    if re.fullmatch(r"m-[a-f0-9]{32}", identity):
        return identity + ".md"
    return "id-" + hashlib.sha256(identity.encode()).hexdigest() + ".md"


def _snapshot(store, project):
    with closing(store.connect()) as db:
        db.execute("BEGIN")
        info = db.execute("SELECT name FROM projects WHERE id=?", (project,)).fetchone()
        if info is None:
            raise ValueError("项目不存在")
        records = db.execute("SELECT * FROM memories WHERE project=? AND status!='forgotten' ORDER BY title,id",
                             (project,)).fetchall()
        sources = defaultdict(list)
        for source in db.execute("""SELECT s.* FROM sources s JOIN memories m ON m.id=s.memory_id
                WHERE m.project=? AND m.status!='forgotten' ORDER BY s.at,s.id""", (project,)):
            sources[source["memory_id"]].append(source)
        links = defaultdict(list)
        for link in db.execute("""SELECT r.src,r.dst,r.type,m.title FROM relations r
                JOIN memories a ON a.id=r.src JOIN memories m ON m.id=r.dst
                WHERE a.project=? AND m.project=? AND a.status!='forgotten' AND m.status!='forgotten'
                ORDER BY r.src,m.title,r.dst""", (project,project)):
            links[link["src"]].append(link)
        return info["name"], records, sources, links


def _note(record, sources, links):
    title = record["title"]
    payload = json.loads(record["payload"])
    lines = ["---", "aliases: " + json.dumps([title], ensure_ascii=False), "---", "",
             "# " + " ".join(title.splitlines()), "",
             f'{STATES.get(record["status"], record["status"])} · {record["region"]} · v{record["version"]}',
             "", record["summary"]]
    if record["content"]:
        lines.extend(["", record["content"]])
    original = payload.get("import_path")
    if isinstance(original, str) and Path(original).is_absolute():
        path = Path(original)
        lines.extend(["", f"[在 Obsidian 打开原文]({_uri(path)}) · [打开本地原件](<{path.as_uri()}>)"])
    if payload:
        fields = json.dumps(payload, ensure_ascii=False, indent=2)
        lines.extend(["", "## 结构化字段", "", *["    " + line for line in fields.splitlines()]])
    if sources:
        lines.extend(["", "## 来源原话"])
        for source in sources:
            metadata = " · ".join(str(source[k]) for k in ("client","speaker","session","turn","at") if source[k])
            lines.extend(["", metadata, "", *["> " + line for line in source["excerpt"].splitlines()]])
    if links:
        lines.extend(["", "## 关联记忆", ""])
        lines.extend(f'- {link["type"]} · [{_label(link["title"])}]({_filename(link["dst"])})' for link in links)
    return "\n".join(lines) + "\n"


def _existing_digest(path):
    if path.resolve() != path:
        raise ValueError("阅读文件包含重定向路径：" + str(path))
    if not path.exists():
        return None
    body, separator, footer = path.read_bytes().removesuffix(b"\n").rpartition(b"\n")
    expected = re.fullmatch(re.escape(MARKER) + rb"([0-9a-f]{64}) -->", footer)
    if expected and hashlib.sha256(body + separator).hexdigest() == expected[1].decode():
        return expected[1].decode()
    raise ValueError("阅读副本已有手工内容，请先将编辑过的文件移到阅读目录外，再刷新：" + str(path))


def _publish(path, content):
    body = content.encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    if _existing_digest(path) == digest:
        return
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".lm-", suffix=".tmp", delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(body + MARKER + digest.encode() + b" -->\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def sync_vault(store, project):
    tools = _vault_tools()
    vault = Path(tools.effective_settings(data=store.path.parent)["vault"]).resolve()
    try:
        with tools.vault_lease(vault, "reading-view", str(uuid.uuid4())):
            return _publish_project(vault, project, _snapshot(store, project))
    except RuntimeError as error:
        raise ValueError(str(error)) from error


def _publish_project(vault, project, snapshot):
    name, records, sources, links = snapshot
    view = _folder(vault, VIEW)
    slug = re.sub(r"[^\w-]+", "-", project).strip("-")[:36] or "项目"
    namespace = hashlib.sha256(project.encode()).hexdigest()[:12]
    folder = _folder(view, f"{slug}-{namespace}")
    notes = _folder(folder, "记忆")
    by_state = defaultdict(list)
    expected = set()
    for row in records:
        filename = _filename(row["id"])
        expected.add(filename)
        _publish(notes / filename, _note(row, sources[row["id"]], links[row["id"]]))
        by_state[row["status"]].append(f'- [{_label(row["title"])}](记忆/{filename})')
    for path in notes.glob("*.md"):
        if path.name not in expected and re.fullmatch(r"(m-[0-9a-f]{32}|id-[0-9a-f]{64})\.md", path.name):
            _existing_digest(path)  # Preserve edits and unrelated vault files.
            path.unlink()
    lines = [f"# {name} · 记忆索引", "", f"在库 {len(records)} 条。通过工作台设置刷新此阅读副本。"]
    for state in dict.fromkeys([*STATES, *by_state]):
        items = by_state.get(state)
        if items:
            lines.extend(["", f"## {STATES.get(state, state)}（{len(items)}）", "", *items])
    index = folder / "记忆索引.md"
    _publish(index, "\n".join(lines) + "\n")
    return {"path": str(vault), "index_path": str(index), "uri": _uri(index), "notes": len(records)}
