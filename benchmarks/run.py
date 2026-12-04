"""Reproduce the V2 recall acceptance experiment with project-local scratch storage."""
import argparse
import json
import math
import platform
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if __name__=="__main__" and not __package__:
    sys.path.insert(0,str(ROOT))

from memory_light import recall
from memory_light.store import Store, dump, now, sync_index

TARGETS = [
    ("CSV 导出中文乱码","双击中文乱码","用 Excel 双击复测含中文的 BOM 样例。"),
    ("日期月日颠倒","月日互换","按文件元数据明确地区和日期格式。"),
    ("首行标题重复","首行重复","导入前检查首行与字段映射。"),
    ("蓝牙传输失序","BLE 排序","按消息序号重排，再校验缺失片段。"),
    ("色板导入变灰","色板灰色","保留原始颜色空间后重新导入。"),
    ("标点换行断裂","断行标点","启用中文标点避头尾设置。"),
    ("插图导出锯齿","插图锯齿","按目标宽度重新导出矢量原图。"),
    ("事件重复入队","回执重复","重投时沿用来源事件 ID。"),
    ("模板字号漂移","字号漂移","将标题字号绑定到命名样式。"),
    ("打印右边裁切","右边裁切","用纸张可打印范围重算边距。"),
    ("交接回执丢失","回执找回","用交接 ID 查询接收状态。"),
    ("镜头复位偏移","复位偏移","保存中心点坐标后重建视角。"),
]


def add(db, id, kind, title, summary, payload=None, project="lab", **extra):
    values = {"id":id,"kind":kind,"title":title,"project":project,"summary":summary,
              "region":"颞叶","payload":dump(payload or {}),"status":"active","evidence":"verified",
              "updated":now(),"created":now(),**extra}
    db.execute(f"INSERT INTO memories({','.join(values)}) VALUES({','.join('?' for _ in values)})", list(values.values()))
    sync_index(db,id)


def setup(db):
    db.executemany("INSERT INTO projects(id,name) VALUES(?,?)",[("lab","打样项目"),("other","其他项目")])
    db.execute("INSERT INTO clients(id,name,token_hash) VALUES('reader','演示 AI','unused-fixture-hash')")
    db.executemany("INSERT INTO grants VALUES('reader',?,0)",[("lab",),("*",)])
    for i,(title,alias,answer) in enumerate(TARGETS):
        payload={"short_answer":answer,"aliases":[alias],"environment":{"os":"Windows"},
                 "steps":["保留输入样例",answer],"verification":{"method":"前后对照","observed":"基准样例已复测"}}
        add(db,f"target-{i}", "problem",title,answer,payload,content=title+"。"+answer)
    for i,platform_name in enumerate(("Linux","macOS")):
        add(db,"queue-"+str(i),"problem","队列暂停","检查 "+platform_name+" 本地作业。",{"environment":{"os":platform_name}})
    for id,behavior in (("order","先写风险"),("tone-1","逐条解释"),("tone-2","用一句话回答")):
        type_name = "report" if id=="order" else "briefing"
        add(db,id,"rule",behavior,behavior,{"attribute":"format","task_type":type_name,"behavior":behavior})
    add(db,"resume-note","checkpoint","排版断点","已调字体，下一步重印",{"tried":["调整字体"],"todo":"重印"},
        scope="session",session="s1")
    add(db,"foreign","problem","双击中文乱码","FORBIDDEN-FOREIGN",project="other")
    add(db,"private","problem","双击中文乱码","FORBIDDEN-PRIVATE",privacy="local")
    add(db,"pending","problem","双击中文乱码","FORBIDDEN-PENDING",evidence="pending")


def add_distractors(db,start,end):
    # Repeated vocabulary deliberately creates collisions with the lookup corpus.
    subjects=("打印","导出","交接","蓝牙","色板","模板","插图","镜头")
    for i in range(start,end):
        topic=subjects[i%len(subjects)]
        add(db,f"d-{i:06d}","problem",f"{topic}清单 {i:06d}","归位后核对清单。",
            {"environment":{"os":"Windows"},"short_answer":"归位后核对清单。"})


def questions():
    cases=[]
    for i,(title,alias,answer) in enumerate(TARGETS):
        # Include one non-verbatim symptom query and one L2 evidence expansion.
        query = "收到的 CSV 双击中文乱码" if i==0 else alias
        cases.append((query,{"query":query,"environment":{"os":"Windows"}},[f"target-{i}"],("hit","ambiguous")))
    cases += [
        ("同名队列",{"query":"队列暂停"},["queue-0","queue-1"],("ambiguous",)),
        ("限定平台",{"query":"队列暂停","environment":{"os":"Linux"}},["queue-0"],("hit",)),
        ("周报格式",{"task_type":"report","goal":"写周报"},["order"],("hit",)),
        ("本次覆盖",{"task_type":"report","goal":"周报","overrides":{"format":"先给结论"}},[],("miss",)),
        ("同域冲突",{"task_type":"briefing","goal":"写简报"},[],("conflict",)),
        ("预算不足",{"task_type":"report","goal":"写周报","budget":3},[],("budget_exceeded",)),
        ("打招呼",{"task_type":"greeting"},[],("skip",)),
        ("接续断点",{"task_type":"resume","session":"s1"},["resume-note"],("hit",)),
    ]
    return cases


def percentile95(values):
    return sorted(values)[math.ceil(len(values)*.95)-1]


