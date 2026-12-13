"""Fixed loopback dsh protocol adapter. One JSON request on stdin; JSON lines on stdout."""
import base64
from email import policy
from email.parser import BytesParser
import hashlib
import http.client
import inspect
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import socket
import stat
import sys
import time
import uuid
from urllib.parse import urlencode

ORIGIN = "http://127.0.0.1:3094"
SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
LIMIT = 8 * 1024 * 1024
MAX_MESSAGES = 500
ACTIVITY_ROWS = 60


def private_text(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("private configuration required")
        return file.read(8192)


def authentication():
    fields = {}
    for line in private_text(Path.home() / ".config/dsh-auth.env").splitlines():
        key, _, value = line.partition("=")
        if key in ("DSH_AUTH_USER", "DSH_AUTH_PASS"):
            fields[key] = shlex.split(value)[0]
    pair = fields["DSH_AUTH_USER"] + ":" + fields["DSH_AUTH_PASS"]
    return "Basic " + base64.b64encode(pair.encode()).decode()


def unpack_response(raw, content_type):
    if not content_type.startswith("multipart/form-data"):
        return json.loads(raw)
    envelope = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + raw)
    parts = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
             for part in envelope.iter_parts()}
    frame = json.loads(parts["metadata"])
    attachment, = frame["attachments"]
    if attachment["path"] != ["data"] or attachment["codec"] != "bytes":
        raise ValueError("unexpected binary response")
    frame["result"]["value"]["data"] = parts[attachment["part"]]
    return frame


class FileReceiptExpired(ValueError):
    pass


class Refused(ValueError):
    """The gateway understood the request and said no. ``code`` is its own error code."""
    def __init__(self, code, details=None):
        super().__init__(code)
        self.code, self.details = code, details if isinstance(details, dict) else {}


TITLE_MAX = 120
WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
# What the sidebar may be told about a refusal. Anything else stays "gateway_unavailable".
REFUSALS = {"session/model-unavailable": "unknown_model", "workspace/invalid-path": "invalid_path", "workspace/name-conflict": "name_conflict",
            "workspace/session-active": "session_active", "session/conflict": "session_conflict"}


