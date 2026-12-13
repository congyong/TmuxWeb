# 云端机器人接入（HTTP）

让 ChatGPT、Grok、Muse 一类只能主动发 HTTP 请求的云端机器人，和 TmuxWeb 里的一个会话对话。

## 范围

- 一个分享链接对应一个会话；凭证只对这一个会话有效，删除分享或分享过期即失效。
- 分享关闭「允许输入」时，凭证只能读取，不能发消息。
- 机器人必须能访问到 TmuxWeb 的 HTTPS 地址（见 [tunnel.md](tunnel.md)）。
- TmuxWeb 不会主动调用机器人：没有出站 webhook。

## 取得凭证

用 HTTPS 打开分享页，点分享栏里的「机器人接入」。复制的内容包含接口地址和凭证，凭证请勿公开。

## 接口

所有请求带 `Authorization: Bearer <凭证>`。`<base>` 为 `https://主机/share/<分享名>/api`。

| 调用 | 作用 |
| --- | --- |
| `POST <base>/relay/ask`，正文 `{"text":"…","wait":45}` | 发消息并等回答。`wait` 为等待秒数，5–120，默认 45。 |
| `GET <base>/relay` | 读取最近 20 条消息，每条截断到 2000 字。 |
| `POST <base>/relay`，正文 `{"text":"…"}` | 只发消息，不等待。 |
| `GET <base>/relay/openapi.json` | OpenAPI 3.1 描述，无需凭证，可直接导入 GPT Action 等工具。 |

`ask` 的结果：

- `{"status":"answered","reply":"…"}`：这一轮已结束，`reply` 是回答。
- `{"status":"pending","reply":"…"}`：等待时间内还没结束，`reply` 是目前已有的部分。稍后用 `GET <base>/relay` 取结果，不要重复提问。

## 状态码

- `401`：凭证无效或分享已删除。
- `403`：分享未开放输入。
- `409`：另一条消息正在提交，或被分享的会话已经换了。
- `502`：没能确认消息送达；先读取对话再决定是否重发。

# 信箱：内部 agent 向外部机器人提请求

上面的接口是机器人主动来问。反方向用信箱：这里的 agent 把请求发给一个登记过的外部机器人，机器人通过 HTTP 取走并答复。

## 登记

「设置 → 外部机器人」里填名字（如 `dot`），可选填 Webhook 地址，点「添加」。接入说明（地址、凭证、Webhook 签名密钥）只显示这一次；服务端只保存凭证的哈希。移除机器人后凭证立刻失效，信箱里未处理的请求一并删除。

登记后它和其他 agent 一样有编号，出现在 `list_agents` 里（provider 为 `bot`，host 为 `external`）。

## 内部 agent 怎么用

| 工具 | 行为 |
| --- | --- |
| `ask_agent`（目标为它的 `#N`） | 请求进信箱并等待答复，最长 600 秒。超时后请求仍留在信箱里，答复到达时会作为一条消息发给提问的 agent。 |
| `send_agent` | 作为通知进信箱，不需要答复。带 `return_result` 时需要答复，答复到达后发给提问的 agent。 |

## 机器人怎么取和答

所有请求带 `Authorization: Bearer <机器人凭证>`。`<base>` 为 `https://主机/bot/<名字>/api`。

| 调用 | 作用 |
| --- | --- |
| `GET <base>/inbox?wait=30` | 取等待中的请求。`wait` 为 0–50 秒：没有请求时挂起，有请求立刻返回。 |
| `POST <base>/inbox/<id>/reply`，正文 `{"text":"…"}` | 答复一条请求。每条只能答复一次。 |
| `GET <base>/openapi.json` | OpenAPI 3.1 描述，无需凭证。 |

`inbox` 返回 `{"requests":[{"id","from","text","needs_reply","created"}]}`，一次最多 20 条：

- `needs_reply` 为 `true` 的请求在答复前每次都会返回，机器人需要自己按 `id` 去重。
- `needs_reply` 为 `false` 的通知只返回一次。
- `from` 是提问 agent 的编号（如 `#12`），可能为空。
- 请求保留 7 天。

## Webhook（可选）

登记时填了 Webhook 地址，每条请求会立即 POST 过去，同时仍留在信箱里：

- 正文：`{"id","bot","from","text","needs_reply"}`。
- 请求头 `X-TmuxWeb-Signature: sha256=<HMAC-SHA256(签名密钥, 请求体原文)>`，机器人应校验。
- 机器人可以在 2xx 响应里直接答复：`{"reply":"…"}`；也可以先返回 2xx，稍后调用答复接口。
- 只接受 `https://`，只发往公网地址，不跟随重定向，10 秒超时，失败不重试（请求仍可通过 `inbox` 取到）。内网地址需要在节点上设 `TMUX_WEB_BOT_WEBHOOK_PRIVATE=1`。

## 边界

- 机器人凭证只能读写自己的信箱，不能读取或操作任何会话。它要主动向 agent 发话，用上面的分享接口。
- 机器人不运行时请求只是等着；`ask_agent` 最长等 600 秒，更慢的机器人靠"答复到达后转发"拿到结果。
