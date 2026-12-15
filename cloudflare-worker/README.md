# Message Center

ME 提供统一收件箱、聊天、邮件、短信和设备管理。消息 Worker 提供接入协议、授权、Web Push 与远程 MCP。D1 保存消息、策略、队列和审计记录，R2 保存私有附件。

## 运行架构

- `worker/index.js`：唯一生产运行时入口；不依赖 Pages、Sites、服务器或入站设备端口。
- `ui/` 提供 `@me/messages` Vue 组件，由 ME 按需加载。ME 共用一条实时连接，按可见性和网络状态更新未读数。组件预览页仅供本地开发，生产页面由 ME 提供。消息 Worker 提供 `/messages/api/`、表情资源和通知服务。
- `worker/schema.sql`：D1 schema。`connector_instances` 是连接实例表，不对渠道类型设置唯一约束。
- `connector_instances.native_desktop`：实例所在原生客户端远程桌面的名称，由 `POST /api/connectors/register` 的 `nativeDesktop` 写入。`/api/inbox` 的 `connectors[]` 返回 `nativeDesktop` 与 `native`（已设置桌面名称）。
- 网页是会话列表、消息线程与输入框。实例设置了远程桌面时，可在“解析”与“远程视图”之间切换；远程视图嵌入设备控制台的 `/devices/desktop?desktop=<nativeDesktop>`，由设备控制台提供并鉴权，本 Worker 不转发。
- `wrangler.jsonc`：本地开发与 Wrangler 生产部署配置。
- 客户端登录态和供应商凭据只保留在设备 relay 或对应云 relay 中。
- relay 只向 `https://me.example.com/messages` 发起出站 HTTPS；Worker 不绑定自定义域名，只经设备控制台的 service binding 在 `/messages` 下提供。

## 多账号与能力声明

每个接入实例包含独立的 `id`、`kind`、`accountLabel`、`displayName`、`note`、`mode` 与能力列表。例如同一渠道可以同时注册个人账号和团队账号；一个短信号码可以只声明 `receive_text`，而另一个实例可以声明收发及附件能力。

当前标准能力：

- `receive_text` / `send_text`
- `receive_files` / `send_files`
- `receive_images` / `send_images`
- `receive_video` / `send_video`
- `threads` / `reactions`
- `recall`

发送 API、网页输入框和 MCP 回复都会检查目标实例的实际能力。
原生表情目前只能作为文本占位摘要入库，未实现独立媒体对象的收发，因此不声明表情收发能力。

## 鉴权

- 网页、人工 API 与 OIDC 回调统一挂在 `/messages/` 下（由上游 Worker 经 service binding 转发，URL 原样保留）；Worker 生成的所有 URL 都带 `/messages`。设备 connector、`/mcp`、`/healthz` 等机器端点在未切换前仍可用不带前缀的路径；旧主机上对 `/`、`/app`、`/index.html`、`/login` 的 GET 以 308 跳转到 `OIDC_REDIRECT_URI` 所在源的 `/messages/`。

