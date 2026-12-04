"""Newline-delimited MCP stdio adapter. No credentials are accepted from tool arguments."""
import json
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from .toolspec import TOOLS


class ServiceError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ServiceError("本地服务地址发生重定向")


def remote(profile, action, args):
    url=urllib.parse.urlsplit(profile["url"])
    if url.scheme!="http" or url.hostname!="127.0.0.1" or url.username or url.password or url.path not in ("","/"):
        raise ValueError("客户端配置需要本地回环地址")
    request=urllib.request.Request(profile["url"].rstrip("/")+"/api",method="POST",
        headers={"Authorization":"Bearer "+profile["token"],"Content-Type":"application/json"},
        data=json.dumps({"action":action,"args":args},ensure_ascii=False).encode())
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
        with opener.open(request,timeout=15) as response:
            return json.load(response)["result"]
    except urllib.error.HTTPError as exc:
        if exc.code in (408,425,429) or 500<=exc.code<600:
            raise ConnectionError("本地服务暂不可用 (HTTP "+str(exc.code)+")") from exc
        try:
            message=json.load(exc)["error"]
        except (ValueError, KeyError):
            message="本地服务返回 HTTP " + str(exc.code)
        raise ServiceError(message) from None


def pending_db(directory):
    db=sqlite3.connect(directory/"outbox.sqlite3",timeout=10)
    db.execute("CREATE TABLE IF NOT EXISTS pending(client TEXT,project TEXT,id TEXT,args TEXT,PRIMARY KEY(client,project,id))")
    return db


def send(directory, client, profile, action, args):
    if profile.get("id")!=client:
        raise ValueError("待同步队列与客户端身份不匹配")
    if action!="event.submit":
        return remote(profile,action,args)
    if args.get("consent") is not True or not args.get("event_id") or not args.get("project"):
        raise ValueError("事件需要授权、项目和稳定的 event_id")
    batch=json.dumps(args,ensure_ascii=False,sort_keys=True)
    key=(client,args["project"],args["event_id"])
    db=pending_db(directory)
    try:
        with db:
            db.execute("INSERT OR IGNORE INTO pending VALUES(?,?,?,?)",(*key,batch))
            if db.execute("SELECT args FROM pending WHERE client=? AND project=? AND id=?",key).fetchone()[0]!=batch:
                raise ValueError("同一事件 ID 的内容不一致")
        try:
            result=remote(profile,action,args)
        except (urllib.error.URLError,TimeoutError,OSError):
            return {"status":"pending_sync","event_id":args["event_id"]}
        except ServiceError:
            with db:
                db.execute("DELETE FROM pending WHERE client=? AND project=? AND id=?",key)
            raise
        with db:
            db.execute("DELETE FROM pending WHERE client=? AND project=? AND id=?",key)
        return result
    finally:
        db.close()


def replay(directory,client,profile):
    if profile.get("id")!=client:
        raise ValueError("待同步队列与客户端身份不匹配")
    if not (directory/"outbox.sqlite3").exists(): return []
    db=pending_db(directory)
    try:
        rows=db.execute("SELECT args FROM pending WHERE client=? ORDER BY rowid LIMIT 128",(client,)).fetchall()
    finally:
        db.close()
    result=[]
    for (payload,) in rows:
        result.append(send(directory,client,profile,"event.submit",json.loads(payload)))
        if result[-1].get("status")=="pending_sync": break
    return result


def stdio(directory,client,profile):
    supported=("2025-11-25","2025-06-18","2025-03-26","2024-11-05")
    for raw in sys.stdin.buffer:
        request_id=None
        message=None
        try:
            message=json.loads(raw)
            if not isinstance(message,dict): raise ValueError("Invalid request")
            method=message["method"]
            if "id" not in message: continue
            request_id=message["id"]
            params=message.get("params",{})
            if method=="initialize":
                version=params.get("protocolVersion")
                result={"protocolVersion":version if version in supported else "2025-06-18",
                        "capabilities":{"tools":{}},"serverInfo":{"name":"light-memory","version":"0.2.0"}}
            elif method=="ping":
                result={}
            elif method=="tools/list":
                result={"tools":[{"name":name,"description":spec[1],"inputSchema":spec[2]} for name,spec in TOOLS.items()]}
            elif method=="tools/call":
                name=params["name"]
                if name not in TOOLS: raise ValueError("Unknown tool")
                try:
                    output=send(directory,client,profile,TOOLS[name][0],params.get("arguments",{}))
                    result={"content":[{"type":"text","text":json.dumps(output,ensure_ascii=False,separators=(",",":"))}]}
                except (ValueError,KeyError,OSError,TypeError) as exc:
                    result={"isError":True,"content":[{"type":"text","text":str(exc)}]}
            else:
                raise LookupError("Method not found")
            reply={"result":result}
        except (KeyError,ValueError,TypeError,LookupError) as exc:
            reply={"error":{"code":-32601 if type(exc) is LookupError else -32602,"message":str(exc)}}
        wire=(json.dumps({"jsonrpc":"2.0","id":request_id,**reply},ensure_ascii=False,separators=(",",":"))+"\n").encode()
        sys.stdout.buffer.write(wire)
        sys.stdout.buffer.flush()
        if isinstance(message,dict) and message.get("method")=="tools/call":
            # Count actual transport bytes outside the logical recall budget. Never log arguments.
            try:
                meter=sqlite3.connect(directory/"transport.sqlite3")
                try:
                    with meter:
                        meter.execute("CREATE TABLE IF NOT EXISTS usage(day TEXT,client TEXT,tool TEXT,calls INTEGER,rx INTEGER,tx INTEGER,PRIMARY KEY(day,client,tool))")
                        name=message.get("params",{}).get("name","")
                        meter.execute("INSERT INTO usage VALUES(date('now'),?,?,1,?,?) ON CONFLICT(day,client,tool) DO UPDATE SET calls=calls+1,rx=rx+excluded.rx,tx=tx+excluded.tx",(client,name if name in TOOLS else "unknown",len(raw),len(wire)))
                finally:
                    meter.close()
            except sqlite3.Error:
                pass
