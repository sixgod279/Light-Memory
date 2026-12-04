import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import webbrowser
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import workflows
from .api import dispatch
from .atlas import atlas_html, import_snapshot, graph_page
from .paths import ROOT, write_private
from .store import Store, now


class Service(ThreadingHTTPServer):
    daemon_threads=True

    def __init__(self,directory,port):
        super().__init__(("127.0.0.1",port),Handler)
        self.url="http://127.0.0.1:"+str(self.server_port)
        self.directory=directory
        self.store=Store(directory/"memory.sqlite3")
        self.store.initialize()
        self.lock=threading.RLock()
        self.owner=secrets.token_urlsafe(40)
        self.tickets={}
        self.sessions={}
        self.stop_tick=threading.Event()

    def ticket(self):
        with self.lock:
            now=time.monotonic()
            self.tickets={k:v for k,v in self.tickets.items() if v>now}
            token=secrets.token_urlsafe(32)
            self.tickets[token]=now+300
            return self.url+"/open/"+token

    def operate(self,action,args,actor):
        with self.lock:
            if action=="browser.open" and actor=="owner":
                return {"url":self.ticket()}
            if action=="export.save" and actor=="owner":
                body=self.store.call("export.markdown",args,actor)["markdown"]
                label=re.sub(r"[^\w-]","_",args["project"])[:50] or "project"
                folder=self.directory/"exports"
                folder.mkdir(exist_ok=True)
                path=folder/(label+"-"+datetime.now().strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(3)+".md")
                with path.open("x",encoding="utf-8") as file:
                    file.write(body)
                return {"path":str(path.relative_to(ROOT))}
            if action=="snapshot.import" and actor=="owner":
                return import_snapshot(self.store,args["project"])
            if action=="obsidian.sync" and actor=="owner":
                from .obsidian import sync_vault
                return sync_vault(self.store,args["project"])
            if action in ("atlas.active","atlas.forgotten"):
                if actor!="owner": raise PermissionError("仅限本机管理")
                return graph_page(self.store,args,archive=action=="atlas.forgotten")
            return dispatch(self.store,action,args,actor)

    def maintain(self):
        last_week=None
        next_purge=0
        while not self.stop_tick.is_set():
            try:
                workflows.tick(self.store)
                with self.lock:
                    # A local Sunday at 03:00 opens the next weekly maintenance batch.
                    from datetime import timedelta
                    local=datetime.now()
                    sunday=(local-timedelta(days=(local.weekday()+1)%7)).replace(hour=3,minute=0,second=0,microsecond=0)
                    if sunday>local: sunday-=timedelta(days=7)
                    week=sunday.date().isoformat()
                    if week!=last_week:
                        self.store.call("maintenance.run",{"week":week},"owner")
                        last_week=week
                    if time.monotonic()>=next_purge:
                        with self.store.transaction() as db:
                            self.store.purge_moods(db,now())
                        next_purge=time.monotonic()+60
            except Exception as exc:
                logging.warning("维护将重试 (%s)",type(exc).__name__)
            self.stop_tick.wait(2)

    def run(self,open_browser):
        write_private(self.directory/"service.json",{"url":self.url,"token":self.owner})
        url=self.ticket()
        print("本地管理入口（五分钟内有效） "+url,flush=True)
        worker=threading.Thread(target=self.maintain,daemon=True)
        worker.start()
        if open_browser: webbrowser.open(url)
        try: self.serve_forever()
        finally:
            self.stop_tick.set()
            worker.join(timeout=5)
            self.server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass  # Tickets, memory titles and request bodies are never access-log fields.

    def reply(self,status,content,mime="application/json; charset=utf-8",headers=None):
        if isinstance(content,dict): content=json.dumps(content,ensure_ascii=False,separators=(",",":"))
        if isinstance(content,str): content=content.encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(content)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'")
        for key,value in (headers or {}).items(): self.send_header(key,value)
        self.end_headers()
        self.wfile.write(content)

    def actor(self):
        if self.headers.get("Host")!=self.server.url.split("//")[1]: raise PermissionError("本地地址不匹配")
        origin=self.headers.get("Origin")
        if origin is not None and origin!=self.server.url: raise PermissionError("来源不匹配")
        auth=self.headers.get("Authorization","")
        if auth.startswith("Bearer "):
            token=auth[7:]
            if hmac.compare_digest(token,self.server.owner): return "owner"
            return self.server.store.authenticate(token)
        cookies=SimpleCookie()
        cookies.load(self.headers.get("Cookie",""))
        cookie=cookies.get("lm_session")
        if self.command=="POST" and origin!=self.server.url: raise PermissionError("需要同源浏览器会话")
        if cookie and self.server.sessions.get(cookie.value,0)>time.monotonic(): return "owner"
        raise PermissionError("请使用 python memory.py open 打开本机管理页")

    def do_GET(self):
        url=urlsplit(self.path)
        try:
            if url.path.startswith("/open/"):
                if self.headers.get("Host")!=self.server.url.split("//")[1]: raise PermissionError("主机不匹配")
                with self.server.lock:
                    if self.server.tickets.pop(url.path[6:],0)<=time.monotonic(): raise PermissionError("入口已过期")
                    token=secrets.token_urlsafe(40)
                    self.server.sessions={k:v for k,v in self.server.sessions.items() if v>time.monotonic()}
                    self.server.sessions[token]=time.monotonic()+86400
                destination="/atlas?project=default" if parse_qs(url.query).get("view")==["atlas"] else "/"
                self.reply(303,b"",headers={"Location":destination,"Set-Cookie":"lm_session="+token+"; Path=/; HttpOnly; SameSite=Strict"})
                return
            if self.actor()!="owner": raise PermissionError("仅限本机管理")
            if url.path=="/":
                self.reply(200,(ROOT/"web"/"manage.html").read_bytes(),"text/html; charset=utf-8")
            elif url.path=="/atlas":
                project=parse_qs(url.query).get("project",["default"])[0]
                with self.server.lock:
                    page=atlas_html(self.server.store,project,parse_qs(url.query))
                self.reply(200,page,"text/html; charset=utf-8")
            elif url.path=="/manage.js":
                self.reply(200,(ROOT/"web"/"manage.js").read_bytes(),"text/javascript; charset=utf-8")
            elif url.path=="/web/appearance.js":
                self.reply(200,(ROOT/"web"/"appearance.js").read_bytes(),"text/javascript; charset=utf-8")
            elif url.path=="/favicon.ico":
                self.reply(204,b"")
            else: self.reply(404,{"error":"未知页面"})
        except (ValueError,PermissionError,KeyError) as exc:
            self.reply(403,{"error":str(exc)})

    def do_POST(self):
        try:
            actor=self.actor()
            if self.path!="/api": self.reply(404,{"error":"未知接口"});return
            length=int(self.headers.get("Content-Length","0"))
            if not 0<length<=256*1024: raise ValueError("请求长度无效")
            if self.headers.get_content_type()!="application/json": raise ValueError("需要 JSON 请求")
            body=json.loads(self.rfile.read(length))
            if not isinstance(body,dict): raise ValueError("需要 JSON 对象")
            result=self.server.operate(body["action"],body.get("args",{}),actor)
            self.reply(200,{"result":result})
        except PermissionError as exc:
            self.reply(403,{"error":str(exc)})
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as exc:
            conflict=hasattr(exc,"current_version")
            self.reply(409 if conflict else 400,{"error":str(exc),**({"current_version":exc.current_version} if conflict else {})})
        except Exception as exc:
            logging.exception("本地操作失败 (%s)", type(exc).__name__)
            self.reply(500,{"error":"本地服务处理失败"})