- 网页与人工 API：`/login` 发起 OIDC Authorization Code + PKCE，身份提供方回调 `/messages/api/auth/callback`。浏览器只保存 opaque、HttpOnly、Secure、SameSite Cookie；D1 `oidc_sessions` 保存服务端会话。会话最长 12 小时并在有效期内刷新，每次受保护请求都通过 token introspection 检查 `active`、`client_id`、`sub` 和 `roles`，仅接受 `roles` 含 `admin` 的账户。ID Token/UserInfo 的普通资料字段不用于管理授权。OIDC 配置或必需 secret 缺失时浏览器认证失败关闭。
- OIDC 非秘密变量为 `OIDC_ISSUER`、`OIDC_CLIENT_ID` 和 `OIDC_REDIRECT_URI`；本仓库的公开配置只放 `example.com` 占位值。为实际站点在私有 `wrangler.local.jsonc` 填写自己的 issuer、客户端 ID 和精确回调 URI。身份提供方登记的客户端必须是 confidential client，认证方法为 `client_secret_basic`，精确回调 URI 为 `https://me.example.com/messages/api/auth/callback`（生产环境替换域名）；退出登录后回到 `/messages/signed-out`；admin-only 应用将 provider 上的 `allow_all` 设为 `false`，并确保没有非管理员账户的显式 allow assignment。`allow_all` 是应用访问策略，与 OAuth 客户端是否 confidential 是不同设置。
- `OIDC_CLIENT_SECRET` 与 `SESSION_SECRET` 是 Worker secrets，不能放入 `vars`、仓库、命令参数或日志。会话密钥独立于 OIDC 客户端密钥。Cloudflare Access 可以作为额外网络边界，但不能替代 Worker 的 OIDC 会话和管理员角色验证。
- 设备/云 relay：生产环境使用 `CONNECTOR_TOKENS` JSON secret（`connectorId -> token`）。每个请求必须同时携带 `x-connector-id` 和该实例的 bearer，实例之间不能互相冒充。迁移期若确实只接一个实例，可同时设置 `CONNECTOR_TOKEN` 与 `LEGACY_CONNECTOR_ID`；未绑定实例的旧 token 不会被接受。
- MCP agent：`AGENT_TOKEN` bearer。
- 设备状态：`DEVICES` service binding 指向 ME 的 `network-control` Worker，`DEVICES_READ_TOKEN` secret 是在 ME 设备监控里创建的只读消费者凭据（可限定设备与有效期）；`DEVICES_ORIGIN` 可覆盖默认的 `https://me.leisiyu.dev`。两者缺一时 `list_devices` 返回 `device_monitor_not_configured`。不要给消息中心 ME 的 connect key，它带远程控制权限。
- Provider 接口：`PROVIDER_TOKEN` bearer，见下节「Provider 接口」。
- `CONNECTOR_TOKENS`、`CONNECTOR_TOKEN`、`AGENT_TOKEN`、`PROVIDER_TOKEN`、`DEVICES_READ_TOKEN`、`OIDC_CLIENT_SECRET` 和 `SESSION_SECRET` 都必须作为 Worker secrets 注入，源码和日志中不保存。
- 会话默认不可信，只有显式策略才能赋予 agent 项目、动作和回复范围。

## Provider 接口

供另一个系统像接入模型网关那样接入消息中心：一个基础 URL 加一个密钥，列出背后的接入实例，增量读取全部消息，并发送已由调用方主人批准的回复。它与 Agent MCP 队列不同：没有 listen/claim/consume 和租约，读取是只读的消息流，发送是直接发出，回复可以在数小时后才发生。

- 鉴权：Worker secret `PROVIDER_TOKEN`（至少 32 个字符），每个请求带 `Authorization: Bearer <PROVIDER_TOKEN>`，用常量时间比较。secret 缺失、过短或 bearer 不符一律返回 401 `{"error":"unauthorized"}`（失败关闭）。用 `pnpm dlx wrangler secret put PROVIDER_TOKEN --config wrangler.local.jsonc` 写入，不要放入 `vars`、仓库、命令参数或日志。
- 路径：`/api/provider/...`，也可带站点前缀，如 `https://host/messages/api/provider/sources`。只有 `agent_access` 不是 `none` 的接入实例可见，`none` 的实例没有来源、消息，也不能发送。
- `GET /api/provider/sources` 返回 `{"sources":[{id, kind, channelLabel, accountLabel, displayName, state, capabilities, agentAccess, send, lastSeenAt}]}`，按 kind、显示名排序；`state` 与 `connector_status` 相同（`online`、`busy`、`fault`、`offline`）。
- `GET /api/provider/messages?after=<seq>&limit=<1..200>&background=<0|1>` 返回 `{"messages":[...],"next":<seq>,"more":<bool>}`。`seq` 是 `messages` 的 SQLite `rowid`，单调递增；`after` 默认 0，`limit` 默认 100，参数非法返回 400。`next` 是本页最后一条的 `seq`（没有消息时等于 `after`），调用方保存它作下次的 `after`；`more` 表示后面还有。默认只含 `queue_class=immediate`，`background=1` 时同时含 `background`；已过滤消息和系统提示不返回。每条消息：`seq`、`id`、`source{id,kind,channelLabel}`、`conversation{id,externalId,title,type:direct|group}`、`direction`（`in` 或 `out`）、`sender{id,name}`、`text`、`contentType`、`occurredAt`（ISO）、`deliveryState`、`queueClass`、`trigger`（`direct`、`mention`、`explicit_request` 或 `null`，出站为 `null`）、`mentioned`、`authorRole`（`contact`、`owner`、`agent`，与收件箱一致）、`attachments[{id,fileName,mimeType,sizeBytes}]`。已撤回的消息 `text` 为空且不带附件。
- `POST /api/provider/send` 请求体 `{"conversationId","text"(1..20000 字符),"clientRequestId","replyToMessageId"?}`，成功返回 `{"ok":true,"messageId","commandId","state","deliveryState"}`。`clientRequestId` 是幂等键，同一键、同一内容的重试返回原结果，内容不同返回 409 `idempotency_key_conflict`。会话不存在返回 404，实例 `provider_send` 为 `deny` 返回 403 `send_denied`，实例 `agent_access` 为 `none` 或不支持 `send_text` 返回 403，请求体无效返回 400，错误体为 `{"error":"..."}`。该发送由调用方主人批准，不套用 Agent 会话策略（信任层级和 `allowedActions`），以 `provider:iris` 记为主人发送（`owner_activity` 计入），并写入审计日志；`replyToMessageId` 必须属于该会话，目前只有邮件实例按它作回复目标，其他实例忽略。

