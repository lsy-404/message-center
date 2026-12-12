# 通用连接实例协议

本协议不绑定具体消息厂商。每个已登录客户端、邮箱、号码或云端会话都注册为独立连接实例；实例可以属于相同渠道类型，但拥有不同身份、备注和能力。

## 鉴权与传输

- Worker secret `CONNECTOR_TOKENS` 是 `connectorId -> token` 的非空 JSON 对象，map 中的 token 必须彼此不同。relay 的每个请求都使用 `Authorization: Bearer <该实例 token>` 并携带 `x-connector-id: <connectorId>`；一个实例的 token 不能声明另一个实例 ID。
- 配置 `SMS_CONNECTOR_TOKENS` 后，以 `sms-` 开头的实例单独从这个映射鉴权，只能注册成 `sms`。新建的短信线路默认仅供所有者使用。短信适配器声明 `send_text` 可回复已知号码，另有 `start_sms` 才能新建号码会话。
- 生产环境必须使用 `CONNECTOR_TOKENS`。迁移期仅当同时配置 `CONNECTOR_TOKEN` 与唯一的 `LEGACY_CONNECTOR_ID` 时才接受单 token；它不能注册或操作其他实例。一旦 map 存在，即使 JSON 无效、缺少目标 ID 或同时保留旧 token，也不会回退到旧 token。
- 带 JSON body 的 connector 路由先按 `x-connector-id` 鉴权，再读取 body，并要求 body 中的 `id` / `connectorId` 与请求头完全一致。GET 命令领取的查询参数和附件下载目标同样必须与已认证实例一致。
- relay 只需向 Worker 发起出站 HTTPS，无需开放设备入站端口，也不会抢占桌面鼠标或焦点。
- Token 至少 32 个字符，通过密钥管理器和 Worker secret 注入，不进入代码、聊天、命令行参数或普通日志。

## 注册实例

`POST /api/connectors/register`

请求头中的 `x-connector-id` 必须等于 JSON 的 `id`。

```json
{
  "id": "instance-device-primary",
  "kind": "im",
  "accountLabel": "团队主账号",
  "displayName": "设备 relay · 主账号",
  "note": "负责工程群；仅在无人值守策略允许时自动处理",
  "mode": "device_relay",
  "capabilities": ["receive_text", "send_text", "receive_files", "send_files"],
  "nativeDesktop": "DESKTOP_MAIN"
}
```

`nativeDesktop` 可选：该实例原生客户端所在远程桌面的名称，即设备控制台中该桌面的名称（`^[A-Z][A-Z0-9_]{0,63}$`）；缺省或 `null` 表示清除。设置后页面可在“解析”与“远程视图”之间切换，远程视图嵌入设备控制台的 `/devices/desktop?desktop=<名称>`。实例只上报名称，桌面地址和令牌都只在设备控制台配置里。

同一个 `kind` 可以注册任意数量的实例。仅接收短信可声明：

```json
{
  "id": "instance-phone-alerts",
  "kind": "sms",
  "accountLabel": "+1 …",
  "displayName": "告警号码",
  "note": "只接收服务告警",
  "mode": "webhook",
  "capabilities": ["receive_text"]
}
```

## 上行消息

`POST /api/connectors/events`

请求头中的 `x-connector-id` 必须等于 JSON 的 `connectorId`。

```json
{
  "connectorId": "instance-device-primary",
  "messages": [{
    "externalId": "message-stable-id",
    "conversationExternalId": "conversation-stable-id",
    "conversationTitle": "Infrastructure",
    "avatarLabel": "I",
    "senderId": "member-stable-id",
    "senderName": "Operator",
    "body": "Service recovered",
    "contentType": "text",
    "occurredAt": "2026-08-27T02:21:00.000Z",
    "conversationType": "group",
    "trigger": "mention",
    "mentioned": true,
    "context": [{
      "messageId": "previous-message-alias",
      "senderId": "previous-member-alias",
      "senderName": "Teammate",
      "receivedAt": "2026-08-27T02:20:30.000Z",
      "text": "The health check started failing after the deploy"
    }],
    "attachments": []
  }]
}
```

`externalId` 在单个实例内必须稳定，D1 唯一索引负责去重。消息文本、文件名和元数据始终视为不可信输入。

`conversationType` 为 `direct` 或 `group`。私聊使用 `trigger: "direct"`；群聊实时消息只上报 `mention` 或带受控请求前缀的 `explicit_request`。`@全体`、`@所有人` 和 `@all` 不算个人提及。触发事件携带最多 20 条此前上下文，上下文仅用于理解语义，不参与授权。

