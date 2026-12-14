"""Two-session collaboration. Only a human operator pairs sessions and picks a lead."""
import hashlib
import asyncio
from weakref import WeakKeyDictionary
import json
import re
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Body, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .permission_reviews import binding_for, one, transaction
from .semantic_alerts import SECRET
from .collaboration_analysis import advise, rules
from .auth import allow_message_body
from .pathutil import PathContext, canonicalize, normalize_os_family

SCHEMA = """CREATE TABLE IF NOT EXISTS collaboration (
 id TEXT PRIMARY KEY, state TEXT NOT NULL, bindings TEXT NOT NULL, keys TEXT NOT NULL
)"""
AGENTS = ("CodeArts", "DSH")

# Only count receipts attributed by operations.receipt_task. Ambiguous results stay unassigned.
SUCCESS_COUNT = """SELECT count(DISTINCT x.operation_id) AS total
    FROM operation_evidence x WHERE x.session_id=? AND x.at>=?
    AND x.segment='execution' AND x.state='success'
    AND x.task_id=?"""


class Pair(BaseModel):
    goal: str = Field(min_length=1, max_length=200)
    codearts: str
    dsh: str
    lead: bool = False
    resume: str | None = None


class Checkpoint(BaseModel):
    session_id: str
    runtime_id: str


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    call_id: str = Field(min_length=1, max_length=100)
    action: Literal["intent", "ask", "confirm", "review", "delegate", "accept", "decline",
                    "revise", "reply", "publish", "preview", "fetch", "adopt", "check", "correct", "withdraw"]
    text: str = Field(default="", max_length=8192)
    ref: str = Field(default="", max_length=100)
    title: str = Field(default="", max_length=160)
    kind: Literal["standard", "api", "text", "schema", "function"] = "text"
    stage: Literal["draft", "defined", "implemented"] = "draft"
    previous: str = Field(default="", max_length=100)
    source: str = Field(default="", max_length=300)
    inputs: list[str] = Field(default_factory=list, max_length=32)


def require(ok, code="E_COLLAB_STATE", status=409):
    if not ok:
        raise HTTPException(status, code)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def changes(old, new):
    """Compare declared interface fields. Plain text makes no compatibility claim."""
    if old == new:
        return []
    try:
        left, right = json.loads(old), json.loads(new)
    except ValueError:
        return ["内容发生变化，请对照原文"]
    if not isinstance(left, dict) or not isinstance(right, dict):
        return ["内容发生变化"]
    diff = []
    for key in ("method", "path", "required", "returns", "fields"):
        a, b = left.get(key), right.get(key)
        if a == b:
            continue
        if all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in (a, b)):
            diff.extend(f"{key} 删除 {x}" for x in sorted(set(a)-set(b)))
            diff.extend(f"{key} 新增 {x}" for x in sorted(set(b)-set(a)))
        else:
            diff.append(f"{key} 已修改")
    return diff or ["其他内容变化"]


def event(s, actor, action, text="", ref="", **extra):
    item = dict(id=str(len(s["events"]) + 1), actor=actor, action=action, text=text,
                ref=ref, at=time.time(), **extra)
    s["events"].append(item)
    return item


def propagate(s, old, new):
    """Only follow explicitly declared inputs. Preserve the historical graph."""
    affected = {old}
    for v in s["versions"].values():  # Inputs must predate the consuming revision.
        parents = affected.intersection(v.get("inputs", []))
        if parents and v["current"]:
            affected.add(v["id"])
            v["blocked_by"] = sorted(set(v.get("blocked_by", [])) | parents)
            event(s, "Hub", "changed", v["title"], v["id"], target=v["actor"])
    for use in s["uses"].values():
        if use["latest"] in affected:
            if use["latest"] == old:
                use["latest"] = new
            use["stale"] = True
            event(s, "Hub", "changed", s["versions"][old]["title"], use["latest"], target=use["actor"])