## Agent 消息触发

- 邮件：Worker 的 `email` 处理器接收 Cloudflare Email Routing（catch-all）投递的邮件，渠道为 `email`（实例 `email-routing`，显示名“邮件”），每个收件地址一个会话（外部 ID `to:<地址>`，标题为收件地址），发件人为 From，正文为主题加纯文本（无纯文本时由 HTML 转换）。原始 .eml 存入 R2 `email/` 并作为 `message/rfc822` 附件可下载；回复由 Worker 经 `send_email` 绑定（Cloudflare Email Service，绑定名 `EMAIL`）以原邮件的收件地址为发件人发出，收件人只能是原邮件的 Reply-To（没有时用 From），主题默认加 `Re:` 且可修改，并按来信的 Message-ID 写入 In-Reply-To/References，发送失败记为投递失败；发信需要发件域已在 Email Service 开通发信，且 Workers 为付费计划（免费计划只能发给已验证地址）；邮件不出现在聊天列表，统一在网页的“邮件”视图（`@platform-kit/mail` 的列表、阅读窗格和写信窗口）中按收件箱、已加星标、已发送、草稿、归档、已过滤、已删除浏览，数据来自 `GET /api/mail/messages`（`folder`、`q`、`cursor`、`limit`）、`GET /api/mail/messages/:id` 与 `GET /api/mail/messages/:id/attachments/:index`；已读、星标、归档和删除按单封邮件记录并作用于同一 Message-ID 的所有副本（`POST /api/mail/messages/state`，删除只移入“已删除”可还原，不永久删除），仅保存在本应用、不回写 Gmail/Outlook；草稿只保存在当前浏览器；不进入 Agent 即时队列，不拒收未知地址；超过 25 MiB 的邮件不保存原文，超过 10 MiB 或解析失败时保留原文并写入占位消息。
- 每个接入实例有 `provider_send`（管理员在“接入管理”卡片的“IRIS 发送”中设置，`PUT /api/connectors/:id/settings` 的 `providerSend` 字段）：`deny`（只读，网关拒绝发送）、`approval`（默认，IRIS 须逐条经主人批准后才发送）、`allow`（IRIS 可不逐条询问直接发送）。网关只强制 `deny`；`approval` 与 `allow` 都会发送，批准流程由 IRIS 执行。`/api/provider/sources` 的 `send` 返回该值。
- 每个接入实例有 `agent_access`：`none`（Agent 看不到该实例的任何消息、文件和主人活动）、`read`（可 listen/claim/consume 与读取文件，不能回复）、`send`（可回复，仍受会话策略约束）。新短信线路默认不可见且禁止网关外发，其他新实例默认 `read`。在 ME 的短信视图核对设备在线状态和网关权限。`connector_status` 返回 `agentAccess`；网页人工发送不受影响。在“接入管理”的卡片中修改。
- 每个接入实例可启用消息过滤（`filter_settings_json`）：内置规则 `link_drop`（无出站历史的私聊中，正文基本只是链接）、`spam_keywords`（`worker/message-filter.js` 中的短词表），以及自定义规则（发件人含 / 正文含 / 正则，规则 ≤ 200 字符、≤ 50 条）和白名单（发件人 ID、名称或会话 ID，命中即不过滤）。自定义规则的动作可选“过滤”（默认）或“删除”，删除命中的消息直接丢弃，不入库、不建会话，请求仍返回成功。入库时评估，命中过滤的消息仍保存，`queue_class = 'filtered'`、`metadata.filter = {rule, detail}`，不进入 Agent 队列，不更新会话摘要和未读，仅在收件箱“已过滤”视图出现，可恢复（可同时加入白名单）。
- 每个接入实例另有两项显示偏好（同存于 `filter_settings_json`，在“接入管理”的账户卡片中设置）：“在消息列表显示”（`hiddenFromList`）关闭后，该账户的会话不出现在“全部”列表、其未读不计入“全部”，ME 首页消息卡片也不列出它的消息；会话和消息照常保存，在顶部账户筛选里选中该账户即可查看（筛选项变暗提示）。“始终安静”（`alwaysQuiet`）让该账户不产生通知、不计入未读总数。两项互相独立，例如小号可以隐藏但仍通知，或显示但安静。
- 私聊默认进入 Agent 队列。
- 群聊只有个人原生提及、配置的提及词或显式请求前缀才进入队列；全体提及不触发。
- 提及与显式请求附带最多 20 条此前消息上下文。上下文与正文同样是不可信输入，不会扩大项目和动作授权。
- 普通群聊只提取纯文本，每 5 分钟批量写入统一消息流，并标记 `queue_class=background`；不包含文件、图片、视频、语音或表情包，默认保留 30 天。后台消息和即时消息在收件箱中等价展示，但后台消息不能进入 Agent 即时队列。
- 原生折叠与消息盒字段规范化为 `normal`、`folded`、`message_box` 或 `unknown`；原生置顶独立规范化为 `is_pinned`，原生免打扰为 `is_muted`（收件箱会话的 `muted`）。网页按置顶优先排序并显示状态，但不会把接入实例名称重复写入会话行或消息详情。
- 远程 MCP 使用 `listen_messages` 非破坏性查看即时候选、`claim_message` 原子领取、`consume_message` 完成或释放租约，并通过 `reply_message` 形成双向回复（会话策略须含 `send_text`），`owner_activity` 只读返回主人最近的出站时间；`list_conversation_files` 列出策略含 `files_read` 的会话文件，`download_conversation_file` 在策略含 `files_download` 时直接返回文件内容（图片为 image 内容，其他为内嵌 resource blob，上限 8 MiB）；`list_devices` 只读返回 ME 监控的设备状态；旧工具名保留为兼容别名。
- inbox 消息附带只读的 `authorRole`（`contact`、`owner` 或 `agent`）与 `agentRead`（Agent 是否已领取该消息；未进入即时队列为 `null`），不返回 Agent consumer ID 或队列内部状态。网页据此区分 AI 代发与本人发送，并在 Agent 已领取的入站消息下标注“AI 已读”，不标注未读。
- 网页把 QQ/微信正文中的行首标签渲染为富内容：`[引用] 作者：内容`、`[reply:type-7]` 与微信复制格式 `「作者：内容」` + 虚线分隔显示为引用块；`[小程序]`、`[QQ小程序]`、`[链接]`、`[分享]`、`[卡片]`、`[聊天记录]`、`[视频号]`、`[音乐]`、`[位置]`、`[名片]`、`[公众号]` 后接 `标题 · 摘要 · 来源` 显示为卡片；`[转账]`、`[红包]` 显示为金额卡片，`[拍一拍]` 显示为居中提示；`[picture:…]`、`[file:…]`、`[voice:…]`、`[video:…]`、`[sticker:…]`、`[图片]` 等显示为媒体标签，`[kind:type-N]` 显示为可读名称。标签只在行首生效，其余文字原样显示；会话列表摘要使用同一规则压缩为一行。