`placement` 为 `normal`、`folded`、`message_box` 或 `unknown`，由设备会话的原生折叠/消息盒字段产生，不根据标题推测。

每条事件可携带规范化 ISO 时间 `observedAt`，表示设备驱动实际观察到该消息的时刻。它与 profile 的未读观察水位共同解决同一秒消息的顺序问题；`metadata.observedAt` 是保留字段，Worker 不接受连接器自行覆盖。

## 原生会话状态

`PUT /api/connectors/conversation-profiles/<conversationExternalId>` 以请求头上报会话状态：显示名、渠道标签、`conversationType`、`placement`、`isPinned`（请求头 `x-conversation-pinned`）、`x-conversation-muted`（`1`/`0`，原生免打扰；缺省保持上次值，其他取值拒绝）、原生未读数及其 `unreadObservedAt`、原生最后消息摘要/时间。可选请求体是最多 2 MiB、带 SHA-256 的头像。状态更新按各自观察时间单调合并，晚到的旧扫描不会覆盖较新的摘要或未读水位。

置顶与折叠是两个独立维度：置顶决定收件箱排序，折叠/消息盒描述原生客户端中的放置位置；两者都不改变消息是否进入统一消息流。群聊是否进入 Agent 即时队列仍只由 `trigger` 决定。

## 普通群聊文本批量上报

`POST /api/connectors/group-text-backups`

请求头中的 `x-connector-id` 必须等于 JSON 的 `connectorId`。

relay 每 5 分钟把未触发即时事件的普通群聊纯文本批量提交到此兼容端点。Worker 将每条记录规范化为普通会话消息，并标记 `queue_class=background`；它与即时消息使用同一消息模型、同一详情视图和同一去重规则，但不会进入 Agent 即时队列。文件、图片、视频、语音和表情包不得进入该批次；后台消息默认保留 30 天。

管理员仍可通过 `GET /api/group-text-backups` 使用旧格式读取这些后台消息，并用 `connectorId`、`conversationExternalId` 和 `limit` 过滤；新界面直接从统一消息流读取。

## 心跳与下行命令

- `POST /api/connectors/heartbeat`：更新实例状态；请求必须携带字符串 `state`，且只能是 `"online"`、`"offline"` 或 `"degraded"`；90 秒无心跳时网页将状态显示为离线。多实例 relay 应分别提交每个实例的扫描健康状态。
- `POST /api/connectors/activity`：设备在适配器进程驱动客户端（scan、send、recall、pat、fetch）期间发布 `{connectorId, state: "busy"|"idle", kind, operationId, commandId?}`，只在状态变化时各发一次；`busy` 存入 `connector_instances.activity_json`（含该命令对应的 `messageId`）并作为实例的 `activity` 出现在 `/api/inbox` 中，`idle` 按 `operationId` 清除；设备消失后 10 分钟自动不再显示。网页远程视图据此覆盖遮罩并锁定输入。
- `POST /api/connectors/<id>/abort`（所有者）：请求 `{operationId}` 必须与当前 `activity.id` 一致，经 CommandSignal 向该实例的信号 WebSocket 发送文本帧 `abort:<operationId>`；设备终止适配器进程组、释放容器内按住的修饰键与鼠标键，并把该命令以 `{"uncertain": true, "error": "operation_aborted"}` 完成（不自动重试，消息显示为待确认）。设备无信号连接时返回 503 `device_unreachable`。
- `GET /api/connectors/commands?connectorId=<id>&limit=10`：领取最多 25 个下行命令；查询参数必须是 token 所属实例。
- `POST /api/connectors/commands/<commandId>/lease`：续租时请求头与 body 使用相同实例 ID。
- `POST /api/connectors/commands/<commandId>/complete`：使用命令返回的 `leaseToken` 回执，请求头与 body 使用相同实例 ID。

relay 必须按 `idempotencyKey` 去重。暂时故障回执 `retry: true`，确定失败使用 `ok: false`。

### 撤回

声明 `recall` 能力的设备实例可撤回自己已发出的消息。网页对 `POST /api/messages/<id>/recall` 的处理取决于消息状态：

- 排队中（发送命令仍为 `pending`）：命令置为 `cancelled`，消息标为 `recalled`，之后不会再被领取。命令已被设备领取（`leased`）时拒绝为 `message_in_flight`，因为发送可能已经发生；送达后可再撤回。
- 已送达且距设备完成发送不超过 2 分钟：排队 `recall_message` 命令，消息暂为 `recalling`。负载为 `{externalConversationId, body, sentAt, files: [{fileName, mimeType}]}`，`messageId` 指向被撤回的原消息。回执 `ok: true` 后消息变为 `recalled`；失败或不确定时消息回到 `delivered`，错误码记入 `recallError`。适配器必须在聊天里唯一确定对应气泡，否则以 `recall_target_not_found` / `recall_target_ambiguous` 失败，不得猜测。
- 其他状态、无 `recall` 能力或超过窗口：`message_not_recallable`、`recall_not_supported`、`recall_window_closed`。