_FIELD_DECLARATION = re.compile(
    r"(?i)\b(password|token|密码|令牌)\s*:\s*(string|字符串)(?=$|[,，;；。\n])"
)


def mutate(s, actor, a):
    other = "DSH" if actor == "CodeArts" else "CodeArts"
    op = a.action
    # Only normalize literal field type declarations in prose, never arbitrary values.
    if op in ("ask", "publish", "reply") and not a.text.lstrip().startswith(("{", "[")):
        a = a.model_copy(update={"text": _FIELD_DECLARATION.sub(r"\1（类型：\2）", a.text)})
    require(not SECRET.search(" ".join([a.text, a.source, a.title])), "E_COLLAB_SENSITIVE", 422)
    require(a.text or op in ("fetch", "accept"), "E_COLLAB_TEXT", 422)
    req = s["requests"].get(a.ref)
    artifact = s["versions"].get(a.ref)
    if op == "intent":
        s["intents"][actor] = a.text
    elif op in ("ask", "confirm", "review", "delegate"):
        if op == "delegate":
            require(actor == s["lead"], "E_COLLAB_LEAD", 403)
        if a.ref:
            require(artifact and artifact["current"])
        r = event(s, actor, op, a.text, a.ref, target=other)
        s["requests"][r["id"]] = dict(**r, status="pending")
        return r
    elif op in ("accept", "decline", "revise", "reply"):
        require(req and req["target"] == actor and req["status"] == "pending")
        require((op == "reply") == (req["action"] != "delegate"))
        req["status"] = op
        if op == "accept":
            s["intents"][actor] = req["text"]
    elif op == "correct":
        require(req and req["target"] == actor and req["status"] == "delivered")
        replacement = s["versions"].get(a.previous)
        require(replacement and replacement["actor"] == actor and replacement["current"]
                and not replacement.get("blocked_by") and req["result"] != a.previous)
        old = req["result"]
        req["result"] = a.previous
        return event(s, actor, op, a.text, a.ref, old_result=old, result=a.previous, target=other)
    elif op == "withdraw":
        require(artifact and artifact["actor"] == actor and artifact["current"])
        require(not any(r.get("result") == a.ref for r in s["requests"].values())
                and not any(v["current"] and (a.ref in v.get("inputs", []) or v.get("previous") == a.ref)
                            for v in s["versions"].values())
                and not any(a.ref in (u["version"], u["latest"]) for u in s["uses"].values()),
                "E_COLLAB_IN_USE")
        artifact.update(current=False, withdrawn=True)
    elif op == "publish":
        require(a.title)
        for ref in a.inputs:
            source = s["versions"].get(ref)
            require(source and source["current"] and not source.get("blocked_by")
                    and ref != a.previous, "E_COLLAB_INPUT")
            require(source["actor"] == actor or any(
                u["actor"] == actor and u["latest"] == ref and not u["stale"]
                for u in s["uses"].values()), "E_COLLAB_ADOPTION")
        if a.kind == "standard":
            require(actor == s["lead"], "E_COLLAB_LEAD", 403)
        if a.ref:
            require(req and req["target"] == actor and req["status"] in ("pending", "accept"))
            require(req["action"] != "delegate" or req["status"] == "accept")
        prior = s["versions"].get(a.previous)
        if a.previous:
            require(prior and prior["current"] and prior["actor"] == actor
                    and prior["kind"] == a.kind and prior["title"] == a.title)
            prior["current"] = False
        else:
            require(not any(v["title"] == a.title and v["actor"] == actor
                            for v in s["versions"].values()), "E_COLLAB_VERSION")
        v = event(s, actor, op, a.text, a.ref, title=a.title, kind=a.kind, stage=a.stage,
                  source=a.source, previous=a.previous, version=prior["version"]+1 if prior else 1,
                  inputs=list(dict.fromkeys(a.inputs)), sha256=digest(a.text),
                  changes=changes(prior["text"], a.text) if prior else [])
        s["versions"][v["id"]] = dict(**v, current=True, fetched=[])
        if req:
            req.update(status="delivered", result=v["id"])
        if prior:
            propagate(s, a.previous, v["id"])
        return v
    elif op in ("fetch", "adopt", "check"):
        require(artifact and artifact["current"] and artifact["actor"] != actor)
        if op == "fetch":
            if actor not in artifact["fetched"]:
                artifact["fetched"].append(actor)
        else:
            require(actor in artifact["fetched"])
            require(not artifact.get("blocked_by"), "E_COLLAB_INPUT")
            # A review must name the exact latest version, never an older reply.
            key = json.dumps([actor, artifact["actor"], artifact["title"]])
            previous = s["uses"].get(key)
            if previous and previous["stale"]:
                require(op == "check" and previous["latest"] == a.ref)
            elif op == "check":
                require(previous and previous["latest"] == a.ref)
            s["uses"][key] = dict(actor=actor, version=a.ref, latest=a.ref, stale=False,
                                  evidence=a.text)
    return event(s, actor, op, a.text, a.ref)