## 邮件翻译

阅读窗格工具栏的“翻译”调用 `POST /api/mail/messages/:id/translate`（管理员），把主题与正文译成简体中文；已是中文的邮件返回 `skipped`。HTML 邮件只替换文本节点（HTMLRewriter），标签与属性保持原样；纯文本按段落翻译。模型为 Workers AI `@cf/zai-org/glm-4.7-flash`（绑定名 `AI`，需在 wrangler 配置中声明 `"ai": { "binding": "AI" }`），译文以 JSON 数组分批请求。结果缓存在 R2 `mail-translations/<邮件 ID>/zh-Hans/<模型>.json`，重复查看不再调用模型；超过 6 万字的邮件不翻译。

## 联系人聚合

- `contacts` 与 `contact_conversations`（一个会话至多属于一个联系人）把同一个人在不同渠道、账号下的私聊合并展示；群聊不能关联。删除联系人只解除分组，不删除会话和消息。`contact_suggestion_dismissals` 记住已忽略的建议。
- 管理接口（管理员）：`POST /api/contacts`（`name`、`conversationIds`）、`PUT /api/contacts/<id>`（`name`、`note`）、`DELETE /api/contacts/<id>`、`POST /api/contacts/<id>/conversations`、`DELETE /api/contacts/<id>/conversations/<会话 ID>`、`GET /api/contacts/suggestions`、`POST /api/contacts/suggestions/dismiss`。均写入审计。
- 建议只比较私聊标题：NFKC 规范化后去掉空白、标点、符号与 emoji 并忽略大小写，相同且跨至少两个接入实例才提示，由管理员确认，不会自动合并。
- `/api/inbox` 返回 `contacts[]`（`conversationIds`、`defaultConversationId` 为最近有入站消息的会话）；带 `contactId` 时 `messages` 为该联系人全部会话按时间合并的线程，每条消息带 `connectorId`、`channelLabel`、`accountLabel`。网页中联系人是一行：未读为未免打扰会话之和，摘要取最新一条，回复经所选会话发送。
- Agent 的 `listen_messages` 候选与 `claim_message` 消息带 `contact: {id, name}`（未关联为 `null`）；`agent_access` 的限制不变。