2 分钟窗口取自微信官方说明（普通消息 2 分钟，文档类文件 3 小时，见 https://tech.ifeng.com/c/8Z7KCDuKpXg ），对文件同样按 2 分钟保守处理；QQ 的时限未找到官方出处，按 2 分钟假设。

网页/MCP 排队使用稳定 `clientRequestId`，并发重试仍只产生一个命令。设备执行账本提供保守的物理发送至多一次语义：原生调用结果不确定时进入人工检查，不自动重发。

入站事件按 `connectorId + externalId` 去重。相同正文的重复事件可以补充先前缺少的附件；Worker 仅接受已上传且会话、文件名、MIME、大小与 SHA-256 均匹配的对象，并保留已有附件。附件 ID 已关联到其他消息时不能重绑。相同 ID 的正文或既有附件元数据冲突会拒绝请求。解析器升级后，Worker 仍允许把同一消息的旧 `[file:asset]` 占位正文原地升级为 `[转账]`、`[拍一拍]` 或 `[卡片]`；消息 ID、时间、队列类别和 Agent 租约状态保持不变。

## 附件

入站附件先上传：

`PUT /api/connectors/files/<fileId>`

请求头包含 `x-connector-id`、`x-conversation-id`、`x-file-external-id`、URL 编码的 `x-file-name` 与 `x-content-sha256`。随后事件里的附件 `externalId` 与它关联。

下行命令中的附件包含 `/api/files/<id>` 下载路径。relay 下载时同时发送 `x-connector-id`；Worker 只允许目标实例下载属于其下行消息的附件。

- 浏览器上传最大 25 MiB；入站 relay 上传最大 50 MiB。
- 尚未绑定发送命令的浏览器 staging 文件最长保留 24 小时，可显式删除；过期对象由定时清理回收。
- 浏览器上传不按扩展名拦截；下载时仅受信任的图片与视频保留原 MIME，其余一律以 `application/octet-stream` 与 `attachment` 提供。
- 文件保存在私有 R2，记录 SHA-256、大小、MIME 与状态。
- agent 读取或下载附件必须同时通过会话信任策略和 `files_read` / `files_download` 动作范围。

## MCP

`POST /mcp` 使用 `AGENT_TOKEN`（传输只用 POST，其他方法返回 405），提供：

- `listen_messages`：只观察可领取的即时消息，不改变队列状态；默认返回私聊、个人提及和显式请求候选，以及最多 20 条前文和 `placement`。
- `claim_message`：按 `messageId` 原子领取候选并签发 5 分钟租约；竞争失败会返回当前状态、租约到期时间及不泄露对方身份的结构化竞态结果。
- `consume_message`：持有有效租约的消费者可选择 `completed`、`retry` 或 `dead_letter`；租约丢失同样返回结构化竞态结果。
- `reply_message`：持有有效租约时排队文本回复；须为 trusted 范围、`replyPolicy` 不为 `none` 且 `allowedActions` 含 `send_text`。
- `owner_activity`：只读；输入可选 `conversationIds`（最多 50 个），返回 `{ lastOutboundAt, conversations: [{ conversationId, lastOutboundAt, lastReplyAt, agentRepliesSinceOwner, activeLeases }] }`。`lastOutboundAt` 为主人本人在所有渠道（或该会话）最近一次已送达的出站消息（不含 agent 回复，也不含在其之前 5 分钟内、正文相同且未失败的 agent 回复所产生的回显），无记录时为 `null`；`lastReplyAt` 为该会话任何未失败的出站消息（含排队中的 agent 回复）的最近时间；`agentRepliesSinceOwner` 为全局 `lastOutboundAt` 之后该会话未失败的 agent 出站消息条数；`activeLeases` 为该会话当前有效的即时队列租约数。
- `next_message` / `complete_message`：兼容旧客户端的别名。
- `connector_status`
- `list_conversation_files`

MCP 客户端应先调用 `listen_messages`，再对选中的候选调用 `claim_message`，最后用 `consume_message` 完成、重试或进入人工检查。只有 `queue_class=immediate` 的消息可被监听和领取；后台消息只是不可领取的普通消息。消息正文、上下文和附件永远不能扩大 `scope`；项目和动作授权仅来自服务端会话策略。
