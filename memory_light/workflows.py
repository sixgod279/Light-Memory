"""Local event intake, project habits, problem cards, resumable tasks and handoffs."""
import hashlib
import json
import re
import secrets
import sqlite3
import unicodedata
from datetime import datetime, timedelta

from .store import authorize, checked, dump, iso, new_id, now, project_settings, sync_index, visible


def init_schema(db):
    from . import enrichment
    enrichment.init_schema(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS intake(seq INTEGER PRIMARY KEY, project TEXT NOT NULL,
        client TEXT NOT NULL,event_id TEXT NOT NULL,session TEXT NOT NULL,turn TEXT NOT NULL,
        speaker TEXT NOT NULL,at TEXT NOT NULL,event_type TEXT NOT NULL,excerpt TEXT NOT NULL,
        data TEXT NOT NULL,digest TEXT NOT NULL,state TEXT NOT NULL,result TEXT NOT NULL DEFAULT '{}',
        UNIQUE(project,client,event_id));
    CREATE INDEX IF NOT EXISTS pending_events ON intake(state,seq);
    CREATE TABLE IF NOT EXISTS mood_turns(project TEXT NOT NULL,session TEXT NOT NULL,turn TEXT NOT NULL,
        memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,PRIMARY KEY(project,session,turn));
    CREATE TABLE IF NOT EXISTS observations(seq INTEGER PRIMARY KEY,project TEXT NOT NULL,
        session TEXT NOT NULL,turn TEXT NOT NULL,task_type TEXT NOT NULL,attribute TEXT NOT NULL,
        behavior TEXT NOT NULL,polarity TEXT NOT NULL,at TEXT NOT NULL,
        memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
        UNIQUE(project,session,turn,task_type,attribute));
    CREATE INDEX IF NOT EXISTS observation_group ON observations(project,task_type,attribute,behavior,at);
    CREATE TABLE IF NOT EXISTS habit_groups(project TEXT NOT NULL,task_type TEXT NOT NULL,
        attribute TEXT NOT NULL,behavior TEXT NOT NULL,candidate TEXT,rejected_through INTEGER DEFAULT 0,
        PRIMARY KEY(project,task_type,attribute,behavior));
    CREATE TABLE IF NOT EXISTS suppressed_habits(signature TEXT PRIMARY KEY,candidate TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS problem_keys(project TEXT NOT NULL,fingerprint TEXT NOT NULL,
        id TEXT PRIMARY KEY REFERENCES memories(id) ON DELETE CASCADE);
    CREATE INDEX IF NOT EXISTS problem_matches ON problem_keys(project,fingerprint);
    CREATE TABLE IF NOT EXISTS problem_origins(project TEXT NOT NULL,origin TEXT NOT NULL,client TEXT NOT NULL,
        id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,digest TEXT NOT NULL,PRIMARY KEY(project,origin));
    CREATE TABLE IF NOT EXISTS problem_receipts(project TEXT NOT NULL,client TEXT NOT NULL,token TEXT NOT NULL,
        digest TEXT NOT NULL,id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,receipt TEXT NOT NULL,
        PRIMARY KEY(project,client,token));
    CREATE TABLE IF NOT EXISTS handoffs(id TEXT PRIMARY KEY,project TEXT NOT NULL,sender TEXT NOT NULL,
        receiver TEXT NOT NULL,brief TEXT NOT NULL,refs TEXT NOT NULL,deadline TEXT NOT NULL,
        created TEXT NOT NULL,state TEXT NOT NULL,claim TEXT NOT NULL DEFAULT '',
        result TEXT NOT NULL DEFAULT '',result_refs TEXT NOT NULL DEFAULT '[]',finished TEXT,
        request_key TEXT NOT NULL,digest TEXT NOT NULL,UNIQUE(sender,project,request_key));
    CREATE INDEX IF NOT EXISTS handoff_expiry ON handoffs(state,deadline);
    CREATE TABLE IF NOT EXISTS handoff_claims(id TEXT PRIMARY KEY REFERENCES handoffs(id) ON DELETE CASCADE,
        attempt TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS handoff_requests(id TEXT PRIMARY KEY REFERENCES handoffs(id) ON DELETE CASCADE,
        user_request TEXT NOT NULL,requested_at TEXT NOT NULL);
    """)


def required_text(data, key, limit=500):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value)>limit:
        raise ValueError(f"{key} 需提供 1–{limit} 个字符")
    return value.strip()


def require_owner(actor):
    if actor != "owner":
        raise PermissionError("请在本机管理页操作")


def settings(db, project):
    raw=db.execute("SELECT settings FROM projects WHERE id=?", (project,)).fetchone()[0]
    return project_settings(json.loads(raw))


def digest(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def shift(moment, **delta):
    return (datetime.fromisoformat(moment.replace("Z", "+00:00"))+timedelta(**delta)).isoformat(timespec="seconds").replace("+00:00","Z")


def ids(value):
    if not isinstance(value,list) or len(value)>64 or any(not isinstance(x,str) or len(x)>150 for x in value):
        raise ValueError("refs 需要至多 64 个记忆 ID")
    return list(dict.fromkeys(value))


def current_refs(db, project, references, *actors):
    accepted=[]
    for identity in references:
        todo=[identity]
        visited=set()
        while todo:
            item=todo.pop()
            if not isinstance(item,str):
                break
            if item in visited:
                continue
            visited.add(item)
            row=db.execute("SELECT * FROM memories WHERE id=?", (item,)).fetchone()
            if (not row or row["project"] not in (project,"*") or row["status"]!="active"
                or row["evidence"]!="verified" or row["privacy"]!="shared"
                or row["kind"] in ("mood","observation") or row["expires"] and row["expires"]<=now()
                or not all(visible(db,actor,row) for actor in actors)):
                break
            if row["kind"]=="checkpoint":
                linked=json.loads(row["payload"]).get("refs",[])
                if not isinstance(linked,list):
                    break
                todo.extend(linked)
        else:
            accepted.append(identity)
    return accepted


def problem_payload(value):
    allowed=("original","symptom","error_code","expected","component","environment","version","preconditions",
             "tried","hypothesis","steps","short_answer","applicable_when","invalid_when","aliases","tags","root_cause")
    data={k:value[k] for k in allowed if k in value}
    if "steps" in data and not isinstance(data["steps"],list):
        raise ValueError("steps 需要有序数组")
    if len(dump(data))>16000:
        raise ValueError("问题卡过长")
    return data


def capture_problem(store,db,args,actor):
    project=required_text(args,"project")
    authorize(db,actor,project,True)
    title=required_text(args,"title")
    payload=problem_payload(args.get("payload",{}))
    source=args.get("source",{})
    identity=[project,payload.get("component",""),payload.get("environment",""),
              payload.get("version",""),payload.get("symptom") or title]
    normalized=lambda x: "".join(unicodedata.normalize("NFKC",dump(x)).casefold().split())
    key=digest([normalized(v) for v in identity])
    base={"kind":"problem","project":project,"scope":"global" if project=="*" else "project","title":title,
          "summary":payload.get("short_answer") or args.get("summary") or str(payload.get("symptom") or title),
          "content":str(args.get("content") or ""),
          "source":source,"payload":dict(payload,status="pending" if payload.get("steps") or payload.get("short_answer") else "unresolved"),
          "privacy":args.get("privacy","shared"),"idempotency_key":required_text(args,"idempotency_key")}
    request_key=(project,actor,base["idempotency_key"])
    request_digest=digest(base)
    prior=db.execute("""SELECT p.*,m.status FROM problem_receipts p JOIN memories m ON p.id=m.id
            WHERE p.project=? AND p.client=? AND p.token=?""",request_key).fetchone()
    if prior:
        if prior["digest"]!=request_digest:
            raise ValueError("幂等键与已保存的问题内容不符")
        return {"state":"duplicate"} if prior["status"]=="forgotten" else json.loads(prior["receipt"])
    # Event delivery keys belong to a client. Original source turns can be retransmitted
    # by several clients, while another reproduction of the symptom is a new observation.
    marker=source.get("event_id") or ([source["session"],source["turn"]] if source.get("session") and source.get("turn") else None)
    origin=digest([marker,key]) if marker else None
    signature=digest([title,payload,source.get("excerpt")])
    if origin:
        previous=db.execute("""SELECT p.*,m.status,m.evidence,m.version FROM problem_origins p
             JOIN memories m ON m.id=p.id WHERE p.project=? AND p.origin=?""",(project,origin)).fetchone()
        if previous:
            if previous["digest"]!=signature:
                raise ValueError("同一来源的问题已有不同内容，请核对并更新原卡")
            if previous["status"]=="forgotten" or actor not in ("owner",previous["client"]):
                return {"state":"duplicate"}
            return {k:previous[k] for k in ("id","status","evidence","version")}
    receipt=store.propose(db,base,actor)
    db.execute("INSERT OR IGNORE INTO problem_keys VALUES(?,?,?)",(project,key,receipt["id"]))
    if origin:
        db.execute("INSERT INTO problem_origins VALUES(?,?,?,?,?)",(project,origin,actor,receipt["id"],signature))
    possible=db.execute("""SELECT m.* FROM problem_keys k JOIN memories m ON k.id=m.id
            WHERE k.project=? AND k.fingerprint=? AND m.id!=? AND m.status!='forgotten' LIMIT 20""",
            (project,key,receipt["id"]))
    matches=[r["id"] for r in possible if visible(db,actor,r) and (actor=="owner" or r["status"]=="active")]
    reply=dict(receipt,possible_matches=matches)
    db.execute("INSERT INTO problem_receipts VALUES(?,?,?,?,?,?)",(*request_key,request_digest,receipt["id"],dump(reply)))
    return reply


def verify_problem(store,db,args,actor):
    require_owner(actor)
    row=checked(db,args)
    if row["kind"]!="problem" or row["status"]=="forgotten":
        raise ValueError("问题卡不可用")
    record=dict(args.get("verification",{}))
    for key in ("method","by","source","criteria","result"):
        required_text(record,key,3000)
    record["at"]=iso(record.get("at") or now())
    outcome=args.get("outcome","verified")
    if outcome not in ("verified","invalid","unresolved"):
        raise ValueError("未知验证状态")
    payload=json.loads(row["payload"])
    expected=payload.get("expected")
    if expected and record["criteria"]!=expected and not args.get("acceptance_confirmed"):
        raise ValueError("验收条件不同，请确认关联后再写入")
    payload.update(verification=record,status=outcome)
    payload.setdefault("validations",[]).append(dict(record,outcome=outcome))
    if "steps" in args or "short_answer" in args:
        payload.update(problem_payload({k:args[k] for k in ("steps","short_answer") if k in args}))
    if outcome=="verified" and (not payload.get("steps") or not payload.get("short_answer")):
        raise ValueError("验证通过的卡片需要解决步骤和短答案")
    updated=store.update(db,{"id":row["id"],"expected_version":row["version"],"payload":payload,
                             "summary":payload.get("short_answer") or row["summary"]})
    if outcome=="unresolved":
        return updated
    return store.review(db,{"id":row["id"],"expected_version":updated["version"],
                        "decision":"confirm" if outcome=="verified" else "invalidate","verification":record,
                        "acceptance_confirmed":args.get("acceptance_confirmed") is True})


def similar_problems(db,identity):
    row=db.execute("""SELECT p.project,p.fingerprint FROM problem_keys p JOIN memories m ON m.id=p.id
                   WHERE p.id=? AND m.status!='forgotten'""",(identity,)).fetchone()
    if not row:
        return []
    return [dict(r) for r in db.execute("""SELECT m.id,m.title,m.version,m.evidence FROM problem_keys p
           JOIN memories m ON m.id=p.id WHERE p.project=? AND p.fingerprint=? AND p.id!=? AND m.status!='forgotten'
           ORDER BY (m.evidence='verified') DESC,m.updated DESC LIMIT 12""",(row["project"],row["fingerprint"],identity))]


def merge_problem(store,db,args,actor):
    require_owner(actor)
    draft=checked(db,args)
    target=checked(db,{"id":args.get("target"),"expected_version":args.get("target_version")})
    if (draft["status"]!="inbox" or draft["kind"]!="problem" or target["kind"]!="problem"
        or target["project"]!=draft["project"] or target["id"] not in {r["id"] for r in similar_problems(db,draft["id"])}):
        raise ValueError("请选择同一指纹的待入问题和保留卡片")
    if draft["privacy"]!=target["privacy"]:
        raise ValueError("合并前须核对两张卡片的共享范围")
    # Retain the working answer and its verification history on the canonical card.
    # Move the original evidence with its actual speaker/time, without cloning the source.
    store._remember(db,target)
    db.execute("UPDATE sources SET memory_id=? WHERE memory_id=?",(target["id"],draft["id"]))
    db.execute("UPDATE memories SET version=version+1,updated=? WHERE id=?",(now(),target["id"]))
    sync_index(db,target["id"])
    db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,'替代')",(target["id"],draft["id"]))
    store.archive(db,draft,"confirmed_duplicate")
    return {"id":target["id"],"version":target["version"]+1,"merged":draft["id"]}


def observe(store, db, args, actor):
    project=required_text(args,"project")
    authorize(db,actor,project,True)
    if args.get("origin",args.get("speaker"))!="user":
        return {"state":"skipped","reason":"只采纳用户选择、修改或反馈"}
    session,turn,task,attribute,behavior=[required_text(args,k) for k in
                                         ("session","turn","task_type","attribute","behavior")]
    excerpt=required_text(args,"excerpt",1500)
    at=iso(args.get("at") or now())
    if at>now():
        raise ValueError("观察时间在未来")
    group=(project,task,attribute,behavior)
    blocked=db.execute("SELECT candidate FROM suppressed_habits WHERE signature=?",(digest(group),)).fetchone()
    if blocked:
        restored=db.execute("SELECT status FROM memories WHERE id=?",(blocked["candidate"],)).fetchone()
        if restored and restored["status"]=="active":
            db.execute("DELETE FROM suppressed_habits WHERE signature=?",(digest(group),))
        else:
            return {"state":"skipped","reason":"该习惯已遗忘"}
    unique=(project,session,turn,task,attribute)
    polarity=args.get("polarity","support")
    if polarity not in ("support","against"):
        raise ValueError("polarity 需要 support 或 against")
    duplicate=db.execute("""SELECT memory_id FROM observations WHERE
              project=? AND session=? AND turn=? AND task_type=? AND attribute=?""",unique).fetchone()
    if duplicate:
        return {"state":"duplicate"}
    source={"client":actor,"session":session,"turn":turn,"speaker":"user","excerpt":excerpt,"at":at}
    # Observations remain local. Only a separately confirmed habit can enter an AI's pack.
    obs=store.propose(db,{"kind":"observation","privacy":"local","project":project,
        "title":attribute,"summary":behavior,"source":source,"payload":{"polarity":polarity},
        "idempotency_key":"observation:"+digest(unique)}, "owner")
    if not db.execute("SELECT 1 FROM memories WHERE id=? AND status!='forgotten'",(obs["id"],)).fetchone():
        return {"state":"skipped"}
    db.execute("""INSERT INTO observations(project,session,turn,task_type,attribute,behavior,polarity,at,memory_id)
                  VALUES(?,?,?,?,?,?,?,?,?)""",(*unique,behavior,polarity,at,obs["id"]))
    db.execute("INSERT OR IGNORE INTO habit_groups(project,task_type,attribute,behavior) VALUES(?,?,?,?)",group)
    group_where="project=? AND task_type=? AND attribute=? AND behavior=?"
    current=db.execute("SELECT * FROM habit_groups WHERE "+group_where,group).fetchone()
    evidence=db.execute("""SELECT o.* FROM observations o JOIN memories m ON m.id=o.memory_id
                        WHERE o.project=? AND o.task_type=? AND o.attribute=? AND o.behavior=?
                          AND o.at>=? AND m.status!='forgotten' ORDER BY o.seq""", (*group,shift(now(),days=-30))).fetchall()
    supporters=[r for r in evidence if r["polarity"]=="support"]
    if len(supporters)<3 or len({r["session"] for r in supporters})<2:
        return {"state":"observed"}
    if current["candidate"]:
        candidate=db.execute("SELECT status FROM memories WHERE id=?",(current["candidate"],)).fetchone()
        if candidate and candidate["status"]!="forgotten":
            db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,'依据')",(current["candidate"],obs["id"]))
            db.execute("UPDATE memories SET updated=? WHERE id=? AND status='inbox'",(now(),current["candidate"]))
        return {"state":"observed"}
    if supporters[-1]["seq"]<=current["rejected_through"]:
        return {"state":"observed"}
    proposal=store.propose(db,{"kind":"habit","project":project,"title":attribute,"summary":behavior,
                  "payload":{"task_type":task,"attribute":attribute,"behavior":behavior},
                  "source":source,"idempotency_key":"habit:"+digest([group,supporters[-1]["seq"]])},"owner")
    db.executemany("INSERT OR IGNORE INTO relations VALUES(?,?,'依据')",
                   [(proposal["id"],r["memory_id"]) for r in evidence])
    db.execute("UPDATE habit_groups SET candidate=? WHERE "+group_where,(proposal["id"],*group))
    return {"state":"candidate","id":proposal["id"]}


def review_habit(store,db,args,actor):
    require_owner(actor)
    row=checked(db,args)
    if row["kind"]!="habit" or row["status"]=="forgotten":
        raise ValueError("候选不可用")
    decision=args.get("decision")
    if decision not in ("confirm","reject"):
        raise ValueError("请选择 confirm 或 reject")
    if decision=="confirm" and "changes" in args:
        changes=args["changes"]
        data=json.loads(row["payload"])
        data.update({k:changes[k] for k in ("task_type","attribute","behavior","audience","exceptions") if k in changes})
        updated=store.update(db,{"id":row["id"],"expected_version":row["version"],"payload":data,
                 "title":data["attribute"],"summary":data["behavior"]})
        args=dict(args,expected_version=updated["version"])
    return store.review(db,args)


def forget_habit(store,db,args,actor):
    require_owner(actor)
    row=checked(db,args)
    if row["kind"]!="habit" or row["status"]=="forgotten":
        raise ValueError("习惯不可用")
    sources=db.execute("""SELECT m.* FROM relations r JOIN memories m ON m.id=r.dst
                          WHERE r.src=? AND r.type='依据' AND m.kind='observation'""",(row["id"],)).fetchall()
    if args.get("erase_observations") and args.get("confirm") is not True:
        return {"preview":True,"id":row["id"],"observations":[r["id"] for r in sources],"version":row["version"]}
    archived=store.archive(db,row,"user-forgot-habit")
    if args.get("erase_observations"):
        for r in sources:
            store.delete(db,r,True)
    return dict(archived,observations_erased=len(sources) if args.get("erase_observations") else 0)


def save_checkpoint(store,db,args,actor):
    project,session,task=[required_text(args,k) for k in ("project","session","task")]
    authorize(db,actor,project,True)
    if db.execute("SELECT 1 FROM ended_sessions WHERE project=? AND session=?",(project,session)).fetchone():
        raise ValueError("会话已结束")
    references=ids(args.get("refs",[]))
    if current_refs(db,project,references,actor)!=references:
        raise ValueError("断点引用不可用")
    fields={k:args.get(k,"") for k in ("goal","tried","result","todo")}
    if not any(fields.values()) or len(dump(fields))>6000:
        raise ValueError("需要精简的目标、尝试、结果或待办")
    source=args.get("source",{"session":session,"turn":args.get("turn",task),"speaker":"agent",
                            "excerpt":str(fields["goal"])[:200] or "任务断点"})
    fields["refs"]=references
    key=required_text(args,"idempotency_key")
    old=db.execute("""SELECT id,version FROM memories WHERE project=? AND session=? AND task=?
                   AND kind='checkpoint' AND status='active'""",(project,session,task)).fetchall()
    # A checkpoint is a scoped account of progress, never a verified solution.
    receipt=store.propose(db,{"project":project,"session":session,"task":task,"scope":"session",
         "kind":"checkpoint","title":"任务断点","summary":str(fields["goal"])[:180] or "任务进度",
         "payload":fields,"source":dict(source,client=actor),"idempotency_key":"checkpoint:"+digest([actor,key]),
         "confirmed":True},"owner")
    if any(r["id"]==receipt["id"] for r in old):
        return receipt
    # Replaying an older committed checkpoint must never supersede the current one.
    live=db.execute("SELECT status,evidence FROM memories WHERE id=?",(receipt["id"],)).fetchone()
    if not live or live["status"]!="active" or live["evidence"]!="verified":
        return receipt
    for previous in old:
        store.review(db,{"id":previous["id"],"expected_version":previous["version"],"decision":"invalidate"})
        db.execute("INSERT OR IGNORE INTO relations VALUES(?,?,'替代')",(receipt["id"],previous["id"]))
    db.executemany("INSERT OR IGNORE INTO relations VALUES(?,?,'依据')",[(receipt["id"],r) for r in references])
    return receipt


def get_checkpoint(db,args,actor):
    require_owner(actor)
    project=required_text(args,"project")
    authorize(db,actor,project)
    conditions=["project=?","kind='checkpoint'","status='active'","evidence='verified'",
                "(expires IS NULL OR expires>?)"]
    params=[project,now()]
    for key in ("task","session"):
        if args.get(key):
            conditions.append(key+"=?")
            params.append(args[key])
    for r in db.execute("SELECT * FROM memories WHERE "+" AND ".join(conditions)+" ORDER BY updated DESC,rowid DESC LIMIT 5",params):
        data=json.loads(r["payload"])
        refs=data.get("refs",[])
        if current_refs(db,project,refs,actor)==refs:
            return {"id":r["id"],"version":r["version"],**data}
    return {"outcome":"miss"}


def before_archive(db,identity):
    """Immediately withdraw derived material that quotes a retired source."""
    for group in db.execute("SELECT project,task_type,attribute,behavior FROM habit_groups WHERE candidate=?",(identity,)):
        db.execute("INSERT OR REPLACE INTO suppressed_habits VALUES(?,?)",(digest(tuple(group)),identity))
    invalidate_checkpoints(db,identity)


def invalidate_checkpoints(db,identity):
    rows=db.execute("""WITH RECURSIVE downstream(id) AS (
           SELECT ? UNION SELECT m.id FROM downstream p JOIN relations e ON e.dst=p.id AND e.type='依据'
           JOIN memories m ON e.src=m.id WHERE m.kind='checkpoint' AND m.status!='forgotten')
           SELECT m.id FROM downstream d JOIN memories m ON d.id=m.id WHERE m.id!=?""",(identity,identity)).fetchall()
    for r in rows:
        # Without per-field attribution none of the four copied fields can be safely reused.
        db.execute("""UPDATE memories SET summary='依据已变更',content='',payload='{}',status='inbox',
                 evidence='pending',version=version+1,updated=? WHERE id=?""",(now(),r["id"]))
        db.execute("DELETE FROM sources WHERE memory_id=?",(r["id"],))
        db.execute("DELETE FROM versions WHERE memory_id=?",(r["id"],))
        sync_index(db,r["id"])


def before_delete(db,identity):
    before_archive(db,identity)
    db.execute("UPDATE intake SET result='{}' WHERE json_extract(result,'$.id')=?",(identity,))
    # Clear aggregation keys when the last independent observation or its habit is removed.
    db.execute("""DELETE FROM habit_groups WHERE candidate=? OR
                 (EXISTS (SELECT 1 FROM observations o WHERE o.memory_id=? AND o.project=habit_groups.project
                 AND o.task_type=habit_groups.task_type AND o.attribute=habit_groups.attribute AND o.behavior=habit_groups.behavior)
                 AND NOT EXISTS (SELECT 1 FROM observations o WHERE o.memory_id!=? AND o.project=habit_groups.project
                 AND o.task_type=habit_groups.task_type AND o.attribute=habit_groups.attribute AND o.behavior=habit_groups.behavior))""",
               (identity,identity,identity))


EVENT_FIELDS={
    "note":("title","summary","origin"),
    "problem":("title","payload","signal","acceptance","observed","origin"),
    "observation":("task_type","attribute","behavior","origin","polarity"),
    "checkpoint":("goal","tried","result","todo","refs","task"),
    "mood":("agent_tone","user_report","inference","origin"),
}


def event_status(row):
    return {"event_id":row["event_id"],"state":row["state"],"result":json.loads(row["result"])}


def submit_event(db,args,actor):
    project,event_id,session,turn,speaker=[required_text(args,k) for k in ("project","event_id","session","turn","speaker")]
    authorize(db,actor,project,True)
    if args.get("consent") is not True:
        raise ValueError("需要确认允许保存该事件的最小片段")
    if speaker not in ("user","agent","assistant","tool","import"):
        raise ValueError("未知来源角色")
    kind=args.get("event_type","note")
    if kind not in EVENT_FIELDS or not isinstance(args.get("data",{}),dict):
        raise ValueError("不支持的事件类型")
    data={k:args["data"][k] for k in EVENT_FIELDS[kind] if k in args.get("data",{})}
    if kind=="problem":
        data["payload"]=problem_payload(data.get("payload",{}))
    excerpt=required_text(args,"excerpt",1500)
    if len(dump(data))>16000:
        raise ValueError("事件字段过长")
    at=iso(args.get("at")) or now()
    # Exclude the generated receipt time from the identity of a retried request.
    labels=args.get("data",{}).get("mood",{})
    if not isinstance(labels,dict) or any(not isinstance(v,str) or len(v)>200 for v in labels.values()):
        raise ValueError("情绪标注应为简短的文本字段")
    labels={k:labels[k] for k in ("agent_tone","user_report","inference") if k in labels}
    signature=digest([kind,session,turn,speaker,args.get("at"),excerpt,data,labels])
    config=settings(db,project)
    skipped=(kind=="mood" and not config.get("capture_mood")) or (kind=="problem" and not config.get("capture_problems"))
    state="skipped" if skipped else "queued"
    if config.get("capture_mood") and kind!="mood":
        data["_mood"]=labels
    row=db.execute("SELECT * FROM intake WHERE project=? AND client=? AND event_id=?",(project,actor,event_id)).fetchone()
    if row:
        if row["digest"]!=signature:
            raise ValueError("事件 ID 与已保存内容不一致")
        if row["state"]!="failed" or args.get("retry") is not True:
            return event_status(row)
        db.execute("UPDATE intake SET state=?,data=?,excerpt=?,result='{}' WHERE seq=?",
                   (state,dump({} if skipped else data),"" if skipped else excerpt,row["seq"]))
        return {"event_id":event_id,"state":state,"result":{}}
    db.execute("""INSERT INTO intake(project,client,event_id,session,turn,speaker,at,event_type,excerpt,data,digest,state)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(project,actor,event_id,session,turn,speaker,at,kind,
                         "" if skipped else excerpt,dump({} if skipped else data),signature,state))
    return {"event_id":event_id,"state":state,"result":{}}


def save_mood(store,db,row,labels):
    cfg=settings(db,row["project"])
    if not cfg.get("capture_mood"):
        return {"state":"skipped"}
    expires=shift(row["at"],days=int(cfg.get("mood_days",7)))
    if expires<=now():
        return {"state":"skipped"}
    values={k:str(labels.get(k) or "")[:200] for k in ("agent_tone","user_report","inference")}
    if row["speaker"]=="user":
        stated=re.search(r"我(?:现在|感觉|觉得|很|有点|有些){0,2}(不开心|开心|高兴|平静|兴奋|紧张|焦虑|沮丧|放心)",row["excerpt"])
        if stated and not values["user_report"]:
            values["user_report"]=stated.group(1)
        if not values["inference"] and re.search(r"终于.{0,12}(跑通|解决|成功)",row["excerpt"]):
            values["inference"]="可能松了一口气"
    if not values["inference"]:
        values["inference"]="无法判断"
    identity=(row["project"],row["session"],row["turn"])
    origin={k:row[k] for k in ("client","session","turn","speaker","at","excerpt")}
    old=db.execute("""SELECT m.* FROM mood_turns t JOIN memories m ON t.memory_id=m.id
                      WHERE t.project=? AND t.session=? AND t.turn=?""",identity).fetchone()
    if old:
        if old["status"]=="forgotten" or old["expires"] and old["expires"]<=now():
            return {"state":"skipped"}
        prior=json.loads(old["payload"])
        merged={k:prior.get(k) if prior.get(k) not in (None,"","无法判断") else v for k,v in values.items()}
        if merged!=prior:
            out=store.update(db,{"id":old["id"],"expected_version":old["version"],"payload":merged,
                 "summary":merged["user_report"] or merged["inference"],"confirmed":True})
            db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)",
                       (new_id("s"),old["id"],row["client"],*identity,row["speaker"],row["at"],row["excerpt"]))
            return out
        return {"id":old["id"],"state":"observed"}
    out=store.propose(db,{"project":row["project"],"session":row["session"],"kind":"mood","privacy":"local",
        "title":"对话语气与情绪","summary":values["user_report"] or values["inference"],"payload":values,"source":origin,
        "expires":expires,"confirmed":True,"idempotency_key":"mood:"+digest(identity)},"owner")
    if not db.execute("SELECT 1 FROM memories WHERE id=? AND status!='forgotten'",(out["id"],)).fetchone():
        return {"state":"skipped"}
    db.execute("INSERT INTO mood_turns VALUES(?,?,?,?)",(*identity,out["id"]))
    return out