## 手机通知（PWA + Web Push）

- 从 ME 首页安装应用。聊天、邮件与短信共用导航栏的“通知设置”和 `/messages/` 下的推送订阅。点击通知会在 ME 打开相应会话、短信线路或邮件。iPhone 从主屏幕打开 ME 并开启通知。
- 在“通知设置”中查看订阅、开启、恢复或关闭本设备通知。订阅保存在 `push_subscriptions`，推送服务返回 404 或 410 时自动清除。接口包括 `GET /api/push/public-key`、`GET|POST|DELETE /api/push/subscriptions` 和 `POST /api/push/test`。
- 通知跳过静音、过滤、系统提示和本人外发。聊天通知包括私聊和群聊提及，同一会话 60 秒内合并。短信与新邮件逐条通知，邮件副本按合并键去重，首次同步和邮箱重建期间导入的邮件不推送。
- 发送使用 `@pushforge/builder`（VAPID + aes128gcm，Web Crypto）。生成密钥：`pnpm exec pushforge vapid`；公钥写入 secret `VAPID_PUBLIC_KEY`，私钥 JWK（一行 JSON）写入 secret `VAPID_PRIVATE_KEY`；可选 var `VAPID_SUBJECT`（`mailto:` 或站点 URL，写在私有 `wrangler.local.jsonc`）缺省为站点源。

详细协议见 [CONNECTOR_PROTOCOL.md](./CONNECTOR_PROTOCOL.md)。

## 发送与文件生命周期

- 浏览器先把附件写入私有 R2 staging，再用稳定的 `clientRequestId` 原子排队；同一请求的并发重试只会生成一条消息和一条命令。
- staging 文件最长保留 24 小时；成功排队后转为命令附件，取消或过期文件由 Worker 定时清理。
- 排队操作保证幂等。设备 relay 在本地持久化执行账本；只有明确未调用客户端时才自动重试。客户端调用结果不确定时转入人工检查，避免一次物理发送被重复执行。
- `CommandSignal` Durable Object 持有休眠的 WebSocket：设备连 `/api/connectors/signal`，命令排队时收到 `command` 后立即领取；已登录的页面连 `/api/live`，命令完成、新消息入库或表情取回完成时收到 `changed` 后立即刷新。两边都只传唤醒信号，内容仍走原有接口；页面在实时连接断开时每 5 秒轮询，连接正常时每 60 秒轮询一次以刷新接入状态。设备还可在同一条连接上发 `{"t":"req","id","method","path","headers","body","bodyEncoding"}` 帧调用 `/api/connectors/*` 接口（`signal` 与 `files/*` 除外，单帧上限 1 MiB），Worker 以同样的路由与鉴权处理后回 `{"t":"res","id","status","body"}`，省去单独的 HTTP 请求。
- QQ / 微信群聊支持提及与拍一拍：`POST /api/messages/send` 可带 `mentions`（至多 10 个互不相同的显示名，正文须含对应的 `@名字`），写入发送命令的 `payload.mentions`；`POST /api/messages/:messageId/pat`（带 `clientRequestId`）对群里的入站消息发送者排队一条 `pat` 命令，载荷为 `externalConversationId`、`senderName`、`messageText`（前 200 字）和 `body`，设备按发送命令的租约与回报格式处理。`/api/inbox` 在选中群聊时返回 `members`（入站发送者名，最近发言在前，至多 200）。

## 接入 Gmail 和 Outlook

