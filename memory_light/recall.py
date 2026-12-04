"""Budgeted, local-only recall over the active index. No model or network dependencies."""
import hashlib
import json
import secrets
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .store import authorize, now, tokenize


POLICY = json.loads(Path(__file__).with_name("policy.json").read_text(encoding="utf-8"))
DEFAULT_BUDGET = POLICY["turn_budget"]
SUMMARY_BUDGET = POLICY["short_packet_budget"]
MAX_BUDGET = POLICY["maximum_budget"]
RULES = ("rule", "habit", "preference", "ui_rule")
SCENES = ("scene", "goal", "context", "checkpoint")
DETAIL_FIELDS = frozenset(POLICY["detail_fields"])
SKIP_TYPES, RESUME_TYPES, WRITING_TYPES, DESIGN_TYPES = (
    frozenset(POLICY["routes"][name]) for name in ("skip","resume","writing","design"))


def init_schema(db):
    # Execute individually to preserve the caller's open transaction.
    statements = (
        """CREATE TABLE IF NOT EXISTS recall_turns(
            id TEXT PRIMARY KEY, actor TEXT NOT NULL, project TEXT NOT NULL, context TEXT NOT NULL,
            budget INTEGER NOT NULL, spent INTEGER NOT NULL DEFAULT 0, expanded TEXT, expires TEXT NOT NULL,
            calls INTEGER NOT NULL DEFAULT 0, payload_bytes INTEGER NOT NULL DEFAULT 0,
            transport_bytes INTEGER NOT NULL DEFAULT 0, route TEXT NOT NULL DEFAULT '',
            expands INTEGER NOT NULL DEFAULT 0, evidence_count INTEGER NOT NULL DEFAULT 0)""",
        "CREATE INDEX IF NOT EXISTS recall_turn_expiry ON recall_turns(expires)",
        """CREATE TABLE IF NOT EXISTS recall_uses(actor TEXT,project TEXT,task TEXT,memory_id TEXT
            REFERENCES memories(id) ON DELETE CASCADE,version INTEGER,
            PRIMARY KEY(actor,project,task,memory_id,version))""",
        """CREATE TABLE IF NOT EXISTS recall_cache(cache_key TEXT PRIMARY KEY,revision TEXT NOT NULL,
            ids TEXT NOT NULL,valid_until TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS recall_live_kinds ON memories(project,status,evidence,kind,scope)",
    )
    for statement in statements:
        db.execute(statement)


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def estimate(value):
    """UTF-8 bytes divided by three, rounded up. Portable estimate, not a provider bill."""
    raw = value if isinstance(value, str) else compact(value)
    return (len(raw.encode("utf-8")) + 2) // 3


def _int(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in {low}..{high}")
    return value


def _text(value):
    return unicodedata.normalize("NFKC", str(value or "")).strip().casefold()


def _context(args):
    result = {key: str(args.get(key) or "") for key in
              ("session", "task", "generation", "task_type", "audience", "component")}
    # A turn only needs to detect a change of goal. The receipt does not keep the prompt.
    goal=str(args.get("goal") or "")
    result["goal"]=hashlib.sha256(goal.encode()).hexdigest() if goal else ""
    result["environment"] = args.get("environment") or {}
    if not isinstance(result["environment"], (dict, str)):
        raise ValueError("environment must be an object or text")
    return result


def _scope(db, actor, project, context):
    # The owner also uses this shareable view to compose copy/paste packs.
    allowed = [project]
    if project != "*":
        try:
            authorize(db, actor, "*")
            allowed.append("*")
        except (PermissionError, ValueError):
            pass
    slots = ",".join("?" for _ in allowed)
    conditions = f"""m.project IN ({slots}) AND m.status='active' AND m.evidence='verified'
        AND m.privacy='shared' AND m.region NOT IN ('杏仁核','amygdala')
        AND m.kind NOT IN ('mood','emotion','observation')
        AND (m.expires IS NULL OR m.expires='' OR m.expires>?)
        AND (m.scope!='global' OR m.project='*')
        AND (m.scope NOT IN ('session','task') OR (m.session<>'' AND m.session=?
            AND NOT EXISTS (SELECT 1 FROM ended_sessions es WHERE es.project=m.project AND es.session=m.session)))
        AND (COALESCE(m.task,'')='' OR m.task=?)
        AND ((m.scope!='task' AND m.kind!='checkpoint') OR NOT EXISTS (SELECT 1 FROM ended_tasks et
          WHERE et.project=m.project AND et.session=m.session AND et.task=m.task))"""
    return conditions, [*allowed, now(), context["session"], context["task"]]


def _summary_projection():
    # Exclude long-form content and verification bodies at L0/L1. Only examine
    # structured fields needed for applicability, ranking and short answers.
    return """m.id,m.kind,m.title,m.summary,m.scope,m.version,m.last_used,m.expires,
        json_extract(m.payload,'$.attribute') AS attribute,
        json_extract(m.payload,'$.expression_target') AS expression_target,
        json_extract(m.payload,'$.behavior') AS behavior,
        json_extract(m.payload,'$.task_type') AS task_type,
        json_extract(m.payload,'$.audience') AS audience,
        json_extract(m.payload,'$.component') AS component,
        json_extract(m.payload,'$.environment') AS environment,
        json_extract(m.payload,'$.aliases') AS aliases,
        json_extract(m.payload,'$.short_answer') AS short_answer,
        json_extract(m.payload,'$.applicable_when') AS applicable_when,
        json_extract(m.payload,'$.invalid_when') AS invalid_when,
        json_extract(m.payload,'$.refs') AS refs,
        json_extract(m.payload,'$.exceptions') AS exceptions,
        CASE WHEN m.kind='checkpoint' THEN m.payload END AS checkpoint"""


def _unpack(value):
    if isinstance(value, str) and value[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def _matches(row, context):
    for key in ("task_type", "audience"):
        expected = _unpack(row[key])
        if isinstance(expected, str):
            expected = [expected] if expected else []
        if expected and _text(context[key]) not in {_text(x) for x in expected}:
            return False
    exceptions=_unpack(row["exceptions"])
    if isinstance(exceptions,dict):
        exceptions=[exceptions]
    if isinstance(exceptions,list):
        for clause in exceptions:
            if isinstance(clause,dict) and clause and all(
                    key in ("task_type","audience","component","session","task") and
                    _text(context[key])==_text(value) for key,value in clause.items()):
                return False
    if context["component"] and row["component"] and _text(context["component"]) != _text(row["component"]):
        return False
    known = context["environment"]
    expected = _unpack(row["environment"])
    if isinstance(expected, dict) and isinstance(known, dict):
        return not any(key in known and _text(known[key]) != _text(value)
                       for key, value in expected.items() if value)
    return not (isinstance(known,str) and isinstance(expected,str) and known and expected
                and _text(expected) != _text(known))


def _references_live(db, row, expression, bound):
    if row["kind"] != "checkpoint":
        return True
    pending=[row]
    seen={row["id"]}
    while pending:
        refs=_unpack(pending.pop()["refs"]) or []
        if not isinstance(refs,list):
            return False
        for ref in refs:
            identity=ref.get("id") if isinstance(ref,dict) else ref
            if not isinstance(identity,str) or not identity:
                return False
            if identity in seen:
                continue
            seen.add(identity)
            child=db.execute(f"""SELECT m.id,m.kind,json_extract(m.payload,'$.refs') AS refs
                FROM memories m WHERE m.id=? AND {expression}""",[identity,*bound]).fetchone()
            if not child:
                return False
            if child["kind"]=="checkpoint":
                pending.append(child)
    return True


def _reference(row):
    return {"id":row["id"], "version":row["version"]}


def _brief(row, why):
    answer = row["behavior"] if row["kind"] in RULES else row["short_answer"]
    result = {**_reference(row),"kind":row["kind"],"title":row["title"],
              "summary":answer or row["summary"],"reason":why}
    if row["kind"] in RULES and row["exceptions"]:
        result["exceptions"] = _unpack(row["exceptions"])
    if row["kind"] == "checkpoint" and row["checkpoint"]:
        checkpoint = json.loads(row["checkpoint"])
        result["checkpoint"] = {k:checkpoint[k] for k in ("goal","tried","result","todo","refs") if checkpoint.get(k)}
    if row["kind"] == "problem":
        if row["environment"]:
            result["environment"] = _unpack(row["environment"])
        if row["applicable_when"]:
            result["applies"] = row["applicable_when"]
        if row["invalid_when"]:
            result["except"] = row["invalid_when"]
        if not row["environment"]:
            result["applicability"] = "环境待核对"
    return result


def _fixed(db, context, expression, bound, overrides):
    kinds = RULES + SCENES + (("design",) if context["task_type"] in DESIGN_TYPES else ())
    slots = ",".join("?" for _ in kinds)
    rows = db.execute(f"""SELECT {_summary_projection()} FROM memories m WHERE {expression}
        AND m.kind IN ({slots}) ORDER BY m.updated DESC,m.id""", [*bound,*kinds])
    rules = defaultdict(list)
    scenes = {}
    for row in rows:
        if not _matches(row, context):
            continue
        if row["kind"] in RULES or row["kind"]=="design":
            if row["expression_target"]=="user_voice" and context["task_type"] not in ("imitate_voice","模仿我的表达"):
                continue
            attribute = row["attribute"] or row["id"]
            if attribute not in overrides:
                rules[attribute].append(row)
        elif row["kind"] != "checkpoint" or (context["session"] and context["task_type"] in RESUME_TYPES):
            group = "checkpoint" if row["kind"]=="checkpoint" else "scene"
            if _references_live(db,row,expression,bound):
                priority = {"global":0,"project":1,"session":2,"task":3}.get(row["scope"],0)
                if group not in scenes or priority>scenes[group][0]:
                    scenes[group] = priority,row
    chosen, conflicts = [], []
    priority = {"global":0, "project":1, "session":2, "task":3}
    for attr, candidates in sorted(rules.items()):
        best = max(priority.get(r["scope"],0) for r in candidates)
        options = [r for r in candidates if priority.get(r["scope"],0)==best]
        if len({_text(r["behavior"] or r["summary"]) for r in options})>1:
            refs=[]
            for row in options:
                ref=_reference(row)
                source=db.execute("SELECT id,turn,at FROM sources WHERE memory_id=? ORDER BY at,id LIMIT 1",
                                  (row["id"],)).fetchone()
                if source:
                    ref["source"]=dict(source)
                refs.append(ref)
            conflicts.append({"attribute":attr,"options":refs})
        else:
            chosen.append(options[0])
    return chosen, [row for _,row in scenes.values()], conflicts


def _search(db, actor, project, context, needle, expression, bound):
    terms = sorted(tokenize(needle), key=lambda item:(-len(item),item))
    if len(terms)>1 and any(len(t)>1 for t in terms):
        terms = [t for t in terms if len(t)>1]
    terms = terms[:24]
    if not terms:
        return [], False
    revision = db.execute("SELECT value FROM meta WHERE key='index_version'").fetchone()[0]
    key = hashlib.sha256(compact([actor,project,context,needle]).encode()).hexdigest()
    cached = db.execute("SELECT ids FROM recall_cache WHERE cache_key=? AND revision=? AND valid_until>?",
                        (key,revision,now())).fetchone()
    if cached:
        ids = json.loads(cached[0])
        if not ids:
            return [], True
        slots = ",".join("?" for _ in ids)
        result = db.execute(f"SELECT {_summary_projection()} FROM memories m WHERE {expression} AND m.id IN ({slots})",
                            [*bound,*ids])
        by_id = {row["id"]:row for row in result}
        return [by_id[i] for i in ids if i in by_id], True
    slots = ",".join("?" for _ in terms)
    excluded = RULES + SCENES
    kind_slots = ",".join("?" for _ in excluded)
    # Drive lookup from postings; filtering is applied before LIMIT. JSON tests
    # implement the same applicability filters as the per-ID path.
    applicability = """AND (COALESCE(json_extract(m.payload,'$.component'),'')=''
        OR ?='' OR lower(json_extract(m.payload,'$.component'))=lower(?))
        AND (COALESCE(json_extract(m.payload,'$.audience'),'')='' OR EXISTS
          (SELECT 1 FROM json_each(m.payload,'$.audience') a WHERE lower(a.value)=lower(?)))
        AND (COALESCE(json_extract(m.payload,'$.task_type'),'')='' OR EXISTS
          (SELECT 1 FROM json_each(m.payload,'$.task_type') t WHERE lower(t.value)=lower(?)))"""
    args = [*terms,*bound,*excluded,context["component"],context["component"],
            context["audience"],context["task_type"]]
    for field,value in (context["environment"].items() if isinstance(context["environment"], dict) else []):
        applicability += """ AND NOT EXISTS (SELECT 1 FROM json_each(m.payload,'$.environment') e
            WHERE e.key=? AND e.value<>'' AND lower(CAST(e.value AS TEXT))<>lower(?))"""
        args.extend([str(field),str(value)])
    if context["environment"] and isinstance(context["environment"],str):
        applicability += """ AND (COALESCE(json_type(m.payload,'$.environment'),'')!='text'
             OR json_extract(m.payload,'$.environment')='' OR lower(json_extract(m.payload,'$.environment'))=lower(?))"""
        args.append(context["environment"])
    statement = f"""SELECT {_summary_projection()},count(*) AS matched
        FROM memory_terms t CROSS JOIN memories m ON m.id=t.memory_id
        WHERE t.term IN ({slots}) AND {expression} AND m.kind NOT IN ({kind_slots}) {applicability}
        GROUP BY m.id ORDER BY (lower(m.title)=lower(?)) DESC, matched DESC,
        COALESCE(m.last_used,'') DESC,m.id LIMIT 5"""
    rows = list(db.execute(statement,[*args,needle]))
    # A weak incidental overlap (e.g. one common Chinese bigram) must not
    # compete with a clearly better symptom match. Equal-ranked alternatives stay.
    if rows and rows[0]["matched"]>=3:
        rows=[row for row in rows if row["matched"]*2>=rows[0]["matched"]]
    valid_until = (datetime.now(timezone.utc)+timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    valid_until = min([valid_until]+[r["expires"] for r in rows if r["expires"]])
    db.execute("DELETE FROM recall_cache WHERE cache_key IN (SELECT cache_key FROM recall_cache ORDER BY rowid DESC LIMIT -1 OFFSET 255)")
    db.execute("INSERT OR REPLACE INTO recall_cache VALUES(?,?,?,?)",
               (key,revision,compact([r["id"] for r in rows]),valid_until))
    return rows, False


def _new_turn(db, actor, project, context, budget):
    token = secrets.token_urlsafe(18)
    expiry = (datetime.now(timezone.utc)+timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.execute("DELETE FROM recall_turns WHERE expires<=?", (now(),))
    db.execute("INSERT INTO recall_turns(id,actor,project,context,budget,expires) VALUES(?,?,?,?,?,?)",
               (token,actor,project,compact(context),budget,expiry))
    return token


def _turn(db, token, actor, project):
    return db.execute("SELECT * FROM recall_turns WHERE id=? AND actor=? AND project=? AND expires>?",
                      (token,actor,project,now())).fetchone()


def _receipt(db, turn, result, body, route, args, expanded=False, evidence_count=0):
    # Charge compact serialized memory values (IDs, source labels, titles and
    # content). Counters/JSON envelopes are separately metered as tool transport.
    raw = compact(body).encode() if body else b""
    charge = (len(raw)+2)//3
    remaining = turn["budget"]-turn["spent"]-charge
    if remaining < 0:
        raise RuntimeError("response exceeds turn budget")
    result.update(turn_id=turn["id"], remaining_budget=remaining)
    metrics = {"route":route,"model_calls":0,"tool_calls":turn["calls"]+1,
               "payload_bytes":len(raw),"estimated_tokens":charge,
               "turn_tokens":turn["spent"]+charge,"detail_calls":turn["expands"]+int(expanded),
               "estimator":"UTF-8 bytes/3, rounded up"}
    result["metrics"] = metrics
    # Include both directions and this diagnostics value's serialized digits.
    metrics["tool_bytes"] = 0
    for _ in range(3):
        metrics["tool_bytes"] = len(compact(args).encode())+len(compact(result).encode())
    db.execute("""UPDATE recall_turns SET spent=spent+?,calls=calls+1,payload_bytes=payload_bytes+?,
        transport_bytes=transport_bytes+?,route=?,expands=expands+?,evidence_count=evidence_count+? WHERE id=?""",
        (charge,len(raw),metrics["tool_bytes"],"/".join(route),int(expanded),evidence_count,turn["id"]))
    return result


def _fits(body, limit):
    return (estimate(body) if body else 0)<=limit


def _query(store, args, actor):
    context = _context(args)
    task_type = context["task_type"]
    needle = str(args.get("query") or "").strip()[:512]
    budget = _int(args.get("budget",DEFAULT_BUDGET),"budget",0,MAX_BUDGET)
    if task_type in SKIP_TYPES or not (needle or task_type in WRITING_TYPES|RESUME_TYPES
                                      or args.get("history") or context["goal"]):
        result={"outcome":"skip","items":[],"remaining_budget":None if args.get("turn_id") else budget,"metrics":{"route":[],
                "model_calls":0,"tool_calls":1,"payload_bytes":0,"estimated_tokens":0,"tool_bytes":0}}
        for _ in range(3):
            result["metrics"]["tool_bytes"]=len(compact(args).encode())+len(compact(result).encode())
        return result
    project = str(args.get("project") or "")
    cap = _int(args.get("packet_budget",SUMMARY_BUDGET),"packet_budget",0,MAX_BUDGET)
    known = args.get("known") or {}
    if isinstance(known,list):
        known = {x["id"]:x["version"] for x in known if isinstance(x,dict) and "id" in x and "version" in x}
    overrides = args.get("overrides") or {}
    if not isinstance(known,dict) or not isinstance(overrides,dict):
        raise ValueError("known and overrides must be keyed objects")
    with store.transaction() as db:
        authorize(db,actor,project)
        token = args.get("turn_id") or _new_turn(db,actor,project,context,budget)
        turn = _turn(db,token,actor,project)
        if not turn or compact(context)!=turn["context"]:
            return {"outcome":"unavailable","items":[]}
        expression,bound = _scope(db,actor,project,context)
        rules,scenes,conflicts = _fixed(db,context,expression,bound,overrides)
        limit = min(cap,turn["budget"]-turn["spent"])
        items,route,omitted = [],["L0"],{}
        cached = False
        def available(row):
            if known.get(row["id"])==row["version"]:
                omitted["already_in_context"]=omitted.get("already_in_context",0)+1
                return False
            return True
        for row in rules:
            if available(row):
                items.append(_brief(row,"confirmed_rule"))
        if conflicts:
            # Include competing version references without sending an arbitrary rule.
            if _fits(conflicts,limit):
                return _receipt(db,turn,{"outcome":"conflict","items":[],"conflicts":conflicts},
                                conflicts,route,args)
            return _receipt(db,turn,{"outcome":"budget_exceeded","items":[],
                            "required_tokens":estimate(conflicts),"conflict_count":len(conflicts)},[],route,args)
        if not _fits(items,limit):
            ids = [_reference(row) for row in rules if known.get(row["id"])!=row["version"]]
            visible_ids = []
            for ref in ids:
                if not _fits(visible_ids+[ref],limit):
                    break
                visible_ids.append(ref)
            return _receipt(db,turn,{"outcome":"budget_exceeded","items":[],"required_ids":visible_ids,
                            "required_count":len(ids),"required_tokens":estimate(items)},visible_ids,route,args)
        optional = [(r,"applicable_scene") for r in scenes]
        matches = []
        if needle:
            route.append("L1")
            matches,cached = _search(db,actor,project,context,needle,expression,bound)
            q = _text(needle)
            exact = [r for r in matches if q == _text(r["title"]) or
                     q in {_text(x) for x in (_unpack(r["aliases"]) or [])}]
            matches = exact[:1] if len(exact)==1 else matches[:3]
            optional.extend((r,"keyword") for r in matches)
        fixed_ids = {r["id"] for r in rules}
        for row,reason in optional:
            if row["id"] in fixed_ids:
                continue
            if not available(row):
                continue
            entry = _brief(row,reason)
            if _fits(items+[entry],limit):
                items.append(entry)
            else:
                omitted["budget"] = omitted.get("budget",0)+1
        outcome = "ambiguous" if len(matches)>1 else "hit" if items or omitted.get("already_in_context") else "miss"
        if not items and omitted.get("budget") and not omitted.get("already_in_context"):
            outcome = "budget_exceeded"
        return _receipt(db,turn,{"outcome":outcome,"items":items,"omitted":omitted,
                        "cache_hit":cached},items,route,args)


def _excerpt(value, size):
    """Keep structured evidence usable when a caller requests a small excerpt."""
    if isinstance(value,str):
        return value[:size], min(size,len(value)), len(value)>size
    if isinstance(value,(dict,list)):
        obj={} if isinstance(value,dict) else []
        consumed=0
        truncated=False
        fields=value.items() if isinstance(value,dict) else enumerate(value)
        for key,child in fields:
            overhead=len(str(key))+1 if isinstance(obj,dict) else 1
            if consumed+overhead>=size:
                truncated=True
                break
            part,count,cut=_excerpt(child,size-consumed-overhead)
            if isinstance(obj,dict):
                obj[key]=part
            else:
                obj.append(part)
            consumed+=count+overhead
            truncated=truncated or cut
        return obj,consumed,truncated
    text=compact(value)
    if len(text)>size:
        return text[:size],size,True
    return value,len(text),False


def _detail(store,args,actor):
    project = str(args.get("project") or "")
    with store.transaction() as db:
        try:
            authorize(db,actor,project)
        except (ValueError,PermissionError):
            return {"outcome":"unavailable","items":[]}
        turn = _turn(db,args.get("turn_id"),actor,project)
        if not turn:
            return {"outcome":"unavailable","items":[]}
        context = json.loads(turn["context"])
        expression,bound = _scope(db,actor,project,context)
        row = db.execute(f"""SELECT {_summary_projection()},m.content,m.payload FROM memories m
                            WHERE m.id=? AND {expression}""",[args.get("id"),*bound]).fetchone()
        route = ["L2"]
        if not row or not _matches(row,context) or not _references_live(db,row,expression,bound):
            return _receipt(db,turn,{"outcome":"unavailable","items":[]},[],route,args)
        if turn["expanded"] and row["id"] != turn["expanded"]:
            return _receipt(db,turn,{"outcome":"detail_limit","items":[]},[],route,args)
        fields = args.get("fields",["summary"])
        if not isinstance(fields,list) or any(f not in DETAIL_FIELDS for f in fields):
            raise ValueError("unknown detail field")
        length = _int(args.get("max_chars",600),"max_chars",1,4000)
        payload = json.loads(row["payload"])
        result = _reference(row)
        used_sources = 0
        for field in fields:
            if field=="evidence":
                count = max(0,2-turn["evidence_count"])
                sources = db.execute("""SELECT client,session,turn,speaker,at,substr(excerpt,1,?) AS excerpt
                    FROM sources WHERE memory_id=? ORDER BY at DESC,id LIMIT ?""", (length,row["id"],count))
                result[field] = [dict(s) for s in sources]
                used_sources = len(result[field])
            elif field=="conditions":
                result[field]={k:payload[k] for k in ("environment","applicable_when","invalid_when","exceptions") if payload.get(k)}
            else:
                value = row[field] if field in ("title","summary","content") else payload.get(field)
                if value is not None:
                    result[field],_,cut = _excerpt(value,length)
                    if cut:
                        result.setdefault("truncated_fields",[]).append(field)
        limit = turn["budget"]-turn["spent"]
        if not _fits([result],limit):
            return _receipt(db,turn,{"outcome":"budget_exceeded","items":[],"required_tokens":estimate([result])},[],route,args)
        db.execute("UPDATE recall_turns SET expanded=? WHERE id=?", (row["id"],turn["id"]))
        return _receipt(db,turn,{"outcome":"hit","items":[result]},[result],route,args,True,used_sources)


def _used(store,args,actor):
    project, task = args.get("project"), args.get("task")
    ids = args.get("ids")
    if not task or not isinstance(ids,list) or len(ids)>100:
        raise ValueError("task and up to 100 ID/version pairs are required")
    with store.transaction() as db:
        authorize(db,actor,project)
        context = _context(args)
        if args.get("turn_id"):
            turn = _turn(db,args["turn_id"],actor,project)
            if not turn:
                return {"outcome":"unavailable"}
            context = json.loads(turn["context"])
            if context["task"] and context["task"] != task:
                return {"outcome":"unavailable"}
        expression,bound = _scope(db,actor,project,context)
        updated=0
        for ref in ids:
            if not isinstance(ref,dict) or set(("id","version"))-ref.keys():
                raise ValueError("each reference requires id and version")
            row = db.execute(f"SELECT {_summary_projection()} FROM memories m WHERE m.id=? AND m.version=? AND {expression}",
                             [ref["id"],ref["version"],*bound]).fetchone()
            if not row or not _matches(row,context) or not _references_live(db,row,expression,bound):
                continue
            added=db.execute("INSERT OR IGNORE INTO recall_uses VALUES(?,?,?,?,?)",
                             (actor,project,task,ref["id"],ref["version"])).rowcount
            if added:
                db.execute("UPDATE memories SET last_used=? WHERE id=?", (now(),ref["id"]))
                updated+=1
        if updated:
            db.execute("UPDATE meta SET value=CAST(value AS INTEGER)+1 WHERE key='index_version'")
        return {"outcome":"ok","updated":updated}


def call(store, action, args, actor="owner"):
    handlers = {"memory.query":_query,"memory.get":_detail,"memory.used":_used}
    if action not in handlers:
        raise ValueError("unknown recall action")
    return handlers[action](store,args,actor)