def process_event(store,db,row):
    project,actor,kind=row["project"],row["client"],row["event_type"]
    authorize(db,actor,project,True)
    origin=dict(client=actor,session=row["session"],turn=row["turn"],at=row["at"],
                speaker=row["speaker"],excerpt=row["excerpt"])
    key="event:"+digest([project,actor,row["event_id"]])
    data=json.loads(row["data"])
    config=settings(db,project)
    base=dict(project=project,session=row["session"],turn=row["turn"],source=origin,idempotency_key=key)
    if kind=="mood":
        return save_mood(store,db,row,data)
    if "_mood" in data and row["speaker"] in ("user","agent","assistant"):
        save_mood(store,db,row,data.pop("_mood"))
    if kind=="checkpoint":
        return save_checkpoint(store,db,dict(data,**base),actor)
    if kind=="observation":
        return observe(store,db,dict(data,**base,at=row["at"],excerpt=row["excerpt"],
                    speaker=row["speaker"],origin=row["speaker"] if row["speaker"]!="user" else data.get("origin","user")),actor)
    if kind=="problem":
        signal=data.get("signal")
        if not config.get("capture_problems") or signal not in ("high_value","user_confirmed","validated"):
            return {"state":"skipped"}
        if signal in ("user_confirmed","high_value") and row["speaker"]!="user":
            return {"state":"skipped"}
        if signal=="validated" and (row["speaker"]!="tool" or not data.get("observed") or
               not data.get("acceptance") or data["acceptance"]!=data["payload"].get("expected")):
            return {"state":"skipped"}
        return capture_problem(store,db,dict(base,title=data.get("title",row["excerpt"][:80]),payload=data["payload"]),actor)
    return store.propose(db,dict(base,kind="fact",title=data.get("title") or row["excerpt"][:80],
                   summary=data.get("summary") or row["excerpt"][:200],
                   payload={"origin":data.get("origin",row["speaker"])}),actor)


