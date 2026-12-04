"""Run the local memory service, open its UI or attach an AI client."""
import argparse
import json
import sys
import threading
import webbrowser
from pathlib import Path
from memory_light import adapter
from memory_light.paths import ROOT, data_dir, profile_path, write_private, runtime_lock


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data",help="Project-local data directory (default .local/runtime)")
    commands=parser.add_subparsers(dest="command",required=True)
    start=commands.add_parser("serve",help="Start the loopback database service")
    start.add_argument("--port",type=int,default=8765)
    start.add_argument("--open",action="store_true")
    commands.add_parser("launch",help="Open the running local service or start it")
    commands.add_parser("open",help="Open a new authenticated browser session")
    attach=commands.add_parser("connect",help="Register a named client with one project")
    attach.add_argument("client");attach.add_argument("project");attach.add_argument("--read-only",action="store_true")
    attach.add_argument("--rotate",action="store_true",help="Replace this client's existing credential")
    for name in ("mcp","flush","config"):
        p=commands.add_parser(name)
        p.add_argument("--profile",required=True)
        if name=="config": p.add_argument("--format",choices=("json","codex"),default="json")
    rpc=commands.add_parser("call",help="Call an operation with UTF-8 JSON via stdin, @file or argument")
    actor=rpc.add_mutually_exclusive_group(required=True)
    actor.add_argument("--profile");actor.add_argument("--owner",action="store_true")
    rpc.add_argument("action");rpc.add_argument("args",nargs="?",default="-")
    args=parser.parse_args()
    directory=data_dir(args.data)
    if args.command=="launch" and (directory/"service.json").exists():
        try:
            url=adapter.remote(read(directory/"service.json"),"browser.open",{})["url"]
        except (OSError,ValueError):
            pass
        else:
            webbrowser.open(url);return
    if args.command in ("serve","launch"):
        from memory_light.server import Service
        with runtime_lock(directory):
            Service(directory,getattr(args,"port",8765)).run(args.command=="launch" or args.open)
        return
    service_file=directory/"service.json"
    if args.command in ("open","connect") or getattr(args,"owner",False):
        if not service_file.exists(): raise ValueError("请先运行 python memory.py serve --open")
        owner=read(service_file)
    if args.command=="open":
        webbrowser.open(adapter.remote(owner,"browser.open",{})["url"]);return
    if args.command=="connect":
        path=profile_path(directory,args.client)
        if not args.rotate and not path.exists():
            result=adapter.remote(owner,"client.create",{"id":args.client,"projects":[args.project],"can_write":not args.read_only})
        elif path.exists() and not args.rotate:
            result=read(path)
            adapter.remote(owner,"client.grant",{"client":args.client,"project":args.project,"can_write":not args.read_only})
        else:
            projects=adapter.remote(owner,"project.list",{})["items"]
            if not any(p["id"]==args.project for p in projects): raise ValueError("项目不存在")
            result=adapter.remote(owner,"client.rotate",{"id":args.client})
            write_private(path,{"id":args.client,"url":owner["url"],"token":result["token"]})
            adapter.remote(owner,"client.grant",{"client":args.client,"project":args.project,"can_write":not args.read_only})
        write_private(path,{"id":args.client,"url":owner["url"],"token":result["token"]})
        print("已保存项目内客户端配置 "+str(path));return
    if args.command=="config":
        spec={"command":sys.executable,"args":[str(ROOT/"memory.py"),"--data",str(directory),"mcp","--profile",args.profile]}
        if args.format=="codex":
            print("[mcp_servers.light-memory]")
            for key,value in spec.items(): print(key+" = "+json.dumps(value,ensure_ascii=False))
        else:
            print(json.dumps({"mcpServers":{"light-memory":spec}},ensure_ascii=False,indent=2))
        return
    profile=owner if getattr(args,"owner",False) else read(profile_path(directory,args.profile))
    if service_file.exists(): profile["url"]=read(service_file)["url"]
    if args.command=="mcp":
        closed=threading.Event()
        def retry_pending():
            while not closed.is_set():
                try:
                    adapter.replay(directory,args.profile,profile)
                except (OSError,ValueError):
                    pass
                closed.wait(10)
        threading.Thread(target=retry_pending,daemon=True).start()
        try: adapter.stdio(directory,args.profile,profile)
        finally: closed.set()
        return
    if args.command=="flush":
        output=adapter.replay(directory,args.profile,profile)
    else:
        raw=(sys.stdin.buffer.read().decode("utf-8-sig") if args.args=="-" else
             Path(args.args[1:]).read_text(encoding="utf-8-sig") if args.args.startswith("@") else args.args)
        data=json.loads(raw or "{}")
        output=(adapter.remote(profile,args.action,data) if args.owner else
                adapter.send(directory,args.profile,profile,args.action,data))
    print(json.dumps(output,ensure_ascii=False,indent=2))


if __name__=="__main__":
    try:
        main()
    except (OSError,ValueError,KeyError) as error:
        print(str(error),file=sys.stderr)
        sys.exit(1)
