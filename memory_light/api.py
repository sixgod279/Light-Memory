"""Shared action routing for the owner console, API tools and stdio adapter."""
import hashlib
import json
from . import recall, workflows, meter
from .store import authorize

AI_ACTIONS = {
    "memory.query", "memory.get", "memory.used", "memory.propose", "event.submit",
    "event.status", "project.capture_settings", "handoff.create", "handoff.claim", "handoff.finish", "handoff.status", "handoff.list", "usage.record"
}
PROVIDERS = ("GPT", "Gemini", "DeepSeek", "Claude")


def dispatch(store, action, args, actor):
    if not isinstance(args, dict) or not isinstance(action, str):
        raise ValueError("操作和参数格式无效")
    if actor != "owner" and action not in AI_ACTIONS:
        raise PermissionError("此操作仅在本机管理入口可用")
    if action=="project.capture_settings":
        project=args["project"]
        with store.transaction() as db:
            authorize(db,actor,project)
            config=workflows.settings(db,project)
        return {"project":project,"capture_problems":config["capture_problems"],"capture_mood":config["capture_mood"]}
    if action=="usage.record":
        return meter.record(store,args,actor)
    if action=="usage.report":
        return meter.report(store,args["project"])
    if action in {"memory.query", "memory.get", "memory.used"}:
        return recall.call(store, action, args, actor)
    if action.startswith(("event.", "habit.", "problem.", "checkpoint.", "handoff.", "enrichment.")):
        return workflows.call(store, action, args, actor)
    if action == "packet.preview":
        project, target = args["project"], args["target"]
        if target not in PROVIDERS:
            raise ValueError("请选择目标 AI")
        # Each destination sees the same shared, read-only subset an external client sees.
        client = "pack-" + target.lower() + "-" + hashlib.sha256(project.encode()).hexdigest()[:16]
        with store.transaction() as db:
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
                raise ValueError("项目不存在")
            exists = db.execute("SELECT 1 FROM clients WHERE id=?", (client,)).fetchone()
        if not exists:
            try:
                store.call("client.create", {"id":client}, actor)
            except ValueError:
                with store.transaction() as db:
                    if not db.execute("SELECT 1 FROM clients WHERE id=?", (client,)).fetchone():
                        raise
            store.call("client.grant", {"client":client, "project":project,"can_write":False}, actor)
        request = {k:v for k,v in args.items() if k != "target"}
        pack = recall.call(store, "memory.query", request, client)
        portable = {k:v for k,v in pack.items() if k in {"outcome","items","conflicts","required_tokens","required_ids","required_count","conflict_count","omitted"}}
        return {"target":target, "text":json.dumps(portable, ensure_ascii=False, indent=2), "receipt":pack}
    return store.call(action, args, actor)
