"""Opt-in end-to-end test through the installed Codex app-server and a real stdio child.

Run from the project root: python -B tests/codex_host_smoke.py
An ephemeral thread makes direct tool calls. No model turn is started.
"""
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]
CLI=ROOT/"memory.py"


def quit_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(6)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(6)


class Host:
    def __init__(self,binary,environment,errors):
        self.process=subprocess.Popen([binary,"app-server"],cwd=ROOT,env=environment,stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=errors,text=True,encoding="utf-8",bufsize=1)
        self.messages=queue.Queue()
        self.seq=0
        def drain():
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
            self.messages.put(None)
        self.thread=threading.Thread(target=drain,daemon=True)
        self.thread.start()

    def send(self,message):
        self.process.stdin.write(json.dumps(message,ensure_ascii=False)+"\n")
        self.process.stdin.flush()

    def request(self,method,params):
        self.seq+=1
        self.send({"id":self.seq,"method":method,"params":params})
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            try:
                message=self.messages.get(timeout=max(.01,deadline-time.monotonic()))
            except queue.Empty:
                break
            if message is None:
                raise RuntimeError("Codex app-server exited")
            if message.get("id")!=self.seq or "method" in message:
                continue
            if "error" in message:
                raise RuntimeError(method+" "+str(message["error"]))
            return message["result"]
        raise TimeoutError(method)

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(5)
        except subprocess.TimeoutExpired:
            quit_process(self.process)
        self.process.stdout.close()
        self.thread.join(timeout=5)


def exercise(directory,binary):
    data=directory/"data"
    home=directory/"codex"
    home.mkdir()
    args=[str(CLI),"--data",str(data),"mcp","--profile","codex"]
    # Confine optional host lookups to loopback too. The model is never called.
    config=("model_provider = \"fixture\"\nmodel = \"local-host-test\"\n"
            "[model_providers.fixture]\nname = \"Offline fixture\"\n"
            "base_url = \"http://127.0.0.1:9/v1\"\nwire_api = \"responses\"\n"
            "[mcp_servers.light-memory]\ncommand = "+json.dumps(sys.executable)+"\n"
            "args = "+json.dumps(args)+"\nstartup_timeout_sec = 25\n"
            "[projects."+json.dumps(str(ROOT))+"]\ntrust_level = \"trusted\"\n")
    (home/"config.toml").write_text(config,encoding="utf-8")
    environment={**os.environ,"CODEX_HOME":str(home),"TEMP":str(directory),"TMP":str(directory),
                 "PYTHONDONTWRITEBYTECODE":"1","PYTHONUTF8":"1"}
    for key in ("OPENAI_API_KEY","CODEX_API_KEY","OPENAI_BASE_URL"):
        environment.pop(key,None)
    with (directory/"service.log").open("w",encoding="utf-8") as service_log, (directory/"host.log").open("w",encoding="utf-8") as host_log:
        service=subprocess.Popen([sys.executable,str(CLI),"--data",str(data),"serve","--port","0"],
            cwd=ROOT,env=environment,stdout=service_log,stderr=service_log)
        host=None
        try:
            for _ in range(250):
                if (data/"service.json").is_file():
                    break
                if service.poll() is not None:
                    raise RuntimeError("Memory service failed to start")
                time.sleep(.12)
            credentials=json.loads((data/"service.json").read_text(encoding="utf-8"))
            subprocess.run([sys.executable,str(CLI),"--data",str(data),"connect","codex","default"],
                           cwd=ROOT,env=environment,check=True,stdout=subprocess.DEVNULL,timeout=30)
            host=Host(binary,environment,host_log)
            init=host.request("initialize",{"clientInfo":{"name":"light-memory-smoke","version":"1.0"},
                                          "capabilities":{"experimentalApi":True}})
            host.send({"method":"initialized","params":{}})
            thread=host.request("thread/start",{"cwd":str(ROOT),"ephemeral":True,"approvalPolicy":"never",
                                                "sandbox":"read-only"})["thread"]["id"]
            inventory=host.request("mcpServerStatus/list",{"threadId":thread,"serverName":"light-memory"})
            if "memory_query" not in json.dumps(inventory):
                raise AssertionError("Host did not discover memory_query: "+str(inventory))
            def tool(name,**args):
                result=host.request("mcpServer/tool/call",{"threadId":thread,"server":"light-memory",
                                    "tool":name,"arguments":dict(project="default",**args)})
                if result.get("isError"):
                    raise RuntimeError(name+" "+str(result["content"]))
                return json.loads(result["content"][0]["text"])
            marker="赤陶回执样例"
            assert tool("memory_query",query=marker)["outcome"]=="miss"
            draft=tool("memory_propose",kind="decision",title=marker,summary="编号录入后保留原始大小写。",
                       source={"turn":"host-1","speaker":"user","excerpt":"请保留大小写。"},idempotency_key="host-one")
            assert draft["status"]=="inbox"
            assert tool("memory_query",query=marker)["outcome"]=="miss"
            body={"action":"memory.review","args":{"id":draft["id"],"expected_version":draft["version"]}}
            req=Request(credentials["url"]+"/api",data=json.dumps(body).encode(),
                        headers={"Content-Type":"application/json","Authorization":"Bearer "+credentials["token"]})
            with urlopen(req,timeout=10) as response:
                response.read()
            reread=tool("memory_query",query=marker,generation="after-review")
            assert reread["outcome"]=="hit" and reread["items"][0]["id"]==draft["id"]
            detail=tool("memory_get",id=draft["id"],turn_id=reread["turn_id"],fields=["evidence"])
            assert detail["items"][0]["evidence"][0]["excerpt"]=="请保留大小写。"
            version=subprocess.run([binary,"--version"],env=environment,capture_output=True,text=True,check=True).stdout.strip()
            print(json.dumps({"host":version,"stdio_server":"light-memory","host_identity":init.get("userAgent"),
                  "workflow":["miss","propose/inbox","miss","owner/confirm","hit","get/evidence"],
                  "model_turns":0},ensure_ascii=True))
        except BaseException:
            host_log.flush()
            # The service log may contain a short-lived owner URL; do not print it.
            warnings=(directory/"host.log").read_text(encoding="utf-8",errors="replace")
            print(warnings[-1800:],file=sys.stderr)
            raise
        finally:
            if host:
                host.close()
            quit_process(service)


if __name__=="__main__":
    binary=shutil.which("codex")
    if not binary:
        raise SystemExit("Install Codex CLI to run this optional host test.")
    scratch=ROOT/".local"
    scratch.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="codex-host-",dir=scratch) as run:
        exercise(Path(run),binary)