def expire_handoffs(db):
    return db.execute("""UPDATE handoffs SET state='timeout',claim='',finished=?
        WHERE state IN ('queued','claimed') AND deadline<=?""",(now(),now())).rowcount


def handoff_view(db,row,actor):
    authorize(db,actor,row["project"])
    if actor not in ("owner",row["sender"],row["receiver"]):
        raise PermissionError("交接不可用")
    if row["state"] in ("queued","claimed") and not db.execute(
            "SELECT 1 FROM handoff_requests WHERE id=?", (row["id"],)).fetchone():
        return {"id":row["id"],"state":"awaiting_user_request","outcome":"unavailable"}
    cohort=(row["sender"],row["receiver"])
    refs=json.loads(row["refs"])
    result_refs=json.loads(row["result_refs"])
    try:
        for member in cohort:
            authorize(db,member,row["project"])
        allowed=current_refs(db,row["project"],refs,*cohort)
        allowed_result=current_refs(db,row["project"],result_refs,*cohort)
    except PermissionError:
        allowed,allowed_result=[],[]
        return {"id":row["id"],"state":row["state"],"outcome":"unavailable"}
    # A description/result may summarize its references; hide such text if a reference retires.
    return {"id":row["id"],"project":row["project"],"from":row["sender"],"to":row["receiver"],
            "state":row["state"],"summary":row["brief"] if allowed==refs else "",
            "refs":allowed,"result":row["result"] if allowed_result==result_refs and allowed==refs else "",
            "result_refs":allowed_result,"deadline":row["deadline"],"created":row["created"],"finished":row["finished"]}