def rpc(auth, method, args, timeout=8, optional=False):
    rid = str(uuid.uuid4())
    body = json.dumps(dict(type="client-request", rpcId=rid, method=method, payload={"args": args}))
    conn = http.client.HTTPConnection("127.0.0.1", 3094, timeout=timeout)
    try:
        conn.request("POST", "/api/" + method, body, {"Authorization": auth, "Origin": ORIGIN,
                                                     "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("gateway unavailable")
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("response too large")
        frame = unpack_response(raw, response.getheader("Content-Type", ""))
        if (frame.get("rpcId") == rid and method == "session/prompt" and
                (frame["result"].get("error") or {}).get("details", {}).get("reason") == "FILE_NOT_STAGED"):
            raise FileReceiptExpired()
        if frame.get("rpcId") == rid and frame["result"].get("ok") is False:
            error = frame["result"].get("error")
            if isinstance(error, dict) and error.get("code") in REFUSALS:
                raise Refused(error["code"], error.get("details"))
        if frame.get("rpcId") != rid or frame["result"].get("ok") is not True:
            raise ValueError("gateway rejected request")
        return frame["result"].get("value") if optional else frame["result"]["value"]
    finally:
        conn.close()


COMMAND = re.compile(r"/([a-z][a-z0-9_-]{0,59})(?=$|[\t\n\r ])")
SKILL = re.compile(r"[^\W\d]?[\w][\w.-]{0,95}")


def slash_catalog(auth, sid):
    """What a chat's composer offers after "/": the harness's own commands and its skills."""
    commands = [str(row["name"]) for row in rpc(auth, "commands/list", {"agentId": sid})
                if isinstance(row, dict) and COMMAND.fullmatch("/" + str(row.get("name") or ""))]
    try:
        listed = rpc(auth, "skills/list", {"request": {"sessionId": sid}})["skills"]
        skills = [str(row["name"]) for row in listed if isinstance(row, dict) and SKILL.fullmatch(str(row.get("name") or ""))]
    except (OSError, ValueError, KeyError, TypeError):
        skills = []          # an older harness has no skill catalog; its commands still list
    return commands[:512], skills[:512]


def run_command(auth, sid, text):
    """Run ``/name …`` as the harness's own command. None when the harness has no such command."""
    found = COMMAND.match(text)
    if not found or found[1] not in slash_catalog(auth, sid)[0]:
        return None
    done = rpc(auth, "commands/execute", {"agentId": sid, "line": text, "submittedAttachments": []}, timeout=20, optional=True)
    if done is None:
        return None
    result = done["result"]
    if result.get("kind") not in ("success", "error"):
        raise ValueError("unconfirmed")
    return dict(accepted=True, command=found[1], ok=result["kind"] == "success", note=str(result.get("text") or "")[:600])


def catalog(auth):
    items = {}
    args = {}
    # Respect native pagination while bounding the work of one inventory read.
    for _ in range(32):
        page = rpc(auth, "session/list", {"_request": args})
        for row in page["items"]:
            sid = row.get("sessionId", "")
            if not SID.fullmatch(sid) or row.get("origin") == "subagent":
                continue
            values = row.get("projections", {}).get("values", {})
            title = str(values.get("title") or "").strip() or f"未命名对话 · {sid[-8:]}"
            cwd = row.get("cwd") or ""
            path = PureWindowsPath(cwd) if PureWindowsPath(cwd).drive else Path(cwd)
            blank = row.get("blank", (values.get("sessionListMetadata") or {}).get("blank"))
            items[sid] = dict(id=sid, title=title[:160], blank=blank is True, model=values.get("modelSelection"),
                              workspace=path.name or path.anchor or "未指定工作区",
                              workspace_id=hashlib.sha256(str(path).encode()).hexdigest()[:20],
                              updated=row["updatedAt"], running=row["running"])
        cursor = page.get("nextCursor")
        if not cursor:
            return list(items.values())
        if cursor == args.get("cursor"):
            break
        args = {"cursor": cursor}
    raise ValueError("incomplete catalog")


def stream_first(auth, endpoint, args):
    """The first item of a gateway stream: for a ``follow`` endpoint, the complete current state."""
    from websockets.sync.client import connect
    stream = str(uuid.uuid4())
    options = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}
    with connect("ws://127.0.0.1:3094/api/remote.mux", origin=ORIGIN, additional_headers={"Authorization": auth},
                 open_timeout=5, close_timeout=1, max_size=LIMIT, **options) as ws:
        ws.send(json.dumps(dict(type="open", streamId=stream, endpoint=endpoint, payload={"args": args})))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            frame = json.loads(ws.recv(timeout=8))
            if frame.get("streamId") != stream:
                continue
            if frame.get("type") != "item":
                raise ValueError("stream closed")
            return frame["value"]
    raise ValueError("stream silent")


def registry(auth):
    """The harness's own project list: every workspace, empty ones too, and the chats it has put away.

    None when this harness has no workspace registry; chats are then grouped by folder as before
    and nothing can be added or removed."""
    try:
        frame = stream_first(auth, "workspace/follow", {})
        if frame.get("type") != "baseline":
            return None
        value = frame["value"]
        rows = []
        for item in value["items"]:
            wid, path = item["workspaceId"], item["path"]
            if not isinstance(wid, str) or not WORKSPACE.fullmatch(wid) or not isinstance(path, str):
                continue
            folder = PureWindowsPath(path) if PureWindowsPath(path).drive else Path(path)
            title = str(item.get("title") or "").strip() or folder.name or folder.anchor or "未命名工作区"
            rows.append(dict(id=wid, title=title[:TITLE_MAX], path=path[:4096],
                             sessions=[sid for sid in item["sessionIds"] if isinstance(sid, str)]))
        return dict(workspaces=rows, archived={sid for sid in value["archivedSessionIds"] if isinstance(sid, str)})
    except Exception:
        return None


def inventory(auth):
    """Chats placed in the harness's workspaces, in its order, without the archived ones."""
    sessions, known = catalog(auth), registry(auth)
    if known is None:
        return sessions, None
    owner = {sid: row for row in known["workspaces"] for sid in row["sessions"]}
    order = {sid: index for index, sid in enumerate(owner)}
    kept = []
    for item in sessions:
        if item["id"] in known["archived"]:
            continue
        home = owner.get(item["id"])
        if home:
            item = dict(item, workspace=home["title"], workspace_id=home["id"], managed=True)
        kept.append(item)
    kept.sort(key=lambda item: order.get(item["id"], len(order)))
    return kept, [dict(id=row["id"], title=row["title"], path=row["path"]) for row in known["workspaces"]]


def clean_title(value):
    title = " ".join(value.split()) if isinstance(value, str) else ""
    if not title or len(title) > TITLE_MAX or any(ord(ch) < 32 for ch in title):
        raise ValueError("invalid title")
    return title


def manage(auth, request, sessions, workspaces):
    """Add, rename and remove workspaces and chats through the harness's own registry.

    Removing a workspace only takes it off the list: its folder, files and chats stay.
    A chat is archived, never erased; the harness keeps its history and can restore it."""
    op = request["op"]
    if workspaces is None:
        return emit({"error": "unmanaged"})
    if op == "workspace_create":
        path = request["path"]
        if (not isinstance(path, str) or not path.startswith("/") or len(path) > 1024 or "\x00" in path
                or any(part in ("", ".", "..") for part in path.rstrip("/").split("/")[1:]) or path == "/"):
            return emit({"error": "invalid_path"})
        path = path.rstrip("/")
        if request.get("create") is True:
            try:
                os.makedirs(path, mode=0o755, exist_ok=True)
            except OSError:
                return emit({"error": "invalid_path"})
        value = rpc(auth, "workspace/create", {"request": {"path": path}})
        return emit({"workspace": value["workspace"]["workspaceId"], "created": value.get("created") is True})
    if op == "session_archive" or op == "session_rename":
        sid = request["session"]
        if sid not in {row["id"] for row in sessions}:
            return emit({"error": "unknown_session"})
        if op == "session_rename":
            value = rpc(auth, "session/rename", {"request": {"sessionId": sid, "title": clean_title(request["title"])}})
            return emit({"title": value["title"]})
        payload = {"sessionId": sid}
        if request.get("stop") is True:
            payload["stopActivity"] = True
        value = rpc(auth, "workspace/archiveSession", {"request": payload})
        if sid not in value["archivedSessionIds"]:
            raise ValueError("unconfirmed")
        return emit({"archived": True})
    wid = request["workspace"]
    if wid not in {row["id"] for row in workspaces}:
        return emit({"error": "unknown_workspace"})
    if op == "workspace_delete":
        if rpc(auth, "workspace/delete", {"request": {"workspaceId": wid}}).get("deleted") is not True:
            raise ValueError("unconfirmed")
        return emit({"deleted": True})
    if op == "workspace_rename":
        value = rpc(auth, "workspace/rename", {"request": {"workspaceId": wid, "title": clean_title(request["title"])}})
        return emit({"title": value["workspace"]["title"]})
    if op == "session_create":
        sid = rpc(auth, "session/create", {"request": {"workspaceId": wid}})["sessionId"]
        if not isinstance(sid, str) or not SID.fullmatch(sid):
            raise ValueError("unconfirmed")
        return emit({"session": sid})
    raise ValueError("unsupported operation")


MANAGE = ("workspace_create", "workspace_delete", "workspace_rename", "session_create", "session_archive", "session_rename")


def presented_files(data):
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        return []
    files = []
    for index, file in enumerate(data["files"]):
        path = file.get("path") if isinstance(file, dict) else None
        if not isinstance(path, str) or not path.strip() or len(path) > 4096 or "\x00" in path:
            continue
        files.append(dict(index=index, path=path, name=PureWindowsPath(path).name[:255],
                          description=str(file.get("description") or "")[:320]))
    return files


def delivered_file(auth, sid, seq, index):
    # Resolve the original index in the durable event, even after the SSE subscriber closes.
    page = rpc(auth, "session/page", {"request": {"address": {"kind": "session", "sessionId": sid},
               "throughSeq": seq, "maxMessages": 1}})
    for record in page["records"]:
        event = record.get("event", {})
        if event.get("seq") == seq and event.get("type") == "deliverables/presented":
            return next((f for f in presented_files(event["data"]) if f["index"] == index), None)
    return None


def serve_delivery(auth, request):
    sid = request["session"]
    file = delivered_file(auth, sid, request["seq"], request["index"])
    if not file:
        return emit({"error": "unknown_file"})
    scope = {"workspaceFileScopeId": sid, "path": file["path"]}
    stat = rpc(auth, "workspaceFiles/stat", scope)
    size = stat["bytes"]

    def chunk(offset, length):
        part = rpc(auth, "workspaceFiles/readBytes", {**scope, "options": {"range": {"offset": offset, "length": length}}})
        data = part["data"]
        if (part["version"] != stat["version"] or part["absolutePath"] != stat["absolutePath"] or
                part["offset"] != offset or len(data) != min(length, size-offset)):
            raise ValueError("file changed")
        return data

    if request["op"] == "download":
        emit({"name": file["name"], "size": size})
        for offset in range(0, size, 256 * 1024):
            emit({"chunk": base64.b64encode(chunk(offset, 256 * 1024)).decode("ascii")})
        return
    result = dict(name=file["name"], size=size, kind="binary")
    prefix = chunk(0, min(128 * 1024, size)) if size else b""
    signatures = [(b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"),
                  (b"GIF89a", "image/gif"), (b"GIF87a", "image/gif"), (b"%PDF-", "application/pdf")]
    mime = next((mime for magic, mime in signatures if prefix.startswith(magic)), None)
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        mime = "image/webp"
    if mime and size <= 2 * 1024 * 1024:
        payload = prefix if size == len(prefix) else prefix + chunk(len(prefix), size-len(prefix))
        result.update(kind="media", mime=mime, data=base64.b64encode(payload).decode("ascii"))
    elif mime:
        result["kind"] = "large"
    elif b"\x00" not in prefix:
        import codecs
        try:
            text = codecs.getincrementaldecoder("utf-8-sig")().decode(prefix, final=len(prefix) == size)
        except UnicodeDecodeError:
            pass
        else:
            result.update(kind="text", text=text, truncated=len(prefix) < size)
    emit(result)


def message(entry):
    event = entry.get("event", {})
    seq = event.get("seq")
    if type(seq) is not int or seq < 0:
        return None
    kind = event.get("type")
    data = event.get("data", {})
    if kind in ("user/message", "assistant/message"):
        role = kind.split("/")[0]
        msg = data if role == "user" else data["message"]
        parts = [p["text"] for p in msg["content"] if p.get("type") == "text" and isinstance(p.get("text"), str)]
        if role == "user":
            parts.extend("📎 " + p["attachment"]["name"] for p in msg["content"]
                         if p.get("type") == "file" and isinstance(p.get("attachment"), dict)
                         and isinstance(p["attachment"].get("name"), str))
        text = "\n".join(parts)
    elif kind == "deliverables/presented":
        files = presented_files(data)
        if not files:
            return None
        return dict(seq=seq, time=event.get("time"), role="delivery", text="交付文件",
                    files=[{k: v for k, v in file.items() if k != "path"} for file in files])
    elif kind in ("approval/asked", "approval/decided"):
        role = "audit"
        text = "已请求审批，请在 dsh 中处理" if kind.endswith("asked") else "审批已处理"
    else:
        return None
    if not text.strip():
        return None
    return dict(seq=seq, time=event.get("time"), role=role,
                text=text if len(text) <= 16000 else text[:16000] + "…")


# The harness's tool names, as its own interface words them.
TOOLS = {"bash": "运行命令", "job_output": "查看任务输出", "job_kill": "停止任务", "read": "读取文件",
         "write": "写入文件", "edit": "编辑文件", "multi_edit": "编辑文件", "glob": "查找文件", "grep": "搜索内容",
         "ls": "列出目录", "web_fetch": "读取网页", "web_search": "搜索网页", "present": "交付文件",
         "todo_write": "更新待办", "task": "委派子任务", "ask_user": "向你提问"}
DETAIL_KEYS = ("description", "command", "file_path", "path", "url", "query", "pattern", "prompt", "job_id")


def activity(entry):
    """One line for a step the agent takes between messages: which tool, and what it said it is for."""
    event = entry.get("event", {})
    seq, kind, data = event.get("seq"), event.get("type"), event.get("data")
    if type(seq) is not int or seq < 0 or not isinstance(data, dict):
        return None
    row = dict(seq=seq, time=event.get("time"), role="activity")
    if kind == "tool/call":
        name = data.get("name") if isinstance(data.get("name"), str) else ""
        try:
            args = json.loads(data.get("arguments") or "{}")
        except (TypeError, ValueError):
            args = {}
        detail = next((args[key] for key in DETAIL_KEYS if isinstance(args, dict) and isinstance(args.get(key), str)
                       and args[key].strip()), "")
        detail = " ".join(detail.split())
        label = TOOLS.get(name) or "调用工具 " + name[:40]
        return dict(row, text=(label + " " + (detail if len(detail) <= 160 else detail[:160] + "…")).strip())
    if kind == "tool/result" and isinstance(data.get("message"), dict) and data["message"].get("isError") is True:
        return dict(row, text="上一步返回了错误", failed=True)
    if kind == "compaction/start":
        return dict(row, text="压缩上下文")
    return None


class Progress:
    """Whether a turn is running and what it is doing, read from the session's own events."""
    def __init__(self, running=False):
        self.running, self.since, self.label = running, None, ""

    def feed(self, entry):
        event = entry.get("event", {})
        kind = event.get("type")
        if kind == "turn/start":
            self.running, self.since, self.label = True, event.get("time"), ""
        elif kind == "turn/end":
            self.running, self.since, self.label = False, None, ""
        elif kind in ("step/start", "tool/result", "compaction/end"):
            self.label = ""
        elif kind in ("tool/call", "compaction/start"):
            row = activity(entry)
            self.label = row["text"] if row else ""

    def frame(self):
        return dict(type="state", running=self.running, since=self.since, label=self.label if self.running else "")


def emit(frame):
    print(json.dumps(frame, ensure_ascii=False, separators=(",", ":")), flush=True)


def model_catalog(auth, summary):
    """The models this harness can route to, and the one the chat will use for its next step."""
    catalog = rpc(auth, "session/modelCatalog", {})
    groups = []
    for group in catalog.get("groups") or []:
        models = [m["id"] for m in group.get("models") or [] if isinstance(m.get("id"), str) and 0 < len(m["id"]) <= 80]
        if isinstance(group.get("id"), str) and 0 < len(group["id"]) <= 60 and models:
            groups.append(dict(provider=group["id"], models=models))
    chosen = (summary.get("model") or {}) if isinstance(summary, dict) else {}
    current = chosen.get("next") or chosen.get("lastUsed") or catalog.get("default") or {}
    return groups, current if isinstance(current, dict) else {}


def follow(auth, sid, running=False):
    from websockets.sync.client import connect
    stream = str(uuid.uuid4())
    req = dict(address=dict(kind="session", sessionId=sid), maxMessages=MAX_MESSAGES)
    started = time.monotonic()
    options = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}
    with connect("ws://127.0.0.1:3094/api/remote.mux", origin=ORIGIN, additional_headers={"Authorization": auth},
                 open_timeout=5, close_timeout=1, max_size=LIMIT, **options) as ws:
        ws.send(json.dumps(dict(type="open", streamId=stream, endpoint="session/follow",
                                payload={"args": {"request": req}})))
        ready = False
        progress, told = Progress(running), None
        while time.monotonic() - started < 1800:
            try:
                frame = json.loads(ws.recv(timeout=12))
            except TimeoutError:
                if not ready:
                    raise
                emit({"type": "ping"})
                continue
            if frame.get("streamId") != stream:
                continue
            if frame.get("type") != "item":
                raise ValueError("session follow closed")
            item = frame["value"]
            if item["type"] == "snapshot":
                if item["header"]["id"] != sid:
                    raise ValueError("unexpected session")
                rows, turn = [], []
                for record in item["records"]:
                    progress.feed(record)
                    if row := message(record):
                        if row["role"] == "user":
                            turn = []           # steps are shown for the turn in progress, not for history
                        rows.append(row)
                    elif row := activity(record):
                        turn.append(row)
                rows = sorted(rows + turn[-ACTIVITY_ROWS:], key=lambda row: row["seq"])
                emit(dict(type="snapshot", messages=rows[-MAX_MESSAGES:]))
                ready = True
            elif ready and item["type"] == "event":
                progress.feed(item)
                if row := message(item) or activity(item):
                    emit(dict(type="message", message=row))
            if ready and (now := progress.frame()) != told:
                emit(now)
                told = now


def upload_file(auth, sid, name, size):
    conn = http.client.HTTPConnection("127.0.0.1", 3094, timeout=60)
    try:
        conn.putrequest("POST", "/api/session/uploadFileBinary?" + urlencode({"sessionId": sid, "name": name}))
        for key, value in {"Authorization":auth, "Origin":ORIGIN, "Content-Type":"application/octet-stream",
                           "Content-Length":str(size)}.items():
            conn.putheader(key, value)
        conn.endheaders()
        remaining = size
        while remaining:
            block = sys.stdin.buffer.read(min(remaining, 256 * 1024))
            if not block:
                raise ValueError("incomplete upload")
            conn.send(block)
            remaining -= len(block)
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError("upload unavailable")
        reply = json.loads(res.read(16384))
        if reply.get("ok") is not True:
            return emit({"error":"attachment_rejected"})
        value = reply["value"]
        if value["file"]["bytes"] != size:
            raise ValueError("incomplete receipt")
        emit({"receipt":str(uuid.UUID(value["receiptId"]))})
    finally:
        conn.close()


def run(request):
    auth = authentication()
    if request["op"] == "list" or request["op"] in MANAGE:
        sessions, workspaces = inventory(auth)
        if request["op"] in MANAGE:
            return manage(auth, request, sessions, workspaces)
        frame = {"items": [{k: v for k, v in row.items() if k != "model"} for row in sessions], "host": socket.gethostname()}
        if workspaces is not None:
            frame["workspaces"] = workspaces
        return emit(frame)
    sessions = catalog(auth)
    sid = request["session"]
    if sid not in {r["id"] for r in sessions}:
        return emit({"error": "unknown_session"})
    if request["op"] == "upload":
        return upload_file(auth, sid, request["name"], request["size"])
    if request["op"] in ("preview", "download"):
        return serve_delivery(auth, request)
    if request["op"] == "follow":
        return follow(auth, sid, next(row["running"] is True for row in sessions if row["id"] == sid))
    if request["op"] in ("models", "model"):
        groups, current = model_catalog(auth, next(row for row in sessions if row["id"] == sid))
        if request["op"] == "model":
            provider, model = request["provider"], request["model"]
            if not any(group["provider"] == provider and model in group["models"] for group in groups):
                return emit({"error": "unknown_model"})
            current = rpc(auth, "session/selectModel", {"request": {"sessionId": sid, "provider": provider, "model": model}})["selected"]
            if current.get("provider") != provider or current.get("model") != model:
                raise ValueError("unconfirmed")
        return emit(dict(groups=groups, current=str(current.get("model") or "")[:80],
                         current_provider=str(current.get("provider") or "")[:60]))
    if request["op"] == "commands":
        commands, skills = slash_catalog(auth, sid)
        return emit(dict(commands=commands, skills=skills))
    if request["op"] != "prompt":
        raise ValueError("unsupported operation")
    text = request["text"]
    receipts = request.get("receipts", [])
    if not isinstance(text, str) or not (text.strip() or receipts) or len(text) > 16000:
        raise ValueError("invalid text")
    if text.startswith("/") and not receipts:
        done = run_command(auth, sid, text.rstrip())
        if done is not None:
            return emit(done)
    payload = dict(requestId=str(uuid.UUID(request["id"])), sessionId=sid, mode="queue",
                   content=([dict(type="text", text=text)] if text.strip() else []) +
                           [dict(type="file", receiptId=str(uuid.UUID(r))) for r in receipts])
    result = rpc(auth, "session/prompt", {"request": payload})
    if result.get("accepted") is not True:
        raise ValueError("unconfirmed")
    emit({"accepted": True})


if __name__ == "__main__":
    try:
        run(json.loads(sys.stdin.buffer.readline(200000)))
    except FileReceiptExpired:
        emit({"error":"expired_receipt"})
    except Refused as refusal:
        emit({"error": REFUSALS[refusal.code]})
    except BrokenPipeError:
        pass
    except Exception:
        # The upstream error may contain request content or credentials.
        emit({"error": "gateway_unavailable"})
