"""Transactional local source of truth for The Light of Memory."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import unicodedata
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


REGIONS = {"rule": "额叶", "habit": "额叶", "scene": "海马", "checkpoint": "海马",
           "mood": "杏仁核", "design": "枕叶", "handoff": "胼胝体", "fact": "颞叶",
           "decision": "颞叶", "experience": "颞叶", "problem": "颞叶", "observation":"额叶"}
RELATIONS = {"依据": "依据", "适用于": "适用于", "替代": "替代", "派生自": "派生自",
             "supports": "依据", "applies": "适用于", "supersedes": "替代", "derived": "派生自"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def iso(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("时间须包含时区")
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id(prefix="m"):
    return prefix + "-" + uuid.uuid4().hex


def dump(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def project_settings(saved):
    # An absent key (including in an older backup) inherits its current default.
    return {"capture_problems": True, "capture_mood": False, "mood_days": 7, **saved}


def tokenize(text):
    """Chinese unigrams and adjacent bigrams; retain exact identifiers and their components."""
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    terms = set()
    for match in re.finditer(r"[\u3400-\u9fff]+|[^\W_]+(?:[._/+\-][^\W_]+)*", text):
        word = match.group()
        # Unicode word runs may begin with Latin and end in Han.
        for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[._/+\-][a-z0-9]+)*|[^\W\d_]", word):
            if "\u3400" <= part[0] <= "\u9fff":
                terms.update(part)
                terms.update(part[i:i+2] for i in range(len(part)-1))
            else:
                terms.add(part)
                terms.update(re.findall(r"[a-z0-9]+", part))
    return terms


def touch(db):
    db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='index_version'")


def sync_index(db, memory_id):
    db.execute("DELETE FROM memory_terms WHERE memory_id=?", (memory_id,))
    row = db.execute("SELECT title,summary,payload FROM memories WHERE id=? AND status='active' "
                     "AND evidence='verified' AND privacy='shared' AND kind!='mood'", (memory_id,)).fetchone()
    if row:
        payload = json.loads(row["payload"])
        fields = [row["title"], row["summary"]]
        for key in ("tags","aliases","component","environment","symptom","error_code","short_answer"):
            if key in payload:
                fields.append(dump(payload[key]))
        db.executemany("INSERT INTO memory_terms(term,memory_id) VALUES(?,?)",
                       ((term, memory_id) for term in tokenize(" ".join(fields))))
    touch(db)


def authorize(db, actor, project, write=False):
    if actor == "owner" and db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
        return True
    grant = db.execute("""SELECT g.can_write FROM grants g JOIN clients c ON c.id=g.client
                       WHERE c.revoked=0 AND c.id=? AND g.project=? AND NOT EXISTS
                       (SELECT 1 FROM archived_projects p WHERE p.project=g.project)""", (actor, project)).fetchone()
    if not grant or (write and not grant["can_write"]):
        raise PermissionError("项目不可用")
    return True


def visible(db, actor, row):
    if not row:
        return False
    if actor == "owner":
        return True
    if row["privacy"] != "shared" or row["kind"] == "mood":
        return False
    try:
        return authorize(db, actor, row["project"])
    except PermissionError:
        return False


class VersionConflict(ValueError):
    def __init__(self, current):
        self.current_version = current
        super().__init__(f"版本冲突，当前版本 {current}")


def checked(db, args):
    row = db.execute("SELECT * FROM memories WHERE id=?", (args["id"],)).fetchone()
    if not row:
        raise ValueError("记忆不可用")
    if args.get("expected_version") != row["version"]:
        raise VersionConflict(row["version"])
    return row


def unpack(row):
    data = dict(row)
    data["payload"] = json.loads(data["payload"])
    return data


def receipt(row):
    return {k: row[k] for k in ("id","version","status","evidence")}


def ended_reason(db,row):
    if row["scope"] in ("session","task") and db.execute(
            "SELECT 1 FROM ended_sessions WHERE project=? AND session=?",(row["project"],row["session"])).fetchone():
        return "ended_session"
    if (row["scope"]=="task" or row["kind"]=="checkpoint") and row["task"] and db.execute(
            "SELECT 1 FROM ended_tasks WHERE project=? AND session=? AND task=?",
            (row["project"],row["session"],row["task"])).fetchone():
        return "ended_task"
    return ""


def audit(db, action, memory_id, reason="", at=None):
    db.execute("INSERT INTO audit(action,record_id,reason,at) VALUES(?,?,?,?)",
               (action, memory_id, reason, at or now()))


def audit_entries(db, limit, project=None):
    query = """SELECT a.*, CASE WHEN m.status != 'forgotten' THEN m.title END AS title,
                      p.name AS project_name
               FROM audit a LEFT JOIN memories m ON a.record_id=m.id AND a.action NOT LIKE 'project.%'
               LEFT JOIN projects p ON a.record_id=p.id AND a.action LIKE 'project.%'"""
    args = []
    if project is not None:
        query += " WHERE m.project=? OR p.id=?"
        args.extend([project, project])
    query += " ORDER BY a.sequence DESC LIMIT ?"
    args.append(limit)
    items = []
    for row in db.execute(query, args):
        item = dict(row)
        title = item.pop("title")
        name = item.pop("project_name")
        subject = "「" + title + "」" if title else "一条记忆"
        label = "「" + name + "」" if name else "项目"
        descriptions = {
            "propose": f"已收录待确认的记忆：{subject}",
            "confirm": f"已确认入脑：{subject}",
            "reject": f"审核未通过，转入复核：{subject}",
            "invalidate": f"已标为失效，等待复核：{subject}",
            "update": f"已更新{subject}",
            "archive": f"已将{subject}移入遗忘层",
            "restore": f"已从遗忘层重拾{subject}",
            "delete": "已永久删除一条记忆",
            "review_idle": f"{subject}长期未使用，已转入复核",
            "project.archive": f"已归档{label}",
            "project.reopen": f"已重新打开{label}",
        }
        item["description"] = descriptions.get(item["action"], "已记录一次记忆库操作")
        items.append(item)
    return items


LIFECYCLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS archived_projects(project TEXT PRIMARY KEY REFERENCES projects(id),archived_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ended_tasks(project TEXT NOT NULL REFERENCES projects(id),session TEXT NOT NULL,
    task TEXT NOT NULL,ended TEXT NOT NULL,PRIMARY KEY(project,session,task));
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS provider_usage(actor TEXT NOT NULL,project TEXT NOT NULL,provider TEXT NOT NULL,request_id TEXT NOT NULL,input_tokens INTEGER NOT NULL,output_tokens INTEGER NOT NULL,at TEXT NOT NULL,PRIMARY KEY(actor,project,provider,request_id));
INSERT OR IGNORE INTO meta VALUES('index_version','0');
INSERT OR IGNORE INTO meta VALUES('schema_version','1');
CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT NOT NULL,settings TEXT NOT NULL DEFAULT '{}');
INSERT OR IGNORE INTO projects(id,name) VALUES('*','全局'),('default','默认项目');
CREATE TABLE IF NOT EXISTS clients(id TEXT PRIMARY KEY,name TEXT NOT NULL,token_hash TEXT UNIQUE NOT NULL,revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS grants(client TEXT NOT NULL REFERENCES clients(id),project TEXT NOT NULL REFERENCES projects(id),can_write INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(client,project));
CREATE TABLE IF NOT EXISTS memories(
 id TEXT PRIMARY KEY,project TEXT NOT NULL REFERENCES projects(id),session TEXT NOT NULL DEFAULT '',task TEXT NOT NULL DEFAULT '',
 scope TEXT NOT NULL DEFAULT 'project',region TEXT NOT NULL,kind TEXT NOT NULL,title TEXT NOT NULL,summary TEXT NOT NULL,
 content TEXT NOT NULL DEFAULT '',payload TEXT NOT NULL DEFAULT '{}',status TEXT NOT NULL DEFAULT 'inbox',
 evidence TEXT NOT NULL DEFAULT 'pending',privacy TEXT NOT NULL DEFAULT 'shared',version INTEGER NOT NULL DEFAULT 1,
 created TEXT NOT NULL,updated TEXT NOT NULL,last_used TEXT,expires TEXT,locked INTEGER NOT NULL DEFAULT 0,
 review_since TEXT,retain_until TEXT);
CREATE INDEX IF NOT EXISTS memory_scope_status ON memories(project,status,evidence,privacy,kind,scope,session,task);
CREATE INDEX IF NOT EXISTS memory_lifecycle ON memories(status,review_since,expires);
CREATE INDEX IF NOT EXISTS mood_deadline ON memories(expires) WHERE kind='mood';
CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,client TEXT NOT NULL,project TEXT NOT NULL,session TEXT NOT NULL,turn TEXT NOT NULL,speaker TEXT NOT NULL,at TEXT NOT NULL,excerpt TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS source_memory ON sources(memory_id);
CREATE TABLE IF NOT EXISTS relations(src TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,dst TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,type TEXT NOT NULL,PRIMARY KEY(src,dst,type));
CREATE INDEX IF NOT EXISTS reverse_relations ON relations(dst,type,src);
CREATE TABLE IF NOT EXISTS memory_terms(term TEXT NOT NULL,memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,PRIMARY KEY(term,memory_id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS terms_by_memory ON memory_terms(memory_id);
CREATE TABLE IF NOT EXISTS versions(memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,version INTEGER NOT NULL,snapshot TEXT NOT NULL,PRIMARY KEY(memory_id,version));
CREATE TABLE IF NOT EXISTS forgotten(id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE,snapshot TEXT NOT NULL,sources TEXT NOT NULL,history TEXT NOT NULL,reason TEXT NOT NULL,archived TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS forgotten_relations(src TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,dst TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,type TEXT NOT NULL,PRIMARY KEY(src,dst,type));
CREATE TABLE IF NOT EXISTS receipts(client TEXT NOT NULL,action TEXT NOT NULL,token TEXT NOT NULL,digest TEXT NOT NULL,response TEXT NOT NULL,PRIMARY KEY(client,action,token));
CREATE TABLE IF NOT EXISTS audit(sequence INTEGER PRIMARY KEY,action TEXT NOT NULL,record_id TEXT NOT NULL,reason TEXT NOT NULL DEFAULT '',at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS maintenance_batches(week TEXT PRIMARY KEY,at TEXT NOT NULL,report TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ended_sessions(project TEXT NOT NULL REFERENCES projects(id),session TEXT NOT NULL,ended TEXT NOT NULL,PRIMARY KEY(project,session));
""" + LIFECYCLE_SCHEMA


