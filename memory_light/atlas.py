"""Owner-only bridge from SQLite to the approved offline atlas."""
import html
import json
import re
import unicodedata
from datetime import datetime, timedelta
from .paths import ROOT
from .store import audit_entries, now

PAGE = ROOT/"神经图谱样例.html"
REGIONS = dict(zip(("额叶","海马","杏仁核","颞叶","枕叶","胼胝体"),
                   ("#80dce7","#ffc282","#ee8caa","#ad9af0","#85c89f","#f2d47e")))
SECTIONS = ("表述","技术点","场景","问题")
SECTION = {"scene":"场景","checkpoint":"场景","rule":"表述","habit":"表述","problem":"问题"}
SNAPSHOT = re.compile(r"^window\.wikiSnapshot = ([^\r\n]+);$",re.M)


def _fold(value):
    return unicodedata.normalize("NFKC",str(value or "")).casefold()


def _fuzzy(needle):
    words=_fold(needle).split()
    def nearby(word,text):
        positions={i for i,char in enumerate(text) if char==word[0]}
        for char in word[1:]:
            positions={i+d for i in positions for d in (1,2,3) if i+d<len(text) and text[i+d]==char}
            if not positions:return False
        return bool(positions)
    def score(title,summary,group,region,body):
        head=_fold(title)
        text=" ".join([head,_fold(summary),_fold(group),_fold(region)])
        details=_fold(body)
        total=0
        for word in words:
            if word in head: total+=10
            elif word in text: total+=5
            elif word in details: total+=3
            elif len(word)>1 and nearby(word,text): total+=1
            else: return 0
        return total
    return score


def _moods(db,project,archive):
    # Only explicit mood fields are eligible. Ordinary memories and agent tone carry no vote.
    if archive:
        query="""SELECT json_extract(f.snapshot,'$.payload'),COALESCE(json_extract(f.sources,'$[0].at'),m.created)
            FROM memories m JOIN forgotten f ON m.id=f.id"""
    else:
        query="""SELECT m.payload,COALESCE((SELECT MIN(at) FROM sources s WHERE s.memory_id=m.id),m.created)
            FROM memories m"""
    at=now()
    stamp=datetime.fromisoformat(at.replace("Z","+00:00"))
    starts=[(stamp-timedelta(hours=1)).isoformat().replace("+00:00","Z"),
            (stamp-timedelta(days=7)).isoformat().replace("+00:00","Z"),""]
    rows=[{} for _ in starts]
    stated=inferred=0
    groups={"低落":("不开心","沮丧","难过","低落"),"紧张":("焦虑","紧张","压力"),
            "愉悦":("开心","高兴","兴奋","愉悦","欣慰"),"平静":("平静","放心","放松","松了","松一"),"专注":("专注","投入")}
    for raw,when in db.execute(query+""" WHERE m.project=? AND m.status=? AND m.kind='mood'
            AND m.region='杏仁核' AND (m.expires IS NULL OR m.expires>?)""",
            (project,"forgotten" if archive else "active",at)):
        data=json.loads(raw)
        report=str(data.get("user_report") or "").strip()
        reported=report not in ("","无法判断","未知")
        label=report if reported else str(data.get("inference") or "").strip()
        if label in ("","无法判断","未知") or when>at: continue
        kind=next((k for k,labels in groups.items() if any(word in label for word in labels)),"其他")
        stated+=int(reported); inferred+=int(not reported)
        for window,row in zip(starts,rows):
            if when>=window: row[kind]=row.get(kind,0)+1
    return {"windows":rows,"stated":stated,"inferred":inferred}


