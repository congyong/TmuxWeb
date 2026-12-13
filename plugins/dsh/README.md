# DeepSeek Harness

登录 TmuxWeb 后，在网关所在服务器下展开 `dsh`、工作区，再选择对话，即可在 Chat 阅读最近 500 条记录、接收新增消息和提交文本。分组数字只统计 dsh 未标为空的对话。旧链接 `/dsh?session=ID` 会进入同一个 Chat。审批记录显示在时间线上，审批操作在 dsh 原生界面完成。共享 Chat 链接无法进入这个入口。

网关节点使用本机 `127.0.0.1:3094` 上带 Basic 认证的 dsh 网关，用户名和密码取自当前服务用户的 `~/.config/dsh-auth.env` 中的 `DSH_AUTH_USER` 和 `DSH_AUTH_PASS`。该文件权限须为 0600。网关密码只在此节点使用。

如需从另一台 TmuxWeb 登录访问，在该机服务用户的 `~/.config/tmuxweb/dsh.json`（0600）中设置 `{"ssh":"user@host","root":"/absolute/path/to/TmuxWeb"}`。两端需安装本插件，服务用户需能以已验证的主机密钥和非交互 SSH 登录网关节点。打开会话时建立连接，同一会话的浏览器共享订阅，关闭或隐藏页面后释放订阅。需要禁用时在 TmuxWeb 插件设置中关闭 DeepSeek Harness。

Chat 按 dsh 原生 `deliverables/presented` 事件显示交付清单。点击文件才读取当前版本，UTF-8 文本最多预览前 128 KiB，PNG、JPEG、GIF、WebP 和 PDF 最多预览 2 MiB。原文件支持分块下载，桌面宽度达到 1180px 时预览靠右停驻。

输入栏支持选文件、拖放和粘贴截图。单文件上限 256 MiB，每条消息最多 32 个附件。TmuxWeb 分块暂存上传，再通过网关把原文件交给当前 dsh 会话。上传成功后发送会自动带上该会话的文件引用，也可以只发送附件。移除附件会取消本条消息的引用。

## 在侧边栏管理工作区和对话

侧边栏的 `dsh` 分组按 dsh 自己的工作区列表显示，顺序与 dsh 原生界面一致，空工作区也会列出。

| 位置 | 按钮 | 作用 | dsh 接口 |
| --- | --- | --- | --- |
| `dsh` 行 | ＋ | 添加工作区：填写 dsh 所在服务器上的文件夹绝对路径，文件夹不存在时创建 | `workspace/create` |
| 工作区行 | ＋ | 在此工作区新建对话并直接打开 | `session/create` |
| 工作区行 | 铅笔 | 改工作区名 | `workspace/rename` |
| 工作区行 | 垃圾桶 | 从列表移除工作区 | `workspace/delete` |
| 对话行 | 铅笔 | 改对话名 | `session/rename` |
| 对话行 | 垃圾桶 | 归档对话 | `workspace/archiveSession` |

- 移除工作区只是把它从列表拿掉：文件夹、文件和对话记录都保留，其中的对话回到按文件夹分组的「未指定工作区」一类，不再带管理按钮。
- dsh 没有删除对话的接口。归档只是隐藏，记录保留，可在 dsh 原生界面恢复。对话还在运行时会再确认一次，确认后先停止任务再归档。
- 新建的对话在发出第一条消息前不计入分组数字，只在它被打开时显示在所属工作区下。
- 不属于任何工作区的对话没有管理按钮。Home 和多窗口页的树只读。
- 鼠标悬停时显示对话行的按钮；触屏上一直显示。
- 这些操作只有登录的所有者可用，并且必须从当前页面发起（与发送消息相同的 `X-Tmuxweb-Dsh: chat` 同源检查）。分享页不提供。
- 较旧的 dsh 没有工作区列表接口（`workspace/follow`）时，仍按文件夹分组显示，不出现管理按钮。

## 运行状态、步骤和模型

- **运行状态**：桥接进程从对话的事件流里读 `turn/start`、`turn/end`、`tool/call`、`tool/result`，向页面发 `{"type":"state","running","since","label"}`。输入框上方据此显示当前步骤、`thinking`（在运行但没有工具在跑）或 `idle`。
- **步骤**：`tool/call` 变成一行“工具名 + 说明”，例如 `运行命令 再次运行动态参数名 JNI`。说明取工具参数里的 `description`，没有时取命令、路径或网址的第一行，最长 160 字；工具输出不进入页面。出错的 `tool/result` 显示为“上一步返回了错误”。只列最后一条用户消息之后的步骤，最多 60 行。
- **模型**：`GET /api/dsh/sessions/{id}/models` 读 `session/modelCatalog`，`POST /api/dsh/sessions/{id}/model`（`{provider, model}`）调用 `session/selectModel`。只接受目录里列出的模型，dsh 确认后才算成功，从对话的下一步开始生效。

## 编号、最近和 agent 之间通信

- **编号**：每个有消息的对话在目录里带 `number`，和 tmux pane 用同一套 `#N`（`home_store.ensure_numbers`，按 `dsh:<session>` 记）。
- **收消息**：relay 的目标解析到 `dsh:<session>` 时交给插件的 `relay_target`，由 `Courier.send` 调用 `session/prompt` 送达。`/api/relay/ask` 走 `Dsh.ask`：先读事件流快照，发出问题，等到本轮 `state.running` 变回 false，返回这一轮最后一条助手消息；对话正在运行时返回 409，超时返回 504。
- **不支持**：只粘贴不发送（没有草稿框）、带回程的委派（没有终端可供监视）。这两种请求返回 422，不会发出任何内容。
- **发消息**：dsh 里的 agent 主动联系别的 agent 需要 dsh 自己加载 TmuxWeb 的 MCP 工具，本插件没有改 dsh 的配置。