class Store:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        return db

    @contextmanager
    def transaction(self):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except sqlite3.IntegrityError as exc:
                db.rollback()
                raise ValueError("写入冲突或引用不可用") from exc
            except BaseException:
                db.rollback()
                raise

    def initialize(self):
        from . import recall, workflows
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            recall.init_schema(db)
            workflows.init_schema(db)

    def authenticate(self, token):
        hashed = hashlib.sha256(str(token).encode()).hexdigest()
        with closing(self.connect()) as db:
            row = db.execute("SELECT id FROM clients WHERE token_hash=? AND revoked=0",(hashed,)).fetchone()
        if not row:
            raise PermissionError("凭据不可用")
        return row["id"]

    def _remember(self, db, memory):
        db.execute("INSERT OR IGNORE INTO versions VALUES(?,?,?)",
                   (memory["id"], memory["version"], dump(dict(memory))))

    def _source(self, db, node, source, actor):
        if not isinstance(source, dict):
            raise ValueError("source 须为对象")
        text = str(source.get("excerpt") or "").strip()
        if not text or len(text)>4096:
            raise ValueError("请提供不超过 4096 个字符的来源片段")
        speaker = str(source.get("speaker", "user" if actor=="owner" else "agent"))
        db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)", (
            new_id("s"), node["id"], str(source.get("client") or actor) if actor=="owner" else actor, node["project"], str(source.get("session") or node["session"]),
            str(source.get("turn") or ""), speaker, iso(source.get("at")) or now(), text))

    def _relations(self, db, memory_id, links, actor):
        home = db.execute("SELECT project FROM memories WHERE id=?", (memory_id,)).fetchone()[0]
        for link in links:
            target = link.get("id", link.get("dst"))
            row = db.execute("SELECT * FROM memories WHERE id=? AND status!='forgotten'", (target,)).fetchone()
            kind = RELATIONS.get(link.get("type"))
            if not kind or not visible(db,actor,row) or target == memory_id or row["project"] not in (home,"*"):
                raise ValueError("关系或目标不可用")
            if actor!="owner" and (row["status"]!="active" or row["evidence"]!="verified"):
                raise ValueError("关系或目标不可用")
            db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,?)", (memory_id,target,kind))

    def propose(self, db, args, actor="owner"):
        project = str(args.get("project") or "default")
        scope = str(args.get("scope") or "project")
        if scope not in ("project","session","task","global"):
            raise ValueError("未知作用域")
        if scope=="global":
            if project!="*":
                authorize(db,actor,project,True)
            project="*"
        if project=="*" and scope!="global":
            raise ValueError("全局记录须指定 global 作用域")
        authorize(db,actor,project,True)
        key = str(args.get("idempotency_key") or "")
        if actor!="owner" and not key:
            raise ValueError("写入须提供 idempotency_key")
        digest = hashlib.sha256(dump(args).encode()).hexdigest()
        prior = db.execute("SELECT digest,response FROM receipts WHERE client=? AND action='propose' AND token=?",
                           (actor,key)).fetchone() if key else None
        if prior:
            if not hmac.compare_digest(digest,prior["digest"]):
                raise ValueError("幂等键已用于不同内容")
            return json.loads(prior["response"])
        kind = args.get("kind", args.get("type","fact"))
        if kind not in REGIONS:
            raise ValueError("未知记忆类型")
        region = args.get("region",REGIONS[kind])
        if region not in REGIONS.values():
            raise ValueError("未知脑区")
        if (scope in ("session","task") and not args.get("session")) or (scope=="task" and not args.get("task")):
            raise ValueError("局部作用域缺少会话或任务")
        privacy = args.get("privacy","shared")
        if kind=="observation":
            privacy="local"
        if privacy not in ("shared","local"):
            raise ValueError("未知隐私级别")
        stamp = now()
        expires = iso(args.get("expires"))
        if kind=="mood" or region=="杏仁核":
            settings = json.loads(db.execute("SELECT settings FROM projects WHERE id=?",(project,)).fetchone()[0])
            if not settings.get("capture_mood"):
                raise ValueError("该项目未开启情绪采集")
            days = int(settings.get("mood_days",7))
            max_expiry = (datetime.now(timezone.utc)+timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            expires=min(filter(None,(expires,max_expiry)))
            kind,region,privacy="mood","杏仁核","local"
        elif privacy=="local" and actor!="owner":
            raise PermissionError("本地私有记录须由本人保存")
        title = str(args.get("title") or args.get("summary") or "").strip()
        summary = str(args.get("summary") or title).strip()
        payload = args.get("payload",{})
        if not title or len(title)>512 or len(summary)>4096 or not isinstance(payload,dict):
            raise ValueError("请提供标题、简短摘要及结构化字段")
        memory_id = new_id("m")
        db.execute("""INSERT INTO memories(id,project,session,task,scope,region,kind,title,summary,content,payload,
                   privacy,created,updated,expires,locked) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (memory_id,project,args.get("session",""),args.get("task",""),scope,region,kind,title,summary,
                    str(args.get("content") or ""),dump(payload),privacy,stamp,stamp,expires,bool(args.get("locked") and actor=="owner")))
        row = db.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone()
        source = args.get("source")
        if not source and actor=="owner":
            source={"speaker":"user","excerpt":summary}
        if not source:
            raise ValueError("待入记录须提供来源")
        self._source(db,row,source,actor)
        self._relations(db,memory_id,args.get("relations",[]),actor)
        result = receipt(row)
        if args.get("confirmed") and actor=="owner":
            result = self.review(db,{"id":memory_id,"expected_version":1,"decision":"confirm",
                                     "verification":args.get("verification")})
        audit(db,"propose",memory_id)
        if key:
            db.execute("INSERT INTO receipts VALUES(?,'propose',?,?,?)",(actor,key,digest,dump(result)))
        return result

    def _restorable(self,db,row,at):
        if (row["expires"] and row["expires"]<=at) or ended_reason(db,row):
            return False
        return not db.execute("""SELECT 1 FROM (
              SELECT src,dst,type FROM relations UNION ALL SELECT src,dst,type FROM forgotten_relations
              ) r JOIN memories m ON m.id=r.src WHERE r.dst=? AND r.type='替代'
              AND m.status='active' AND m.evidence='verified' AND (m.expires IS NULL OR m.expires>?)""",
                              (row["id"],at)).fetchone()

    def review(self,db,args):
        row=checked(db,args)
        if row["status"]=="forgotten":
            raise ValueError("请先重拾记忆")
        decision=args.get("decision","confirm")
        outcomes={"confirm":("active","verified"),"reject":("review","invalid"),"invalidate":("review","invalid")}
        if decision not in outcomes:
            raise ValueError("未知审阅决定")
        status,evidence=outcomes[decision]
        payload=json.loads(row["payload"])
        at=now()
        if decision=="confirm":
            if not self._restorable(db,row,at):
                raise ValueError("记录已到期、会话已结束或已有替代条目")
            if row["kind"] in ("rule","habit"):
                if not payload.get("attribute") or not payload.get("behavior"):
                    raise ValueError("规则需要目标属性 attribute 与期望行为 behavior")
                payload.update(confirmed_by="owner",confirmed_at=at)
            if row["kind"]=="problem":
                validation=args.get("verification") or payload.get("verification")
                if not isinstance(validation,dict) or any(not validation.get(k) for k in ("method","criteria","result","by","source")):
                    raise ValueError("已验证问题需要验收条件、验证人、方法、观察结果和可追溯来源")
                if not isinstance(payload.get("steps"),list) or not payload["steps"] or not payload.get("short_answer"):
                    raise ValueError("已验证问题需要有序步骤和简短答案")
                if payload.get("expected") and payload["expected"]!=validation["criteria"] and not args.get("acceptance_confirmed"):
                    raise ValueError("验收条件不一致，请明确确认其关联")
                payload["verification"]={**validation,"at":iso(validation.get("at")) or at}
                payload["status"]="verified"
            if row["kind"] in ("habit","rule"):
                supporting=db.execute("SELECT m.kind FROM relations r JOIN memories m ON m.id=r.dst "
                                      "WHERE r.src=? AND r.type IN ('依据','派生自')",(row["id"],)).fetchall()
                if supporting and all(r[0]=="mood" for r in supporting):
                    raise ValueError("情绪推测不足以确认长期规则")
        elif row["kind"]=="problem":
            payload["status"]="invalid"
        if decision!="confirm":
            from .workflows import invalidate_checkpoints
            invalidate_checkpoints(db,row["id"])
        if row["kind"]=="habit" and decision=="reject":
            db.execute("""UPDATE habit_groups SET candidate=NULL,rejected_through=(
                SELECT COALESCE(MAX(seq),0) FROM observations) WHERE candidate=?""",(row["id"],))
        self._remember(db,row)
        db.execute("""UPDATE memories SET status=?,evidence=?,payload=?,version=version+1,updated=?,review_since=?
                      WHERE id=?""",(status,evidence,dump(payload),at,at if status=="review" else None,row["id"]))
        sync_index(db,row["id"])
        if decision=="confirm":
            superseded=db.execute("""SELECT m.* FROM relations r JOIN memories m ON m.id=r.dst
                WHERE r.src=? AND r.type='替代' AND m.status='active'""",(row["id"],)).fetchall()
            for old in superseded:
                self.review(db,{"id":old["id"],"expected_version":old["version"],"decision":"invalidate"})
        audit(db,decision,row["id"])
        return receipt(db.execute("SELECT * FROM memories WHERE id=?",(row["id"],)).fetchone())

    def update(self,db,args):
        row=checked(db,args)
        if row["status"]=="forgotten":
            raise ValueError("请先重拾记忆")
        fields={key:args[key] for key in ("title","summary","content","payload","locked","privacy","expires") if key in args}
        if "payload" in fields:
            if not isinstance(fields["payload"],dict):
                raise ValueError("payload 须为对象")
            fields["payload"]=dump(fields["payload"])
        if "expires" in fields:
            fields["expires"]=iso(fields["expires"])
            if (not fields["expires"] or fields["expires"]>now()) and ended_reason(db,row):
                raise ValueError("已结束的会话或任务不能延长有效期")
        if row["kind"] in ("mood","observation") and "privacy" in fields and fields["privacy"]!="local":
            raise ValueError("本地观察不可外发")
        if "privacy" in fields and fields["privacy"] not in ("shared","local"):
            raise ValueError("隐私级别无效")
        if row["kind"]=="mood" and "expires" in fields and (not fields["expires"] or fields["expires"]>row["expires"]):
            raise ValueError("不能延长既有情绪片段的到期时间")
        if "title" in fields and (not isinstance(fields["title"],str) or not fields["title"].strip() or len(fields["title"])>512):
            raise ValueError("标题无效")
        if "summary" in fields and (not isinstance(fields["summary"],str) or not fields["summary"].strip() or len(fields["summary"])>4096):
            raise ValueError("摘要无效")
        self._remember(db,row)
        needs_review=bool(set(fields)&{"title","summary","content","payload"}) or bool(args.get("relations"))
        if needs_review:
            fields.update(status="inbox",evidence="pending",review_since=None)
        if needs_review or any(key in fields for key in ("privacy","expires")):
            from .workflows import invalidate_checkpoints
            invalidate_checkpoints(db,row["id"])
        fields.update(version=row["version"]+1,updated=now())
        db.execute("UPDATE memories SET "+",".join(f"{key}=?" for key in fields)+" WHERE id=?",
                   (*fields.values(),row["id"]))
        if args.get("source"):
            self._source(db,row,args["source"],"owner")
        self._relations(db,row["id"],args.get("relations",[]),"owner")
        sync_index(db,row["id"])
        audit(db,"update",row["id"])
        if args.get("confirmed"):
            return self.review(db,{"id":row["id"],"expected_version":fields["version"],"verification":args.get("verification"),
                                   "acceptance_confirmed":args.get("acceptance_confirmed") is True})
        return receipt(db.execute("SELECT * FROM memories WHERE id=?",(row["id"],)).fetchone())

    def archive(self,db,row,reason="manual",at=None):
        if row["status"]=="forgotten":
            raise ValueError("记忆已经在遗忘层")
        at=at or now()
        from . import workflows
        workflows.before_archive(db,row["id"])
        memory_id=row["id"]
        sources=[dict(s) for s in db.execute("SELECT * FROM sources WHERE memory_id=?",(memory_id,))]
        history=[dict(v) for v in db.execute("SELECT * FROM versions WHERE memory_id=?",(memory_id,))]
        db.execute("INSERT INTO forgotten VALUES(?,?,?,?,?,?)",(memory_id,dump(dict(row)),dump(sources),dump(history),reason,at))
        db.execute("INSERT OR IGNORE INTO forgotten_relations SELECT * FROM relations WHERE src=? OR dst=?",(memory_id,memory_id))
        db.execute("DELETE FROM relations WHERE src=? OR dst=?",(memory_id,memory_id))
        db.execute("DELETE FROM versions WHERE memory_id=?",(memory_id,))
        db.execute("DELETE FROM sources WHERE memory_id=?",(memory_id,))
        # Foreign references stay stable, but an active-table dump can no longer expose the content.
        db.execute("""UPDATE memories SET title='',summary='',content='',payload='{}',status='forgotten',
                   updated=?,version=version+1,review_since=NULL WHERE id=?""",(at,memory_id))
        sync_index(db,memory_id)
        audit(db,"archive",memory_id,reason,at)
        return receipt(db.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone())

    def restore(self,db,row):
        archived=db.execute("SELECT * FROM forgotten WHERE id=?",(row["id"],)).fetchone()
        if not archived:
            raise ValueError("遗忘记忆不可用")
        data=json.loads(archived["snapshot"])
        at=now()
        if data["kind"]=="mood" and data["expires"] and data["expires"]<=at:
            raise ValueError("情绪记录已到清理期限")
        status=data["status"]
        if status=="review" and data["evidence"]=="verified":
            status="active"
        if not self._restorable(db,data,at):
            status="inbox"
            data["evidence"]="pending"
        data.update(updated=at,version=row["version"]+1,status=status,last_used=at,review_since=None)
        fields={key:value for key,value in data.items() if key!="id"}
        db.execute("UPDATE memories SET "+",".join(f"{key}=?" for key in fields)+" WHERE id=?",(*fields.values(),row["id"]))
        for table,column in (("sources","sources"),("versions","history")):
            for item in json.loads(archived[column]):
                keys=tuple(item)
                db.execute("INSERT INTO "+table+"("+",".join(keys)+") VALUES("+",".join("?" for _ in keys)+")",tuple(item.values()))
        ready=db.execute("""SELECT r.* FROM forgotten_relations r JOIN memories a ON a.id=r.src JOIN memories b ON b.id=r.dst
             WHERE (r.src=? OR r.dst=?) AND a.status!='forgotten' AND b.status!='forgotten'""",(row["id"],row["id"])).fetchall()
        for link in ready:
            db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,?)",tuple(link))
            db.execute("DELETE FROM forgotten_relations WHERE src=? AND dst=? AND type=?",tuple(link))
        db.execute("DELETE FROM forgotten WHERE id=?",(row["id"],))
        sync_index(db,row["id"])
        audit(db,"restore",row["id"])
        return receipt(data)

    def delete(self,db,row,confirm=False):
        memory_id=row["id"]
        related=[r[0] for r in db.execute("""SELECT src FROM relations WHERE dst=? AND type IN ('依据','派生自')
                  UNION SELECT src FROM forgotten_relations WHERE dst=? AND type IN ('依据','派生自')""",(memory_id,memory_id))]
        if not confirm:
            return {"id":memory_id,"preview":True,"affected":related,"version":row["version"]}
        from . import workflows
        workflows.before_delete(db,memory_id)
        db.execute("DELETE FROM memories WHERE id=?",(memory_id,))
        for child in related:
            has_evidence=db.execute("""SELECT 1 FROM relations r JOIN memories m ON m.id=r.dst WHERE r.src=?
                 AND r.type IN ('依据','派生自') AND m.status!='forgotten' LIMIT 1""",(child,)).fetchone()
            if not has_evidence:
                child_row=db.execute("SELECT * FROM memories WHERE id=?",(child,)).fetchone()
                if child_row and child_row["status"]=="active":
                    self._remember(db,child_row)
                    db.execute("UPDATE memories SET status='inbox',evidence='pending',version=version+1,updated=? WHERE id=?",(now(),child))
                    sync_index(db,child)
                elif child_row and child_row["status"]=="forgotten":
                    record=db.execute("SELECT snapshot FROM forgotten WHERE id=?",(child,)).fetchone()
                    original=json.loads(record[0])
                    original.update(status="inbox",evidence="pending")
                    db.execute("UPDATE forgotten SET snapshot=? WHERE id=?",(dump(original),child))
        audit(db,"delete",memory_id)
        touch(db)
        return {"id":memory_id,"deleted":True,"affected":related}

    def purge_moods(self,db,at):
        expired=db.execute("SELECT * FROM memories WHERE kind='mood' AND expires<=?",(at,)).fetchall()
        for row in expired:
            self.delete(db,row,True)
        return [row["id"] for row in expired]

    def maintain(self,db,args):
        at=iso(args.get("now")) or now()
        local=datetime.fromisoformat(at.replace("Z","+00:00")).astimezone()
        sunday=(local-timedelta(days=(local.weekday()+1)%7)).replace(hour=3,minute=0,second=0,microsecond=0)
        if sunday>local:
            sunday-=timedelta(days=7)
        week=str(args.get("week") or sunday.date().isoformat())
        previous=db.execute("SELECT report FROM maintenance_batches WHERE week=?",(week,)).fetchone()
        if previous:
            return {**json.loads(previous[0]),"replayed":True}
        report={"week":week,"archived":[],"review":[],"purged":[]}
        stamp=datetime.fromisoformat(at.replace("Z","+00:00"))
        def cutoff(days):
            return (stamp-timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        report["purged"]=self.purge_moods(db,at)
        # Scan only lifecycle metadata. Reading every body here would make a routine
        # catch-up allocate in proportion to the total size of long-form material.
        age30,age90,age7=cutoff(30),cutoff(90),cutoff(7)
        records=db.execute("""SELECT id,kind,scope,project,session,task,expires,locked,retain_until,
                      evidence,status,review_since,created,updated,last_used FROM memories
                      WHERE status!='forgotten' AND (
                        expires<=? OR (scope IN ('session','task') AND EXISTS(
                            SELECT 1 FROM ended_sessions e WHERE e.project=memories.project AND e.session=memories.session))
                        OR ((scope='task' OR kind='checkpoint') AND EXISTS (SELECT 1 FROM ended_tasks t WHERE t.project=memories.project
                            AND t.session=memories.session AND t.task=memories.task))
                        OR (locked=0 AND NOT EXISTS (SELECT 1 FROM archived_projects p WHERE p.project=memories.project)
                            AND (retain_until IS NULL OR retain_until<=?) AND
                            (review_since<=? OR (status!='review' AND
                              (COALESCE(last_used,created)<=? OR (kind IN ('rule','habit','observation')
                              AND evidence='pending' AND updated<=?))))))""",(at,at,age7,age90,age30)).fetchall()
        for row in records:
            reason=ended_reason(db,row)
            memory_id=row["id"]
            if not reason and row["expires"] and row["expires"]<=at:
                reason="expired"
            if reason:
                full=db.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone()
                self.archive(db,full,reason,at)
                report["archived"].append(memory_id)
                continue
            if row["locked"] or (row["retain_until"] and row["retain_until"]>at):
                continue
            elif row["kind"] in ("rule","habit","design") and row["evidence"]=="verified":
                continue
            elif db.execute("""SELECT 1 FROM relations r JOIN memories m ON m.id=r.src
                 WHERE r.dst=? AND r.type IN ('依据','派生自') AND m.kind IN ('rule','habit','design')
                 AND m.status='active' AND m.evidence='verified' AND (m.expires IS NULL OR m.expires>?)""",(memory_id,at)).fetchone():
                continue
            elif row["review_since"] and row["review_since"]<=age7:
                reason="idle_after_review"
            elif row["status"]!="review":
                candidate=row["kind"] in ("habit","rule","observation") and row["evidence"]=="pending"
                last=(row["updated"] if candidate else row["last_used"] or row["created"])
                if last<=(age30 if candidate else age90):
                    full=db.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone()
                    self._remember(db,full)
                    db.execute("UPDATE memories SET status='review',review_since=?,updated=?,version=version+1 WHERE id=?",
                               (at,at,memory_id))
                    sync_index(db,memory_id)
                    audit(db,"review_idle",memory_id,"candidate_30d" if candidate else "unused_90d",at)
                    report["review"].append(memory_id)
            if reason:
                full=db.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone()
                self.archive(db,full,reason,at)
                report["archived"].append(memory_id)
        db.execute("INSERT INTO maintenance_batches VALUES(?,?,?)",(week,at,dump(report)))
        return report

    def _list(self,db,args):
        status=args.get("status")
        clauses=["m.status=?" if status else "m.status!='forgotten'"]
        params=[status] if status else []
        for key in ("project","region","kind","evidence","scope"):
            if args.get(key):
                clauses.append("m."+key+"=?")
                params.append(args[key])
        archived=status=="forgotten"
        table="memories m JOIN forgotten f ON f.id=m.id" if archived else "memories m"
        if archived:
            for key,column in (("month","substr(f.archived,1,7)"),("reason","f.reason")):
                if args.get(key):
                    clauses.append(column+"=?")
                    params.append(args[key])
        query=str(args.get("query") or "").strip()
        if query:
            field="json_extract(f.snapshot,'$.title')||' '||json_extract(f.snapshot,'$.summary')" if archived else "m.title||' '||m.summary"
            clauses.append("instr(lower("+field+"),lower(?))>0")
            params.append(query)
        condition=" FROM "+table+" WHERE "+" AND ".join(clauses)
        total=db.execute("SELECT count(*)"+condition,params).fetchone()[0]
        limit=min(300,max(1,int(args.get("limit",50))))
        offset=max(0,int(args.get("offset",0)))
        select="m.*,f.snapshot,f.reason,f.archived" if archived else "m.*"
        items=[]
        for row in db.execute("SELECT "+select+condition+" ORDER BY m.updated DESC,m.id LIMIT ? OFFSET ?",(*params,limit,offset)):
            if archived:
                data=unpack(json.loads(row["snapshot"]))
                data.update(status="forgotten",version=row["version"],reason=row["reason"],archived=row["archived"])
            else:
                data=unpack(row)
            items.append(data)
        return {"items":items,"total":total,"offset":offset,"limit":limit}

    def _detail(self,db,args):
        row=db.execute("SELECT * FROM memories WHERE id=?",(args["id"],)).fetchone()
        if not row:
            raise ValueError("记忆不可用")
        if row["status"]=="forgotten":
            archive=db.execute("SELECT * FROM forgotten WHERE id=?",(row["id"],)).fetchone()
            data=unpack(json.loads(archive["snapshot"]))
            data.update(status="forgotten",version=row["version"],reason=archive["reason"],archived=archive["archived"])
            data["sources"]=json.loads(archive["sources"])
            data["versions"]=[v["version"] for v in json.loads(archive["history"])]
            relations="forgotten_relations"
        else:
            if args.get("open") is True:
                db.execute("UPDATE memories SET last_used=? WHERE id=?",(now(),row["id"]))
            data=unpack(row)
            data["sources"]=[dict(r) for r in db.execute("SELECT * FROM sources WHERE memory_id=?",(row["id"],))]
            data["versions"]=[r[0] for r in db.execute("SELECT version FROM versions WHERE memory_id=? ORDER BY version",(row["id"],))]
            relations="relations"
        data["relations"]=[dict(r) for r in db.execute("SELECT * FROM "+relations+" WHERE src=? OR dst=?",(row["id"],row["id"]))]
        return data

    def _client(self,db,action,args):
        if action=="client.list":
            rows=[dict(r) for r in db.execute("SELECT id,name,revoked FROM clients ORDER BY id")]
            for r in rows:
                r["grants"]=[dict(grant) for grant in db.execute("SELECT project,can_write FROM grants WHERE client=?",(r["id"],))]
            return {"items":rows}
        client=str(args.get("client") or args.get("id") or "")
        if not client or client=="owner" or len(client)>128:
            raise ValueError("客户端标识无效")
        project=args.get("project")
        if action=="client.create":
            token=secrets.token_urlsafe(32)
            digest=hashlib.sha256(token.encode()).hexdigest()
            db.execute("INSERT INTO clients(id,name,token_hash) VALUES(?,?,?)",(client,args.get("name") or client,digest))
            for pid in args.get("projects",[]):
                authorize(db,"owner",pid)
                db.execute("INSERT INTO grants VALUES(?,?,?)",(client,pid,bool(args.get("can_write",True))))
            return {"id":client,"token":token}
        if action=="client.rotate":
            token=secrets.token_urlsafe(32)
            digest=hashlib.sha256(token.encode()).hexdigest()
            changed=db.execute("UPDATE clients SET token_hash=?,revoked=0 WHERE id=?",(digest,client)).rowcount
            if not changed:
                raise ValueError("客户端不可用")
            touch(db)
            return {"id":client,"token":token}
        if not db.execute("SELECT 1 FROM clients WHERE id=? AND revoked=0",(client,)).fetchone():
            raise ValueError("客户端不可用")
        if action=="client.grant":
            authorize(db,"owner",project)
            db.execute("INSERT INTO grants VALUES(?,?,?) ON CONFLICT(client,project) DO UPDATE SET can_write=excluded.can_write",
                       (client,project,bool(args.get("can_write",False))))
        elif action=="client.revoke":
            if project:
                db.execute("DELETE FROM grants WHERE client=? AND project=?",(client,project))
            else:
                db.execute("UPDATE clients SET revoked=1 WHERE id=?",(client,))
                db.execute("DELETE FROM grants WHERE client=?",(client,))
        else:
            raise ValueError("未知客户端操作")
        touch(db)
        return {"id":client,"project":project,"action":action}

    def _projects(self,db,action,args):
        if action=="project.list":
            rows=[dict(r) for r in db.execute("""SELECT p.*,a.archived_at FROM projects p
                      LEFT JOIN archived_projects a ON p.id=a.project ORDER BY p.name""")]
            for row in rows:
                row["settings"]=project_settings(json.loads(row["settings"]))
            return {"items":rows}
        pid=str(args.get("id") or args.get("project") or "").strip()
        if not pid or len(pid)>128:
            raise ValueError("项目标识无效")
        if action in ("project.archive","project.reopen"):
            authorize(db,"owner",pid)
            if pid=="*":
                raise ValueError("请选择具体项目")
            if action=="project.archive":
                changed=db.execute("INSERT OR IGNORE INTO archived_projects VALUES(?,?)",(pid,now())).rowcount
            else:
                changed=db.execute("DELETE FROM archived_projects WHERE project=?",(pid,)).rowcount
            if changed:
                # Grant rows remain intact. A fresh context is required when access resumes.
                db.execute("DELETE FROM recall_turns WHERE project=?",(pid,))
                touch(db)
                audit(db,action,pid)
            return {"id":pid,"archived":action=="project.archive","changed":bool(changed)}
        settings=args.get("settings") or {}
        if not isinstance(settings,dict):
            raise ValueError("settings 须为对象")
        if "mood_days" in settings and not 1<=int(settings["mood_days"])<=365:
            raise ValueError("情绪保留天数应为 1 至 365")
        if any(key in settings and not isinstance(settings[key],bool) for key in ("capture_mood","capture_problems")):
            raise ValueError("采集开关应为布尔值")
        if action=="project.create":
            db.execute("INSERT INTO projects VALUES(?,?,?)",(pid,str(args.get("name") or pid),dump(settings)))
        elif action=="project.config":
            authorize(db,"owner",pid)
            current=db.execute("SELECT name,settings FROM projects WHERE id=?",(pid,)).fetchone()
            settings={**json.loads(current["settings"]),**settings}
            db.execute("UPDATE projects SET name=?,settings=? WHERE id=?",(args.get("name") or current["name"],dump(settings),pid))
        else:
            raise ValueError("未知项目操作")
        return {"id":pid,"settings":project_settings(settings)}

    def call(self,action,args,actor="owner"):
        if actor!="owner" and action!="memory.propose":
            raise PermissionError("需要本地管理权限")
        if action.startswith("backup."):
            return self._backup(action,args)
        with self.transaction() as db:
            keyed = action in {"memory.review","memory.update","memory.archive","memory.restore","memory.retain","memory.delete"}
            key = args.get("idempotency_key") if keyed else None
            if not key:
                return self._operate(db,action,args,actor)
            if not isinstance(key,str) or len(key)>256:
                raise ValueError("幂等键应为短字符串")
            request_digest = hashlib.sha256(dump(args).encode()).hexdigest()
            previous = db.execute("SELECT digest,response FROM receipts WHERE client=? AND action=? AND token=?",
                                  (actor,action,key)).fetchone()
            if previous:
                if previous["digest"] != request_digest:
                    raise ValueError("幂等键已用于不同内容")
                return json.loads(previous["response"])
            result = self._operate(db,action,args,actor)
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",(actor,action,key,request_digest,dump(result)))
            return result

    def _operate(self,db,action,args,actor):
        if action.startswith("project."):
            return self._projects(db,action,args)
        if action.startswith("client."):
            return self._client(db,action,args)
        if action=="memory.propose":
            return self.propose(db,args,actor)
        if action=="memory.update":
            return self.update(db,args)
        if action=="memory.review":
            return self.review(db,args)
        if action=="memory.list":
            return self._list(db,args)
        if action=="memory.detail":
            return self._detail(db,args)
        if action=="memory.history":
            details=self._detail(db,args)
            if details["status"]=="forgotten":
                history=json.loads(db.execute("SELECT history FROM forgotten WHERE id=?",(args["id"],)).fetchone()[0])
            else:
                history=db.execute("SELECT snapshot FROM versions WHERE memory_id=? ORDER BY version",(args["id"],))
            return {"items":[unpack(json.loads(r["snapshot"])) for r in history]}
        if action in ("memory.archive","memory.restore","memory.retain","memory.delete"):
            row=checked(db,args)
            if action=="memory.archive":
                if row["kind"]=="mood" and row["expires"] and row["expires"]<=now():
                    return self.delete(db,row,True)
                return self.archive(db,row)
            if action=="memory.restore":
                return self.restore(db,row)
            if action=="memory.delete":
                return self.delete(db,row,args.get("confirm") is True)
            if row["status"]=="forgotten":
                raise ValueError("请先重拾记忆")
            self._remember(db,row)
            until=(datetime.now(timezone.utc)+timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.execute("""UPDATE memories SET retain_until=?,review_since=NULL,updated=?,version=version+1,
                 status=CASE WHEN evidence='verified' THEN 'active' ELSE 'inbox' END WHERE id=?""",(until,now(),row["id"]))
            sync_index(db,row["id"])
            return receipt(db.execute("SELECT * FROM memories WHERE id=?",(row["id"],)).fetchone())
        if action in ("session.end","task.end"):
            project,session=args["project"],args.get("session")
            authorize(db,"owner",project)
            if not session:
                raise ValueError("缺少会话标识")
            at=now()
            if action=="task.end":
                task=args.get("task")
                if not task:
                    raise ValueError("缺少任务标识")
                db.execute("INSERT OR IGNORE INTO ended_tasks VALUES(?,?,?,?)",(project,session,task,at))
                scope_filter,keys="(scope='task' OR kind='checkpoint') AND task=?",(project,session,task)
            else:
                db.execute("INSERT OR IGNORE INTO ended_sessions VALUES(?,?,?)",(project,session,at))
                scope_filter,keys="scope IN ('session','task')",(project,session)
            rows=db.execute("SELECT * FROM memories WHERE project=? AND session=? AND "+scope_filter+
                            " AND status!='forgotten' AND (expires IS NULL OR expires>?)",(*keys,at)).fetchall()
            for row in rows:
                self._remember(db,row)
                db.execute("UPDATE memories SET expires=?,version=version+1,updated=? WHERE id=?",(at,at,row["id"]))
                sync_index(db,row["id"])
            return {"ended":True,"affected":len(rows)}
        if action=="maintenance.run":
            return self.maintain(db,args)
        if action in ("memory.export","export.markdown"):
            clauses=["status!='forgotten'"]
            params=[]
            if args.get("project"):
                clauses.append("project=?")
                params.append(args["project"])
            lines=["# 本地记忆库",""]
            for row in db.execute("SELECT * FROM memories WHERE "+" AND ".join(clauses)+" ORDER BY project,id",params):
                lines.extend(["## "+row["title"],"",f'{row["project"]} · {row["region"]} · {row["id"]} · v{row["version"]}',"",
                              row["summary"],"",row["content"],"",dump(json.loads(row["payload"])),""])
                for source in db.execute("SELECT speaker,at,excerpt FROM sources WHERE memory_id=?",(row["id"],)):
                    lines.extend([f'> {source["speaker"]} · {source["at"]}',"> "+source["excerpt"].replace("\n","\n> "), ""])
            return {"markdown":"\n".join(lines)}
        if action=="audit.list":
            return {"items":audit_entries(db,min(200,max(1,int(args.get("limit",30)))))}
        raise ValueError("未知操作 "+action)

    @staticmethod
    def _fingerprint(path):
        digest=hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda:stream.read(1024*1024),b""):
                digest.update(block)
        return digest.hexdigest()

    @staticmethod
    def _verify(db):
        schema=db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if not schema or schema[0]!="1" or db.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("数据库结构或完整性校验失败")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("数据库关系校验失败")
        if db.execute("""SELECT 1 FROM memory_terms t JOIN memories m ON m.id=t.memory_id WHERE
                      m.status!='active' OR m.evidence!='verified' OR m.privacy!='shared' OR m.kind='mood' LIMIT 1""").fetchone():
            raise ValueError("活跃索引含不可召回记录")
        if db.execute("""SELECT 1 FROM memories m LEFT JOIN forgotten f ON f.id=m.id
                      WHERE (m.status='forgotten')!=(f.id IS NOT NULL) LIMIT 1""").fetchone():
            raise ValueError("遗忘层状态不一致")
        return {key:db.execute("SELECT COUNT(*) FROM "+key).fetchone()[0]
                for key in ("memories","sources","relations","forgotten","forgotten_relations","memory_terms")}

    def _backup(self,action,args):
        directory=self.path.parent/"backups"
        directory.mkdir(exist_ok=True)
        if action=="backup.list":
            return {"items":[{"name":p.name,"bytes":p.stat().st_size}
                             for p in sorted(directory.glob("memory-*.sqlite3"),reverse=True) if p.is_file() and not p.is_symlink()]}
        if action=="backup.create":
            key="memory-"+datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-")+uuid.uuid4().hex[:8]+".sqlite3"
            dst=directory/key
            tmp=dst.with_suffix(".part")
            try:
                with closing(self.connect()) as src,closing(sqlite3.connect(tmp)) as copy:
                    src.backup(copy)
                    counts=self._verify(copy)
                manifest={"sha256":self._fingerprint(tmp),"counts":counts}
                dst.with_suffix(".json").write_text(dump(manifest),encoding="utf-8")
                os.replace(tmp,dst)
                return {"name":key,**manifest}
            finally:
                tmp.unlink(missing_ok=True)
        if action not in ("backup.restore","backup.delete"):
            raise ValueError("未知备份操作")
        name=str(args.get("name") or "")
        if not re.fullmatch(r"memory-\d{8}-\d{6}-[a-f0-9]{8}\.sqlite3",name):
            raise ValueError("备份名称无效")
        src=directory/name
        if src.is_symlink() or not src.is_file() or src.resolve().parent!=directory.resolve():
            raise ValueError("备份不可用")
        if action=="backup.delete":
            if args.get("confirm") is not True:
                return {"name":name,"preview":True}
            src.unlink()
            src.with_suffix(".json").unlink(missing_ok=True)
            return {"name":name,"deleted":True}
        # No user-supplied DB is attached to the live connection. Inspect a separate
        # restored database; SQLite's online backup replaces the live contents atomically.
        import tempfile
        manifest=json.loads(src.with_suffix(".json").read_text(encoding="utf-8"))
        if not hmac.compare_digest(self._fingerprint(src),manifest["sha256"]):
            raise ValueError("备份摘要不匹配")
        with tempfile.TemporaryDirectory(prefix="restore-",dir=directory) as temp:
            with closing(sqlite3.connect(Path(temp)/"candidate.sqlite3")) as staged:
                with closing(sqlite3.connect(src.as_uri()+"?mode=ro",uri=True)) as source:
                    source.backup(staged)
                # Version-one snapshots created before project/task controls have no lifecycle rows.
                staged.executescript(LIFECYCLE_SCHEMA)
                from . import workflows
                workflows.init_schema(staged)
                counts=self._verify(staged)
                if counts!=manifest["counts"]:
                    raise ValueError("备份计数不匹配")
                preview={"name":name,"counts":counts,"warning":"恢复会替换当前数据库，备份可能重新引入已删除的内容。"}
                if args.get("confirm") is not True:
                    return {**preview,"preview":True}
                with closing(self.connect()) as live:
                    live_clients={r["id"]:r["token_hash"] for r in live.execute("SELECT id,token_hash FROM clients WHERE revoked=0")}
                    live_grants={(r["client"],r["project"]):r["can_write"] for r in live.execute("SELECT * FROM grants")}
                    for project,archived_at in live.execute("SELECT project,archived_at FROM archived_projects"):
                        staged.execute("""INSERT OR IGNORE INTO archived_projects(project,archived_at)
                            SELECT id,? FROM projects WHERE id=?""",(archived_at,project))
                    for client,token in staged.execute("SELECT id,token_hash FROM clients").fetchall():
                        if live_clients.get(client)!=token:
                            staged.execute("UPDATE clients SET revoked=1 WHERE id=?",(client,))
                            staged.execute("DELETE FROM grants WHERE client=?",(client,))
                    for client,project,write in staged.execute("SELECT client,project,can_write FROM grants").fetchall():
                        if (client,project) not in live_grants:
                            staged.execute("DELETE FROM grants WHERE client=? AND project=?",(client,project))
                        elif write and not live_grants[client,project]:
                            staged.execute("UPDATE grants SET can_write=0 WHERE client=? AND project=?",(client,project))
                    staged.execute("DELETE FROM recall_cache")
                    staged.execute("DELETE FROM recall_turns")
                    touch(staged)
                    staged.commit()
                    staged.backup(live)
                    return {**preview,"restored":True}