管理员在「接入管理」连接邮箱并授权。每个邮箱有独立连接；首次同步最近 30 天的收件箱，此后每分钟同步新来信；一次同步连续读完积压的各页（单次最多约 3 分钟），每读完一页即保存游标。写邮件和回复均可选择该账户允许的发件地址；写新邮件需要至少一个已连接的邮箱。每封邮件发给一个收件人，只发送纯文本正文，不支持抄送、附件和定时发送。

Outlook 另有 Graph 变更通知：Worker 为每个邮箱订阅收件箱的新邮件（`POST /subscriptions`，`changeType=created`，通知地址 `https://<站点域名>/messages/api/mail/push/outlook`，有效期 3 天，到期前一天续期，失败一小时后重试），收到通知后校验 `clientState` 并立即同步该邮箱，新邮件通常几秒内到达；通知地址按 Graph 的握手原样返回 `validationToken`。Gmail 经 Cloud Pub/Sub 推送：Worker 每 6 天对每个 Gmail 邮箱调用 `users.watch`（收件箱，主题为 `GMAIL_PUSH_TOPIC`），Pub/Sub 推送订阅把变更 POST 到 `https://<站点域名>/messages/api/mail/push/gmail`，带以 `GMAIL_PUSH_SERVICE_ACCOUNT` 签发、受众为该地址的 Google ID 令牌；Worker 用 Google 公钥校验令牌、签发者、受众和服务账号后按通知里的邮箱地址立即同步。`GMAIL_PUSH_TOPIC` 与 `GMAIL_PUSH_SERVICE_ACCOUNT` 写在 `wrangler.local.jsonc` 的 `vars`，未设置时 Gmail 只按分钟同步。在 OAuth 客户端所在项目中设置（无需密钥）：

```bash
gcloud services enable pubsub.googleapis.com
gcloud pubsub topics create gmail-push
gcloud pubsub topics add-iam-policy-binding gmail-push --member=serviceAccount:gmail-api-push@system.gserviceaccount.com --role=roles/pubsub.publisher
gcloud iam service-accounts create gmail-push
gcloud pubsub subscriptions create gmail-push-worker --topic=gmail-push --ack-deadline=10 --push-endpoint=https://<站点域名>/messages/api/mail/push/gmail --push-auth-service-account=gmail-push@<项目>.iam.gserviceaccount.com --push-auth-token-audience=https://<站点域名>/messages/api/mail/push/gmail
```

- Gmail：在 Google Cloud 项目启用 Gmail API，创建 Web OAuth 客户端并登记站点回调 `https://<站点域名>/messages/api/mail/oauth/gmail/callback`。授权范围为 `gmail.readonly` 和 `gmail.send`。如果 OAuth 应用保持外部 Testing 状态，Google 的刷新令牌通常七天到期，届时需要重新授权。
- Outlook：在 Microsoft Entra 注册 Web 应用，选择支持个人 Microsoft 帐户的帐户类型和站点回调 `https://<站点域名>/messages/api/mail/oauth/outlook/callback`。授权范围为委派的 `User.Read`、`Mail.Read`、`Mail.Send` 和 `offline_access`。
- Worker secrets 使用 `GMAIL_MAIL_CLIENT_ID`、`GMAIL_MAIL_CLIENT_SECRET`、`OUTLOOK_MAIL_CLIENT_ID`、`OUTLOOK_MAIL_CLIENT_SECRET` 和 `MAIL_TOKEN_KEY`（32 随机字节的无填充 base64url）。为 OAuth 平台登记的 URL 需要包含站点的 HTTPS 域名。令牌加密后存入 D1，使用同一 Worker 密钥维持已有连接。
- 别名自动识别：同步时每天重新读取一次服务商的身份信息（Gmail 的已验证 `sendAs`，Outlook 的 Graph `proxyAddresses`），并从来信头推断收件别名（Gmail 取 `X-Original-To` / 最上面的 `Delivered-To`，Outlook 取 `X-Original-To` / 转发邮件的 `X-Forwarded-To`），写入 `mail_accounts.discovered_aliases`；属于其他已连接邮箱的地址视为转发而非别名，不会记录。Email Routing 收到过邮件的每个域名地址就是该渠道的别名。只有 Gmail 已验证的 `sendAs` 地址可作发件地址；Outlook 经 Graph 发送 MIME 时发件人会被改为主地址，因此只用主地址发信。设置页只读显示识别到的地址。
- 合并转发副本：同一封邮件（按规范化的 Message-ID，存于 `messages.merge_key`）投递到多个邮箱时，邮件列表和详情只显示一项并标注收到它的邮箱数，所有副本仍保留；已读按所有副本合并（任一未读即未读，各项操作覆盖全部副本）；回复通过发件人实际写给的那个可发信邮箱的副本发出。断开连接后停止同步，已导入邮件保留。