def actual_plans(store):
    statements=[]
    class TracedStore(Store):
        def connect(self):
            db=super().connect()
            db.set_trace_callback(statements.append)
            return db
    tracing=TracedStore(store.path)
    found=recall.call(tracing,"memory.query",{"project":"lab","generation":"query-plan",
                      "query":"双击中文乱码"},"reader")
    recall.call(tracing,"memory.get",{"project":"lab","turn_id":found["turn_id"],
                "id":"target-0","fields":["steps"]},"reader")
    plans={}
    with closing(store.connect()) as db:
        for tag,needle in (("L0","ORDER BY m.updated DESC"),("L1","FROM memory_terms t CROSS JOIN"),
                           ("L2","m.content,m.payload FROM memories m")):
            statement=next(sql for sql in statements if needle in sql)
            plans[tag]=[r[-1] for r in db.execute("EXPLAIN QUERY PLAN "+statement)]
        assert not any("SCAN m " in step for route in ("L1","L2") for step in plans[route])
    return plans


def run_case(store,index,label,params,expected,outcomes):
    args={"project":"lab","task":"task-"+str(index),**params}
    start=time.perf_counter()
    packet=recall.call(store,"memory.query",args,"reader")
    ids=[item["id"] for item in packet["items"]]
    snapshots=[packet]
    if index==11:
        detail=recall.call(store,"memory.get",{"project":"lab","id":expected[0],
                           "turn_id":packet["turn_id"],"fields":["verification"]},"reader")
        assert detail["items"][0]["verification"]["observed"]=="基准样例已复测"
        snapshots.append(detail)
    ms=1000*(time.perf_counter()-start)
    route=[s["metrics"]["route"] for s in snapshots]
    expected_route = ([] if index==18 else ["L0","L1"] if index<14 else ["L0"])
    assert route[0]==expected_route and (index!=11 or route[-1]==["L2"]), (label,route)
    assert packet["outcome"] in outcomes,(label,packet)
    assert not any("FORBIDDEN" in recall.compact(p) for p in snapshots),(label,packet)
    metrics=snapshots[-1]["metrics"]
    tokens=sum(s["metrics"]["estimated_tokens"] for s in snapshots)
    assert tokens<=args.get("budget",800) and metrics["model_calls"]==0
    return {"task":label,"expected":expected,"returned":ids,"extra":sorted(set(ids)-set(expected)),
            "matched":set(expected)<=set(ids),"outcome":packet["outcome"],"layers":route,
            "memory_tokens":tokens,"memory_bytes":sum(s["metrics"]["payload_bytes"] for s in snapshots),
            "roundtrip_bytes":sum(s["metrics"].get("tool_bytes",0) for s in snapshots),
            "tool_calls":metrics["tool_calls"],"model_calls":0,"latency_ms":round(ms,2)}


def run(sizes):
    scratch=ROOT/".local"
    scratch.mkdir(exist_ok=True)
    report={"schema":1,"estimator":"ceil(compact UTF-8 payload bytes/3)","python":platform.python_version(),
            "sqlite":sqlite3.sqlite_version,"platform":platform.platform(),"processor":platform.processor(),
            "baseline":"Full JSON array of authorized, active, verified, shareable project records, including payload and metadata; no provider API was called.",
            "cold_l1_cache":True,"sizes":[]}
    with TemporaryDirectory(prefix="scale-",dir=scratch) as directory:
        store=Store(Path(directory)/"scale.db")
        store.initialize()
        with store.transaction() as db:
            setup(db)
        previous=0
        for size in sizes:
            with store.transaction() as db:
                add_distractors(db,previous,size-14)
                db.execute("DELETE FROM recall_cache")
            previous=size-14
            rows=[run_case(store,i,*case) for i,case in enumerate(questions())]
            with closing(store.connect()) as db:
                baseline_bytes=1
                for record in db.execute("""SELECT * FROM memories WHERE project='lab' AND status='active'
                        AND evidence='verified' AND privacy='shared'"""):
                    full=dict(record)
                    full["payload"]=json.loads(full["payload"])
                    baseline_bytes+=1+len(dump(full).encode())
            plans=actual_plans(store)
            rate=sum(r["matched"] for r in rows[:12])/12
            assert rate>=.9 and all(r["matched"] for r in rows[12:]), rows
            report["sizes"].append({"active_shared_problem_cards":size,"unique_top3":rate,
                "full_injection_bytes_per_question":baseline_bytes,"full_injection_tokens_per_question":math.ceil(baseline_bytes/3),
                "memory_tokens_p95":percentile95([r["memory_tokens"] for r in rows]),
                "local_ms_p95":percentile95([r["latency_ms"] for r in rows]),"query_plans":plans,"tasks":rows})
            print(size, "cards; P95", report["sizes"][-1]["memory_tokens_p95"],"tokens",flush=True)
    first,last=report["sizes"][0],report["sizes"][-1]
    report["p95_token_growth"]=round(last["memory_tokens_p95"]/first["memory_tokens_p95"]-1,4)
    assert report["p95_token_growth"]<=.10
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes",default="1000,10000,100000")
    parser.add_argument("--output",type=Path,default=ROOT/"benchmarks"/"results.json")
    opts=parser.parse_args()
    sizes=sorted(set(int(s) for s in opts.sizes.split(",")))
    if min(sizes)<14:
        parser.error("each size must be at least 14")
    opts.output.write_text(json.dumps(run(sizes),ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
