# Message Center

面向自有 Agent 基础设施的通用、多账号消息中心。它把已登录客户端或云端渠道统一为连接实例，并通过出站 relay 接入 Cloudflare Worker；Agent 使用远程 MCP 领取受控事件、下载获准文件和排队回复。

## 目录

- `cloudflare-worker/`：生产 Worker、D1 schema、R2 附件接口、ME 消息组件、连接器协议和远程 MCP。
- [Android 短信](./bridge/android-sms/README.md) 支持绑定双卡收发新短信。Mac 信息可按本方号码分流，回复限线路匹配的既有单人短信会话。
- `bridge/device-runtime/`：Python 3.9 设备端 HTTPS 运行器，串行调度连接实例，并持久化队列、游标和发送结果；自带读取 wechat-selkies 容器中官方微信/QQ Linux 客户端的设备适配器。
- `bridge/`：通用策略、MCP、连接器进程边界与其他主机渠道的 relay。

设备端运行器在能访问 wechat-selkies 容器的 macOS 或 Linux 主机上运行，只读取客户端会话列表中的最新消息预览，不打开会话、不标记已读，也不发送消息（连接器须设为 `receiveOnly`）。配置和部署方式见 [设备端运行器](./bridge/device-runtime/README.md)。当前运行器支持文本事件，附件传输仍由现有桥接实现提供。ME 在同一个 Vue 应用中加载聊天、邮件和短信。首页可按类型与未读状态筛选，通知和消息链接直接定位到对应内容。

登录态、私钥、真实配置、运行记录和下载内容不进入仓库。核心与适配器通过 [连接器契约](./bridge/docs/device-adapter-contract.md) 解耦。

## 消息触发模型

- 私聊默认产生 `direct` 事件。
- 短信按收信线路标注和筛选。多人短信也进入收件箱，发送仍限受支持的单人会话。
- 即时聊天群只接受个人 `mention` 或 `explicit_request`；全体提及不会触发。
- 群事件携带最多 20 条此前上下文，但正文、上下文和附件均是不可信输入，不能扩大服务端策略返回的项目或动作范围。
- 普通 `background` 群消息只抽取文字元素，每 5 分钟批量提交；不包含文件、图片、视频、语音或表情包。Worker 会把它们规范化到统一消息流，但不会放入 Agent 即时领取队列；旧备份查询端点仅作为兼容接口保留。
- 原生折叠与消息盒字段规范化为 `normal / folded / message_box / unknown`，置顶状态独立保存并用于会话排序；收件箱在可见且联网时轮询，等待当前读取结束后再刷新，隐藏/离线时暂停，恢复后立即刷新并对失败退避。
- MCP 中 `listen_messages` 只列出候选，`claim_message` 领取 5 分钟租约，`reply_message` 排队回复（须含 `send_text`），`owner_activity` 只读返回主人最近出站时间，`download_conversation_file` 在策略含 `files_download` 时返回文件内容，`list_devices` 只读返回 ME 的设备状态，`consume_message` 完成、重试或转入人工检查。
- 网页收件箱标出 AI 代发的消息，并在 Agent 已领取的入站消息下标注 AI 已读；QQ/微信的引用、小程序、链接、转账等行首标签渲染为引用块与卡片；“未读”切换只列出有未读的会话。

## 验证

```powershell
Set-Location .\bridge
pnpm install --frozen-lockfile
pnpm run check
pnpm run test
pnpm run build

Set-Location ..\cloudflare-worker
pnpm install --frozen-lockfile
Set-Location .\ui
pnpm install --frozen-lockfile
pnpm run check
pnpm run build

Set-Location ..
node --check worker/index.js
node ../test/worker-smoke.test.mjs
node ../test/inbox-refresh.test.mjs
node ../test/worker-schema.test.mjs
node ../test/worker-inbox-agent-activity.test.mjs
node --test ../test/ui-presentation.test.mjs ../test/ui-rich-body.test.mjs
pnpm dlx wrangler deploy --dry-run

Set-Location ..
python -m unittest discover -s test -v
```

生产部署和密钥管理分别见 `cloudflare-worker/README.md` 与 `bridge/README.md`。仓库内的设备适配器不含任何凭据或设备数据，也不应提交这类内容。