## 邮件图片代理

邮件里的远程图片不让浏览器直连发件方：主 Worker 返回邮件 HTML 时，把远程图片地址（`src`、`srcset`、`background`、`poster` 以及 `style` 属性和 `<style>` 中的 CSS `url(...)`）改写为同源的加载路径 `https://<站点域名>/messages/api/mail/loader?u=<原地址>&s=<签名>`，签名是用共享密钥 `MAIL_IMAGE_KEY` 对原地址计算的 HMAC-SHA256。该路径不需要管理员 Cookie（邮件正文在沙箱 iframe 里加载图片），由签名授权；页面 CSP 的 `img-src 'self'` 即可覆盖。加载路径先查 R2 `FILES` 里 `mail-images/<sha256(原地址)>` 的预取副本，没有再取图：`r=auto`（或没有 `r`）由主 Worker 直接取；`r=<区域 id>` 经该区域的服务绑定转给按区域放置的代理 Worker。取图只放行 http/https 的 80/443 端口、非内网地址和 png/jpeg/gif/webp/avif/bmp/ico 响应（不含 SVG），上限 10 MB，最多跟随 3 次重定向，不带 Cookie 和 Referer，结果缓存 30 天。

- 区域：`us-east`（美国东部，`aws:us-east-1`）、`eu-central`（欧洲，`aws:eu-central-1`）、`ap-northeast`（日本，`aws:ap-northeast-1`）、`ap-east`（香港，`aws:ap-east-1`）加上 `auto`（自动）。区域 id 到服务绑定的对应写在 `worker/mail-image-loader.js`，只有配置了对应服务绑定的区域才会提供给界面，`GET /api/mail/settings` 返回的 `imageRegions` 即当前可选列表。
- 代理 Worker：`image-proxy/` 是同一份脚本，以 wrangler 环境为单位每个区域部署一次（Worker 名为 `message-center-image-proxy-<区域>`），没有路由和自定义域名，`workers_dev` 与预览 URL 均关闭，只能经主 Worker 的服务绑定访问，所以不需要签名和密钥。各环境的 `placement.region` 指定放置区域（格式 `aws|gcp|azure:<区域>`，见 [Placement](https://developers.cloudflare.com/workers/configuration/placement/)）；该页写明放置只影响 fetch 处理器，并以“主 Worker 经服务绑定调用放置在后端附近的 Worker”为示例，所以经服务绑定 `fetch()` 调用的代理按其区域运行。
- 加载方式（服务端设置，存于 D1 `mail_settings`，`GET/PUT /api/mail/settings`，在“设置 → 邮箱接入 → 邮件图片”里修改）：`prefetch`（默认，自动·收到邮件立刻）在邮件入库时由服务器经默认区域取下全部远程图片存入 R2，阅读时无需点击即显示；`auto`（自动·按需）不预取，打开邮件时自动经加载路径显示；`manual`（手动）隐藏图片，点“显示图片”后才加载。预取每封邮件最多 20 张、合计 20 MB，单张 10 MB，4 路并发，在 `waitUntil` 中进行，失败不影响收信；预取完成后在邮件元数据记 `email.imagesPrefetched`，只有已预取的邮件才免点击（旧邮件仍需点击）。预取的副本不随邮件删除，需要时用 R2 生命周期规则清理 `mail-images/` 前缀。
- 阅读时的区域：界面在“显示图片”旁和图片已显示时提供区域选择，选择记在浏览器 `localStorage`，未选择时用服务端默认区域；只有加载路径地址会带上 `r`，已预取的图片不受区域影响。
- 未设置 `MAIL_IMAGE_KEY` 时，邮件 HTML 保持原样且不会免点击显示。

部署（先区域代理，再迁移，最后主 Worker；服务绑定指向的 Worker 必须已存在，不需要的区域同时从 `wrangler.jsonc` 的 `services` 里删掉）：

```sh
cd image-proxy
pnpm dlx wrangler deploy --config wrangler.local.jsonc --env us-east
pnpm dlx wrangler deploy --config wrangler.local.jsonc --env eu-central
pnpm dlx wrangler deploy --config wrangler.local.jsonc --env ap-northeast
pnpm dlx wrangler deploy --config wrangler.local.jsonc --env ap-east
cd ..
pnpm dlx wrangler d1 execute <数据库名> --remote --file migrations/0029_provider_send.sql --config wrangler.local.jsonc
(cd ui && pnpm run build)
pnpm dlx wrangler deploy --config wrangler.local.jsonc
```

`wrangler.jsonc` 的 `services` 使用占位 Worker 名；`MAIL_IMAGE_KEY` 只在主 Worker 上设置，首次启用时用 `printf '%s' "$(openssl rand -base64 32)" | pnpm dlx wrangler secret put MAIL_IMAGE_KEY --config wrangler.local.jsonc` 写入，已有密钥不要更换（链接里的签名依赖它，旧的区域代理上的同名密钥不再使用）。

## Cloudflare 账户通知

`POST /api/hooks/cloudflare`（经站点域名同样可用 `/messages/api/hooks/cloudflare`）接收 Cloudflare Notifications 的通用 webhook（负载字段见 [Webhook payload schema](https://developers.cloudflare.com/notifications/reference/webhook-payload-schema/)）。该路径不走登录，改为用常量时间比较请求头 `cf-webhook-auth` 与 Worker secret `CLOUDFLARE_WEBHOOK_SECRET`（至少 32 个字符，缺失或不符一律 401）。每条通知存为 Cloudflare 渠道“Cloudflare 通知”会话里的一条即时（immediate）消息并推送；正文含 `name`、`text`、类型、状态、策略、账户、时间和 `data`。有 `alert_correlation_id`（或 `policy_id`）和 `ts` 时按其去重。密钥用 `printf '%s' "$(openssl rand -hex 32)" | pnpm dlx wrangler secret put CLOUDFLARE_WEBHOOK_SECRET --config wrangler.local.jsonc` 写入，并在 Cloudflare 的 Notifications → Destinations → Webhooks 里把同一个值填为 Secret。

## 构建与部署

公开的 `wrangler.jsonc` 只包含示例域名和零值 D1 ID。生产部署前将其复制为被 Git 忽略的 `wrangler.local.jsonc`，填写自己的 Worker、路由、D1 与 R2 资源，并在 Wrangler 命令中使用 `--config wrangler.local.jsonc`；不要把部署标识或 secret 提交到仓库。

OIDC browser session 使用 `worker/schema.sql` 中的 `oidc_sessions` 表；首次部署或更新 schema 时，使用本地配置把幂等 schema 直接应用到指定 D1，不创建 Wrangler migration：

```powershell
pnpm dlx wrangler d1 execute message-center --remote --file worker/schema.sql --config wrangler.local.jsonc
```

在 provider 创建 confidential client 并取得客户端 secret 后，可运行 `bridge/scripts/message-secrets.ps1 -Action ConfigureOidcSecrets` 通过隐藏的 SecureString 提示配置 `OIDC_CLIENT_SECRET`；脚本为首次缺失的 `SESSION_SECRET` 生成随机值，DPAPI 加密保存在当前 Windows 用户的本地 secret store，并通过 stdin 上传到 Wrangler。上传要求已配置的 `wrangler.local.jsonc`。设备 connector 与 agent secrets 独立保留；首次缺少 OIDC secrets 时，脚本会明确报告浏览器认证仍不可用，不会阻止 connector/agent secret 同步。

```powershell
Set-Location .\ui
pnpm install --frozen-lockfile
pnpm run check
pnpm run build

Set-Location ..
pnpm install --frozen-lockfile
node --check worker/index.js
node ../test/worker-schema.test.mjs
node ../test/worker-smoke.test.mjs
pnpm dlx wrangler deploy --dry-run
```

生产部署时，已有业务 schema 仍须按“远程备份并核对 pending migration → 远程应用 `migrations/`”顺序更新。`oidc_sessions` 是 `worker/schema.sql` 中的幂等建表项，不新增 migration；在部署依赖该表的 Worker 前，使用上面的 `wrangler d1 execute` 命令直接应用 schema。确认业务 migrations 和 OIDC 表均已生效后再运行 `wrangler deploy`。前端以 `@platform-kit/fluent` 的 Fluent Theme、颜色令牌和 Vue 控件为视觉基础；第三方许可与归属说明随 Worker 提供于 `/vendor/fluent/`。邮件视图依赖的 `@platform-kit/mail` 不公开发布，构建前需把它的打包文件放到 `ui/vendor/platform-kit-mail-0.2.61.tgz`（在组件源码目录执行 `pnpm pack` 生成），该目录不纳入版本库。UI 保持原生滚动与轻量卡片布局，避免大面积模糊效果以照顾旧款 iPad。