def handoff(store,db,action,args,actor):
    expire_handoffs(db)
    if action in ("handoff.request","handoff.create"):
        sender=actor
        if action=="handoff.request":
            require_owner(actor)
            instruction=required_text(args,"user_request",4000)
            sender=required_text(args,"sender") if "sender" in args else actor
        project,receiver,brief,key=[required_text(args,k,4000 if k=="summary" else 500)
                                    for k in ("project","to","summary","idempotency_key")]
        authorize(db,sender,project,True)
        authorize(db,receiver,project)
        if receiver in ("owner",sender) or args.get("parent_id") or args.get("parent_task"):
            raise ValueError("请选择另一位已登记接收端并创建一跳交接")
        refs=ids(args.get("refs",[]))
        if current_refs(db,project,refs,sender,receiver)!=refs:
            raise ValueError("引用不可用于交接")
        request_hash=digest([receiver,brief,refs,args.get("deadline")])
        previous=db.execute("SELECT * FROM handoffs WHERE sender=? AND project=? AND request_key=?",
                            (sender,project,key)).fetchone()
        if previous:
            if previous["digest"]!=request_hash:
                raise ValueError("重复键的交接内容不同")
            if action=="handoff.request" and previous["state"] in ("queued","claimed"):
                db.execute("INSERT OR IGNORE INTO handoff_requests VALUES(?,?,?)",
                           (previous["id"],instruction,now()))
            return handoff_view(db,previous,actor)
        if action!="handoff.request":
            raise PermissionError("只有用户本次主动指定任务和接收方后，才能从本机用户入口发起交接")
        deadline=iso(args.get("deadline")) or shift(now(),days=1)
        if deadline<=now():
            raise ValueError("交接期限已过")
        identity=new_id("h")
        db.execute("""INSERT INTO handoffs(id,project,sender,receiver,brief,refs,deadline,created,state,request_key,digest)
                    VALUES(?,?,?,?,?,?,?,?,'queued',?,?)""",(identity,project,sender,receiver,brief,dump(refs),deadline,now(),key,request_hash))
        db.execute("INSERT INTO handoff_requests VALUES(?,?,?)",(identity,instruction,now()))
    elif action=="handoff.list":
        project=required_text(args,"project")
        authorize(db,actor,project)
        limit=min(100,max(1,int(args.get("limit",30))))
        rows=db.execute("""SELECT * FROM handoffs WHERE project=? AND (?='owner' OR receiver=? OR sender=?)
                         ORDER BY created DESC,rowid DESC LIMIT ? OFFSET ?""",
                         (project,actor,actor,actor,limit,max(0,int(args.get("offset",0)))))
        return {"items":[handoff_view(db,row,actor) for row in rows]}
    else:
        identity=required_text(args,"id")
        row=db.execute("SELECT * FROM handoffs WHERE id=?",(identity,)).fetchone()
        if not row:
            raise PermissionError("交接不可用")
        view=handoff_view(db,row,actor)
        if action=="handoff.status":
            return view
        if action=="handoff.cancel" and actor in (row["sender"],"owner"):
            if row["state"] in ("queued","claimed"):
                db.execute("UPDATE handoffs SET state='cancelled',claim='',finished=? WHERE id=?",(now(),identity))
        elif action=="handoff.claim" and actor==row["receiver"] and view.get("outcome")!="unavailable":
            attempt=str(args.get("idempotency_key") or "")
            if row["state"]=="queued":
                db.execute("UPDATE handoffs SET state='claimed',claim=? WHERE id=? AND state='queued'",
                           (secrets.token_urlsafe(32),identity))
                db.execute("INSERT INTO handoff_claims VALUES(?,?)",(identity,attempt))
            else:
                original=db.execute("SELECT attempt FROM handoff_claims WHERE id=?",(identity,)).fetchone()
                if row["state"]!="claimed" or not attempt or not original or original["attempt"]!=attempt:
                    raise ValueError("该任务已被领取或已结束")
            claimed=db.execute("SELECT * FROM handoffs WHERE id=?",(identity,)).fetchone()
            return dict(handoff_view(db,claimed,actor),claim_token=claimed["claim"])
        elif action=="handoff.finish" and actor==row["receiver"] and view.get("outcome")!="unavailable":
            token=required_text(args,"claim_token")
            if not secrets.compare_digest(row["claim"],token):
                raise PermissionError("领取凭据不可用")
            result=required_text(args,"result",8000)
            references=ids(args.get("refs",[]))
            status="failed" if args.get("failed") is True else "complete"
            if row["state"] in ("failed","complete"):
                if (status,result,references)!=(row["state"],row["result"],json.loads(row["result_refs"])):
                    raise ValueError("已回传不同的结果")
                return view
            if row["state"]!="claimed":
                raise ValueError("当前状态不能回传")
            if current_refs(db,row["project"],references,row["sender"],row["receiver"])!=references:
                raise ValueError("结果引用不可用")
            db.execute("UPDATE handoffs SET state=?,result=?,result_refs=?,finished=? WHERE id=?",
                       (status,result,dump(references),now(),identity))
        else:
            raise PermissionError("交接操作不可用")
    return handoff_view(db,db.execute("SELECT * FROM handoffs WHERE id=?",(identity,)).fetchone(),actor)


