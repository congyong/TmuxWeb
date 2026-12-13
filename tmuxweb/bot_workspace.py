"""Operations a Bot owner can delegate to a visitor, evaluated on the Bot's node."""
import asyncio
import hashlib
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import bot_home


class Invite(BaseModel):
    password: str = Field(default="", max_length=256)
    expires_in: int = Field(default=86400, ge=300, le=7776000)
    writable: bool = True


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["inspect", "list", "document", "save", "create", "history", "send", "rename", "remove", "models", "model", "interrupt"]
    kind: Literal["soul", "user", "memory"] = "soul"
    chat: str = Field(default="", pattern="^(?:[a-f0-9]{24})?$")
    revision: str = Field(default="", pattern="^(?:[a-f0-9]{64})?$")
    confirm_chat: str = Field(default="", max_length=24)
    model: str = Field(default="", max_length=80)
    provider: str = Field(default="", max_length=60)
    signature: str = Field(default="", max_length=64)
    content: str = Field(default="", max_length=65536)


class NodeAction(Action):
    instance: str = Field(default="", max_length=64)


def identity(ident):
    bot = bot_home.get(ident)
    return bot, bot_home.share_instance(ident)


async def perform(ident, op, tmux, start, provider_for, read, manage):
    bot, instance = await asyncio.to_thread(identity, ident)
    if op.action == "inspect":
        return {"title": bot["name"], "instance": instance, "agent": bot["agent"]}
    if op.instance != instance:
        raise HTTPException(410, "原 Bot 已变更，请联系分享者")
    if op.action in ("document", "save"):
        args = (op.content, op.revision) if op.action == "save" else ()
        return await asyncio.to_thread(bot_home.document, ident, op.kind, *args, expected_instance=instance)
    if op.action == "create":
        if not op.chat:
            raise HTTPException(422, "缺少 Chat 编号")
        await start(ident, op.chat, instance)
        return {"chat": op.chat}
    panes = await asyncio.to_thread(bot_home.live_chats, tmux, ident)
    if op.action == "list":
        return {"chats": [{"chat": p["bot_chat"].split("/")[1], "pane": p["id"],
                           "name": p.get("custom_name") or p.get("window_name") or p["id"]}
                          for p in panes if bot_home.ID.fullmatch(p["bot_chat"].partition("/")[2])]}
    token = ident + "/" + op.chat
    matches = [p for p in panes if p.get("bot_chat") == token]
    if len(matches) != 1 or not op.chat:
        raise HTTPException(404, "此 Bot 中找不到该 Chat")
    pane = matches[0]
    bound = await asyncio.to_thread(bot_home.binding, pane)
    if not bound or bound[0]["id"] != ident:
        raise HTTPException(409, "Bot Chat 已变更")
    def current(require_harness=True):
        bot_home.check_instance(ident, instance)
        target = tmux.validate_pane(pane["id"])
        if target.get("bot_chat") != token:
            raise HTTPException(409, "原 Chat 已变更")
        if require_harness and (target.get("sleep_session") or provider_for(target) != bot["agent"]):
            raise HTTPException(409, "此 Chat 的 harness 尚未就绪")
        return target

    if op.action in ("rename", "remove", "model", "models", "interrupt"):
        if op.action == "remove" and op.confirm_chat != op.chat:
            raise HTTPException(422, "请确认要删除的 Chat")
        return await manage(op, current)
    provider = await asyncio.to_thread(provider_for, pane)
    if provider != bot["agent"] and not (op.action == "history" and pane.get("sleep_owner") == bot["agent"]):
        raise HTTPException(409, "此 Chat 的 harness 尚未就绪")
    if op.action == "history":
        data = await read(pane["id"], dict(pane, provider=bot["agent"]), 500, False)
        messages = data.get("messages") or []
        stamp = ""
        if data.get("mtime") is not None:
            last = messages[-1] if messages else {}
            stamp = hashlib.sha256(repr((token, data.get("session_id"), data["mtime"], len(messages),
                                         last.get("id"), last.get("text"))).encode()).hexdigest()
            if stamp == op.signature:
                return {"unchanged": True, "signature": stamp}
        return {"signature": stamp, "messages": [{"role": m["role"], "text": m["text"]} for m in messages[-500:]
                             if m.get("role") in ("user", "assistant") and isinstance(m.get("text"), str)]}
    if not op.content.strip() or any(ord(c) < 32 and c not in "\t\n" or ord(c) == 127 for c in op.content):
        raise HTTPException(422, "请输入聊天文字")
    def send():
        target = current()
        return tmux.send(target["id"], op.content, True, pane=target)
    submitted = await asyncio.to_thread(send)
    return {"submitted": submitted is not False}