def graph_page(store,args,archive=False):
    project=args["project"]
    page_size=48 if not archive else 80
    offset=max(0,int(args.get("offset",0)))
    region=str(args.get("region") or "")
    group=str(args.get("group") or "")
    section=str(args.get("section") or "")
    needle=str(args.get("query") or "").strip()[:120]
    with store.transaction() as db:
        title=db.execute("SELECT name FROM projects WHERE id=?",(project,)).fetchone()
        if not title: raise ValueError("项目不存在")
        stat={s:{"count":0,"facts":0,"pending":0} for s in ("active","forgotten")}
        for layer,count,facts,pending in db.execute("""SELECT status,COUNT(*),SUM(evidence='verified'),SUM(evidence='pending')
                FROM memories WHERE project=? AND status IN ('active','forgotten') GROUP BY status""",(project,)):
            stat[layer]={"count":count,"facts":facts,"pending":pending}
        table="memories m"
        def col(name):
            return "json_extract(f.snapshot,'$."+name+"')" if archive else "m."+name
        if archive: table+=" JOIN forgotten f ON f.id=m.id"
        payload=col("payload")
        fallback="CASE m.kind "+" ".join("WHEN '"+k+"' THEN '"+v+"'" for k,v in SECTION.items())+" ELSE '技术点' END"
        sec_expr=f"json_extract({payload},'$.section')"
        sec=f"CASE WHEN {sec_expr} IN ('表述','技术点','场景','问题') THEN {sec_expr} ELSE {fallback} END"
        # Imported notes use group. Native problem cards and rules normally carry a
        # component, a tag or a task attribute instead; all are stable across pages.
        topic_fields=("group","topic","component","tags[0]","attribute","task_type")
        topics=[f"CASE WHEN json_type({payload},'$.{field}')='text' THEN NULLIF(TRIM(json_extract({payload},'$.{field}')),'') END"
                for field in topic_fields]
        bucket="COALESCE("+",".join(topics)+",'未归类')"
        search_text="''"
        if needle:
            fields=[col("content")]+[f"json_extract({payload},'$.{key}')" for key in ("aliases","tags","short_answer","steps")]
            snippets=("(SELECT group_concat(json_extract(value,'$.excerpt'),' ') FROM json_each(f.sources))"
                      if archive else "(SELECT group_concat(excerpt,' ') FROM sources s WHERE s.memory_id=m.id)")
            search_text=" || ' ' || ".join(f"COALESCE({field},'')" for field in [*fields,snippets])
        projection=f"""SELECT m.id,m.version,m.region,m.evidence,{col('title')} AS title,
            {col('summary')} AS summary,{col('updated')} AS updated,{sec} AS section,{bucket} AS bucket,
            {search_text} AS search_text,COALESCE(CAST(json_extract({payload},'$.depth') AS REAL),0.5) AS depth
            FROM {table} WHERE m.project=? AND m.status=?"""
        params=[project,"forgotten" if archive else "active"]
        focus=args.get("focus") if not archive else None
        if focus:
            hit=db.execute(projection+" AND m.id=?",[*params,focus]).fetchone()
            if hit: region,group,section,needle=hit["region"],hit["bucket"],hit["section"],""
            else: focus=None
        clauses=[]
        for key,value in (("region",region),("bucket",group),("section",section)):
            if value: clauses.append(key+"=?"); params.append(value)
        if needle:
            db.create_function("atlas_match",5,_fuzzy(needle),deterministic=True)
        score="atlas_match(title,summary,bucket,region,search_text)" if needle else "1"
        clauses.append("score>0")
        cte=f"WITH entries AS ({projection}), hits AS (SELECT *, {score} AS score FROM entries WHERE {' AND '.join(clauses)})"
        matched=db.execute(cte+" SELECT count(*) FROM hits",params).fetchone()[0]
        grouped=not archive and stat["active"]["count"]>300 and not (needle or group)
        if grouped:
            cte+=", clusters AS (SELECT region,section,bucket,MIN(id) AS rep,COUNT(*) AS count FROM hits GROUP BY region,section,bucket)"
            units=db.execute(cte+" SELECT count(*) FROM clusters",params).fetchone()[0]
            query=""" SELECT e.*,c.count FROM clusters c JOIN entries e ON e.id=c.rep
                ORDER BY ROW_NUMBER() OVER(PARTITION BY c.region ORDER BY c.count DESC,c.section,c.bucket),c.region"""
        else:
            units=matched
            query=" SELECT *,1 AS count FROM hits ORDER BY score DESC,id"
            if focus:
                rank=db.execute(cte+" SELECT count(*) FROM hits WHERE id<?",[*params,focus]).fetchone()[0]
                offset=(rank//page_size)*page_size
        offset=min((offset//page_size)*page_size,(max(units-1,0)//page_size)*page_size)
        entries=db.execute(cte+query+" LIMIT ? OFFSET ?",[*params,page_size,offset])
        nodes=[]; collections={s:{} for s in SECTIONS}
        for r in entries:
            node={"id":r["id"],"version":r["version"],"region":r["region"],"title":r["title"],"scene":project,
                  "section":r["section"],"state":{"verified":"事实 1","pending":"待验证 1"}.get(r["evidence"],"已失效"),
                  "summary":r["summary"],"evidence":"","updated":r["updated"],"group":r["bucket"],
                  "sourcePath":None,"depth":max(0,min(1,r["depth"])),"count":r["count"]}
            nodes.append(node)
            key=(node["region"],node["group"])
            item=collections[node["section"]].setdefault(key,{"title":key[1],"region":key[0],"ids":[],"count":0})
            item["ids"].append(node["id"]);item["count"]+=node["count"]
        groups=[{"title":s,"items":list(collections[s].values())} for s in SECTIONS]
        ids=[n["id"] for n in nodes]; edges=[]
        if ids and not archive:
            slots=",".join("?" for _ in ids)
            edges=[{"from":r[0],"to":r[1],"type":r[2]} for r in db.execute(
                f"SELECT src,dst,type FROM relations WHERE src IN ({slots}) AND dst IN ({slots})",ids+ids)]
        page={"offset":offset,"limit":page_size,"units":units,"matched":matched,"grouped":grouped,
              "region":region,"group":group,"section":section,"query":needle,"moods":_moods(db,project,archive)}
        return {"project_name":title[0],"nodes":nodes,"total":matched,"groups":groups,"edges":edges,"page":page,"stats":stat}


def archive_page(store,args):
    return graph_page(store,args,archive=True)


def atlas_html(store,project,query):
    src=PAGE.read_text(encoding="utf-8")
    page=graph_page(store,{"project":project,"offset":max(0,int(query.get("page",["0"])[0]))*48})
    with store.transaction() as db:
        logs=[{"at":r["at"],"text":r["description"]} for r in audit_entries(db,3,project)]
    snapshot={"nodes":page["nodes"],"edges":page["edges"],"groups":page["groups"],"regions":[{"name":k,"color":v} for k,v in REGIONS.items()],
              "logs":logs,"moods":[],"asOf":now(),"depthAssessment":{"method":"创建记录时保存的深度，未指定时显示在中间位置。"},
              "live":{"project":project,"page":page["page"],"stats":page["stats"]}}
    js=json.dumps(snapshot,ensure_ascii=False,separators=(",",":")).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    src=SNAPSHOT.sub(lambda _: "window.wikiSnapshot = "+js+";",src,count=1)
    from urllib.parse import quote
    return src.replace('class="library-name">llm-wiki-lab-main','class="library-name">'+html.escape(page["project_name"])+
                       ' <a href="/?project='+quote(project,safe="")+'">管理</a>')


def import_snapshot(store,project):
    raw=SNAPSHOT.search(PAGE.read_text(encoding="utf-8"))
    data=json.loads(raw.group(1))
    mapping={}
    with store.transaction() as db:
        for node in data["nodes"]:
            out=store.propose(db,{"project":project,"kind":"experience","title":node["title"],"summary":node["summary"] or node["title"],
                "region":node["region"],"idempotency_key":"wiki:"+project+":"+node["id"],
                "payload":{"group":node["group"],"section":node["section"],"depth":node["depth"],"import_path":node["sourcePath"]},
                "source":{"client":"wiki-import","speaker":"document","turn":node["id"],"excerpt":node["evidence"] or node["title"]}},"owner")
            mapping[node["id"]]=out["id"]
        for edge in data["edges"]:
            if edge["from"] in mapping and edge["to"] in mapping:
                # A repeated import must never reconnect a forgotten or deleted source.
                db.execute("INSERT OR IGNORE INTO relations SELECT a.id,b.id,'依据' FROM memories a,memories b WHERE a.id=? AND b.id=? AND a.status!='forgotten' AND b.status!='forgotten'",(mapping[edge["from"]],mapping[edge["to"]]))
    return {"records":len(mapping),"status":"inbox"}