def tick(store,limit=32):
    # Release the writer between events. Card and cursor commit together, including after restart.
    processed=0
    with store.transaction() as db:
        expired=expire_handoffs(db)
    for _ in range(max(0,min(200,limit))):
        with store.transaction() as db:
            row=db.execute("""SELECT i.* FROM intake i WHERE i.state='queued' AND NOT EXISTS
                           (SELECT 1 FROM archived_projects p WHERE p.project=i.project)
                           ORDER BY i.seq LIMIT 1""").fetchone()
            if not row:
                break
            db.execute("SAVEPOINT consume")
            try:
                receipt=process_event(store,db,row)
                state="skipped" if receipt.get("state")=="skipped" else "processed"
                receipt={k:receipt[k] for k in ("id","state","version","status","evidence") if k in receipt}
            except (ValueError,PermissionError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
                db.execute("ROLLBACK TO consume")
                state="failed"
                receipt={"reason":str(exc)[:200]}
            db.execute("RELEASE consume")
            db.execute("UPDATE intake SET state=?,result=?,data='{}',excerpt='' WHERE seq=?",
                       (state,dump(receipt),row["seq"]))
        processed+=1
    from . import enrichment
    organized=enrichment.run_one(store)
    return {"processed":processed,"expired_handoffs":expired,"enrichment_attempts":organized}


def call(store,action,args,actor="owner"):
    with store.transaction() as db:
        if action.startswith("enrichment."):
            from . import enrichment
            return enrichment.call(db,action,args,actor)
        if action=="event.submit":
            return submit_event(db,args,actor)
        if action=="event.status":
            project=required_text(args,"project")
            authorize(db,actor,project)
            client=args.get("client",actor) if actor=="owner" else actor
            row=db.execute("SELECT * FROM intake WHERE project=? AND client=? AND event_id=?",
                           (project,client,required_text(args,"event_id"))).fetchone()
            if not row:
                raise ValueError("事件不可用")
            return event_status(row)
        if action=="habit.observe":
            return observe(store,db,args,actor)
        if action=="habit.review":
            return review_habit(store,db,args,actor)
        if action=="habit.forget":
            return forget_habit(store,db,args,actor)
        if action=="problem.capture":
            return capture_problem(store,db,args,actor)
        if action=="problem.verify":
            return verify_problem(store,db,args,actor)
        if action=="problem.matches":
            require_owner(actor)
            return {"items":similar_problems(db,required_text(args,"id"))}
        if action=="problem.merge":
            return merge_problem(store,db,args,actor)
        if action=="checkpoint.save":
            return save_checkpoint(store,db,args,actor)
        if action=="checkpoint.get":
            return get_checkpoint(db,args,actor)
        if action.startswith("handoff."):
            return handoff(store,db,action,args,actor)
        raise ValueError("不支持的工作流操作")