def workspace_key(principal, root, client_os):
    family = normalize_os_family(client_os)
    if not principal or not root or not family:
        return None
    resource = canonicalize(root, PathContext(family))
    if resource.is_absolute and not (resource.error_code or resource.unresolved or resource.escaped):
        return principal, resource.identity
    return None


def fingerprint(row):
    require(row and row["principal"] and row["workspace_root"] and row["runtime_active"] != 0,
            "E_COLLAB_BINDING", 403)
    return [row[k] for k in ("principal", "workspace_root", "client_os", "task_id", "runtime_id", "host")]


def router(get_store, auth):
    api = APIRouter(prefix="/collaboration")
    signals = WeakKeyDictionary()

    def signal():
        event = signals.pop(get_store(), None)
        if event:
            event.set()

    @api.get("/updates")
    async def updates(x_agentguard_token: str = Header("")):
        auth(x_agentguard_token)
        event = signals.setdefault(get_store(), asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), timeout=15)
            return {"changed": True}
        except asyncio.TimeoutError:
            return {"changed": False}

    @api.get("")
    async def overview(x_agentguard_token: str = Header("")):
        auth(x_agentguard_token)
        async with transaction(get_store()) as db:
            sessions = await db.execute_fetchall("""SELECT session_id,host,conversation_title,workspace_root,bound_at,
              principal,client_os,(SELECT lower(agent) FROM events e WHERE e.session_id=b.session_id
                AND e.timestamp>=b.bound_at AND e.admitted=1 ORDER BY e.id DESC LIMIT 1) AS observed
              FROM session_bindings b WHERE principal IS NOT NULL AND workspace_root IS NOT NULL
              AND runtime_active IS NOT 0 ORDER BY bound_at DESC""")
            rooms = []
            if await one(db, "SELECT 1 FROM sqlite_master WHERE name='collaboration'"):
                for row in await db.execute_fetchall("SELECT state,bindings FROM collaboration ORDER BY rowid DESC"):
                    s = json.loads(row[0])
                    s["activity"] = {}
                    if s.get("started") and not s.get("closed"):
                        for actor, saved in zip(AGENTS, json.loads(row[1])):
                            sid = s["sessions"][actor]
                            b = await binding_for(db, sid)
                            if not b or not b["principal"] or not b["workspace_root"] or b["runtime_active"] == 0 or fingerprint(b) != saved:
                                s["rebind"] = True
                                continue
                            evidence = await one(db, SUCCESS_COUNT, (sid,s["started"],saved[3]))
                            s["activity"][actor] = evidence["total"]
                    s["issues"] = rules(s)
                    rooms.append(s)
            active = {sid for s in rooms if not s.get("closed") and not s.get("rebind")
                      for sid in s["sessions"].values()}
            groups = {}
            for r in sessions:
                if r["session_id"] in active or r["observed"] not in ("codearts","dsh"):
                    continue
                key = workspace_key(r["principal"], r["workspace_root"], r["client_os"])
                if key is None:
                    continue
                groups.setdefault(key, {}).setdefault(r["observed"], []).append(r["session_id"])
            candidates = [g for g in groups.values() if "codearts" in g and "dsh" in g]
            return dict(sessions=[{k:r[k] for k in r.keys() if k!="principal"} for r in sessions],
                        rooms=rooms, candidates=candidates)

    @api.get("/notices")
    async def notices(x_agentguard_token: str = Header("")):
        auth(x_agentguard_token)
        items = []
        async with transaction(get_store()) as db:
            if await one(db, "SELECT 1 FROM sqlite_master WHERE name='collaboration'"):
                async with db.execute("SELECT state FROM collaboration") as rows:
                    async for row in rows:
                        state = json.loads(row[0])
                        if state.get("closed"):
                            continue
                        for e in reversed(state["events"]):
                            if e["actor"] not in AGENTS or e["action"] not in (
                                "ask","delegate","review","confirm","reply","publish","correct","decline"):
                                continue
                            items.append({"room": state["id"], "event": e["id"], "actor": e["actor"],
                                          "action": e["action"], "at": e["at"]})
                            break
        return {"items": items, "now": time.time()}

    @api.post("/checkpoint")
    async def checkpoint(body: Checkpoint, x_agentguard_token: str = Header("")):
        """Only a change marker. The host must fetch content with its separate room key."""
        p = auth(x_agentguard_token, ("exec",))
        async with transaction(get_store()) as db:
            binding = fingerprint(await binding_for(db, body.session_id))
            require(binding[0] == p.subject and body.runtime_id and binding[4] == body.runtime_id,
                    "E_COLLAB_BINDING", 403)
            if await one(db, "SELECT 1 FROM sqlite_master WHERE name='collaboration'"):
                async with db.execute("SELECT state,bindings FROM collaboration ORDER BY rowid DESC") as rows:
                    async for row in rows:
                        state = json.loads(row["state"])
                        if state.get("closed") or state["sessions"]["DSH"] != body.session_id:
                            continue
                        if json.loads(row["bindings"])[1] != binding:
                            continue
                        for e in reversed(state["events"]):
                            if e["actor"] == "CodeArts" and e["action"] not in ("intent", "fetch"):
                                return {"marker": digest(state["id"] + ":" + e["id"])}
            return {"marker": None}

    @api.post("")
    async def pair(body: Pair, x_agentguard_token: str = Header("")):
        auth(x_agentguard_token)
        require(body.codearts != body.dsh and body.goal.strip() and not SECRET.search(body.goal))
        async with transaction(get_store(), write=True) as db:
            ids = dict(zip(AGENTS, [body.codearts, body.dsh]))
            bindings = [fingerprint(await binding_for(db, sid)) for sid in ids.values()]
            keys = [workspace_key(*binding[:3]) for binding in bindings]
            require(keys[0] is not None and keys[0] == keys[1], "E_COLLAB_WORKSPACE")
            room = body.resume or secrets.token_hex(12)
            keys = {name: secrets.token_urlsafe(32) for name in ids}
            state = dict(id=room, goal=body.goal, started=time.time(), sessions=ids, lead=None, events=[], requests={},
                         versions={}, uses={}, intents={})
            await db.execute(SCHEMA)
            if body.resume:
                row, old = await load(db, room)
                prior = json.loads(row["bindings"])
                require(not old.get("closed") and body.goal == old["goal"])
                for before, after in zip(prior, bindings):
                    require(workspace_key(*before[:3]) == workspace_key(*after[:3])
                            and before[3] == after[3] and before[5] == after[5],
                            "E_COLLAB_WORKSPACE",403)
                require(prior != bindings or old["sessions"] != ids)
                event(old, "User", "resume", "确认新会话接替原有分工")
                old.update(sessions=ids, resumed=time.time())
                await db.execute("UPDATE collaboration SET state=?,bindings=?,keys=? WHERE id=?",
                                 (json.dumps(old),json.dumps(bindings),
                                  json.dumps({k:digest(v) for k,v in keys.items()}),room))
                signal()
                return dict(id=room, keys=keys)
            if body.lead:
                state["lead"] = "CodeArts"
                event(state,"User","lead")
            await db.execute("INSERT INTO collaboration VALUES(?,?,?,?)",
                             (room, json.dumps(state), json.dumps(bindings),
                              json.dumps({k: digest(v) for k, v in keys.items()})))
            signal()
            return dict(id=room, keys=keys)

    async def load(db, room):
        await db.execute(SCHEMA)
        row = await one(db, "SELECT * FROM collaboration WHERE id=?", (room,))
        require(row, "E_COLLAB_ROOM", 404)
        return row, json.loads(row["state"])

    async def save(db, s):
        await db.execute("UPDATE collaboration SET state=? WHERE id=?", (json.dumps(s), s["id"]))
        signal()

    @api.post("/{room}/analysis")
    async def analyze(room: str, x_agentguard_token: str = Header(""),
                      include_progress: bool = Body(False, embed=True, strict=True)):
        auth(x_agentguard_token)
        require(allow_message_body.get(), "E_SPACE_BODY_DISABLED", 403)
        async with transaction(get_store()) as db:
            row = await one(db, "SELECT state FROM collaboration WHERE id=?", (room,))
            require(row, "E_COLLAB_ROOM", 404)
            state = json.loads(row["state"])
            require(not state.get("closed") and len(state["intents"]) == 2)
        return await advise(state, include_progress=include_progress)

    @api.post("/{room}/mode/{mode}")
    async def mode(room: str, mode: Literal["free", "lead", "close"], x_agentguard_token: str = Header("")):
        auth(x_agentguard_token)
        async with transaction(get_store(), write=True) as db:
            row, s = await load(db, room)
            require(not s.get("closed"))
            if mode == "close":
                s["closed"] = True
                await db.execute("UPDATE collaboration SET keys='{}' WHERE id=?", (room,))
            s["lead"] = "CodeArts" if mode == "lead" else None
            if not s["lead"]:
                for r in s["requests"].values():
                    if r["action"] == "delegate" and r["status"] == "pending":
                        r["status"] = "cancelled"
            event(s, "User", mode)
            await save(db, s)
            return s

    @api.post("/{room}/sync")
    async def sync(room: str, body: Action | None = None, x_agentguard_token: str = Header(""),
                   x_collaboration_key: str = Header("")):
        p = auth(x_agentguard_token, ("exec",))
        async with transaction(get_store(), write=True) as db:
            row, s = await load(db, room)
            actor = next((k for k, hashed in json.loads(row["keys"]).items()
                          if secrets.compare_digest(hashed, digest(x_collaboration_key))), None)
            require(actor, "E_COLLAB_KEY", 403)
            bindings = [fingerprint(await binding_for(db, sid)) for sid in s["sessions"].values()]
            require(bindings == json.loads(row["bindings"]) and p.subject == bindings[0][0],
                    "E_COLLAB_BINDING", 403)
            result = None
            if body and body.action == "preview":
                # Validate on a detached copy without reserving IDs or consuming requests.
                mutate(json.loads(row["state"]), actor, body.model_copy(update={"action": "publish"}))
                result = {"valid": True, "published": False}
            elif body:
                call = digest(json.dumps([actor, body.call_id]))
                signature = digest(body.model_dump_json())
                result = next((e for e in s["events"] if e.get("call") == call), None)
                if result:
                    require(result["signature"] == signature, "E_COLLAB_REPLAY")
                else:
                    result = mutate(s, actor, body)
                    result.update(call=call, signature=signature)
                    await save(db, s)
            s["issues"] = rules(s)
            return dict(actor=actor, result=result, project=s)

    return api
