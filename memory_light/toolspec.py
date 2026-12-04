"""Transport-neutral tool definitions. The service still validates every argument."""
def field(kind, **extra):
    return {"type":kind, **extra}

S, I, B, O, A = field("string"), field("integer"), field("boolean"), field("object"), field("array", items={})
PROJECT = {"project": S}
SOURCE = field("object", properties={k:S for k in ("session","turn","speaker","at","excerpt")})
TOOLS = {}


def tool(name, description, required, **fields):
    schema = {"type":"object", "properties":fields, "required":required.split() if required else [],
              "additionalProperties":False}
    TOOLS[name.replace(".", "_")] = (name, description, schema)


tool("memory.query", "Recall a budgeted packet for one project and logical turn.", "project", **PROJECT,
     session=S, task=S, task_type=S, query=S, goal=S, audience=S, environment=O,
     known=O, generation=S, overrides=O, budget=I, packet_budget=I, component=S, turn_id=S)
tool("memory.get", "Expand an authorized card from this turn, within its remaining budget.", "project turn_id id",
     **PROJECT, turn_id=S,id=S,fields=field("array",items=S),max_chars=I)
tool("memory.propose", "Submit a sourced draft for owner review. Reuse the idempotency key on retry.", "project kind title summary source idempotency_key",
     **PROJECT,kind=S,title=S,summary=S,idempotency_key=S,content=S,source=SOURCE,scope=S,
     session=S,task=S,region=S,payload=O,privacy=S)
tool("memory.used", "Report the IDs and versions actually used in a task.", "project task ids", **PROJECT,task=S,ids=A,turn_id=S)
tool("project.capture_settings", "Read the current project's automatic capture preferences before submitting work events.",
     "project", **PROJECT)
tool("event.submit", "Queue a consented, minimal conversation event. Preserve its original event ID on retry.",
     "project event_id session turn speaker excerpt consent", **PROJECT,event_id=S,session=S,turn=S,
     speaker=S,excerpt=S,consent=B,event_type=S,data=O,at=S,retry=B)
tool("event.status", "Read the processing receipt of an event.", "project event_id", **PROJECT,event_id=S)
tool("handoff.create","Read the matching handoff already requested by the local user. A client cannot initiate a new handoff.",
     "project to summary refs deadline idempotency_key",**PROJECT,to=S,summary=S,refs=field("array",items=S),deadline=S,idempotency_key=S)
tool("handoff.claim","Claim a task addressed to this client. Reuse the claim key after a lost response.","id",id=S,idempotency_key=S)
tool("handoff.list","Find handoffs involving this client within its project.","project",**PROJECT,offset=I,limit=I)
tool("handoff.finish","Finish a claimed task with its claim token.","id claim_token result",id=S,claim_token=S,result=S,refs=field("array",items=S),failed=B)
tool("handoff.status","Read the state of a handoff involving this client.","id",id=S)
