"""Optional provider receipts, kept separate from locally estimated recall payloads."""
from .store import authorize, now


def record(store,args,actor):
    project=args["project"]
    provider=args.get("provider")
    request_id=args.get("request_id")
    counts=(args.get("input_tokens"),args.get("output_tokens"))
    if not all(isinstance(k,str) and 0<len(k)<=160 for k in (provider,request_id)):
        raise ValueError("需要供应商与请求 ID")
    if any(type(n) is not int or not 0<=n<2**40 for n in counts):
        raise ValueError("需要供应商回执中的输入和输出 token 数")
    with store.transaction() as db:
        authorize(db,actor,project,write=True)
        key=(actor,project,provider,request_id)
        db.execute("INSERT OR IGNORE INTO provider_usage VALUES(?,?,?,?,?,?,?)",(*key,*counts,now()))
        prior=db.execute("SELECT input_tokens,output_tokens FROM provider_usage WHERE actor=? AND project=? AND provider=? AND request_id=?",key).fetchone()
        if tuple(prior)!=counts: raise ValueError("同一供应商回执的用量不一致")
    return {"recorded":True,"request_id":request_id}


def report(store,project):
    with store.transaction() as db:
        authorize(db,"owner",project)
        rows=db.execute("SELECT provider,count(*) AS requests,sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens FROM provider_usage WHERE project=? GROUP BY provider",(project,))
        providers=[dict(r) for r in rows]
        turns=db.execute("SELECT actor,route,calls,expands,payload_bytes,spent AS estimated_tokens,transport_bytes FROM recall_turns WHERE project=? ORDER BY rowid DESC LIMIT 50",(project,))
        return {"provider_reported":providers,"recent_local_turns":[dict(r) for r in turns]}
