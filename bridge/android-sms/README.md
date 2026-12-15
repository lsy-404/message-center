# Android 双卡短信

应用从 Android 14 起支持短信收发。每张卡使用独立的消息中心连接，按卡槽与订阅 ID 共同确认线路。启用后可在应用内或服务通知上停止同步。应用只接收系统新短信广播，不申请读取短信库的权限。短信内容经 HTTPS 传给所配对的消息中心。断网时暂存在本机私有队列，服务器确认后清除。应用保留不含正文的发送账本。

## 构建与绑定

1. 使用 JDK 17、Gradle 8.14.3 和 Android SDK 36。在当前目录执行 `gradle assembleRelease lintRelease`，使用保管在仓库外的发布密钥签名，安装到已授权手机。
2. 各连接使用以 `sms-` 开头的唯一 ID 和独立的 32 字节随机令牌（不带填充的 base64url）。把 ID 到令牌的 JSON 映射放在 Worker 的 `SMS_CONNECTOR_TOKENS` 密钥中，保留现有短信线路。密钥、配对文件和签名材料只存于私有目录。
3. 使用一行 JSON 作为本地配对文件。`base` 是消息中心的 HTTPS 根地址，路径为 `/messages`。`lines` 为一到两项，每项含 `id`、`token`、表示设备和卡槽的 `label`、以 `+` 开头并包含国家码的 `phoneNumber`、从 0 开始的 `slot` 和手机上的整型 `subId`。每个卡槽使用各自的号码，注册时将号码作为 `accountLabel`、设备和卡槽名作为 `displayName`。请勿将配对文件放入命令行或剪贴板。
4. 在手机打开「me 短信」，授予电话状态与接收短信权限。按需允许发送短信与服务通知，关闭任一项时仍可收件。点「通过 USB 配对」，在 60 秒内用 `adb forward tcp:0 localabstract:me_sms_setup_v1` 转发到手机，向返回的本机端口写入配对文件和一个换行符。手机仅在配对期间接受 Android 调试服务的连接。立即用 `adb forward --remove tcp:<端口>` 移除转发。
5. 在手机核对目标和卡槽后确认启用。在消息中心的短信页检查每条线路的状态。日常同步只依赖手机联网，无需保留 USB。

## 收件检查

各卡分别显示最近收件、待上传数量、网关确认和最近连接。最近收件表示系统广播已进入本机队列，网关确认表示服务器已接受该条上报，包括去重后的重复上报。连接时间也会在空闲时更新。时间从应用开始记录相应事件时算起。

- 系统信息中已有新短信，最近收件未更新时，检查收件权限、卡槽匹配和应用内收件异常提示。
- 待上传数量增加时，按所在卡的提示检查网络或配对状态。恢复连接后会重试，请保留应用数据。
- 已获网关确认时，在 ME 的短信视图按对应号码筛选。

## 发信与恢复

具备发送权限时，注册会按订阅确认系统短信服务能响应，并检查文本分段。此检查不读取短信内容，不调用发送接口。手机开机、应用覆盖升级或打开应用时，已启用的服务会重新连接，已停止的服务保持停止。

新建短信需要选择发送卡和单个数字号码。运营商可对发送、长短信分段及漫游计费。手机通过每段短信的发送结果确认系统是否接受，不能证明对方收到。若发送部分成功或回执丢失，请在手机核对，服务不会自动重发。更换卡后原绑定停止发送，请重新配对。检测不到接收线路的短信只在手机保留。

协议见 [连接器协议](../../cloudflare-worker/CONNECTOR_PROTOCOL.md)。Android 端按 [系统短信广播](https://developer.android.com/reference/android/provider/Telephony.Sms.Intents)、[按订阅发送](https://developer.android.com/reference/android/telephony/SmsManager) 与 [跨设备消息服务](https://developer.android.com/develop/background-work/services/fgs/service-types) 的约定运行。
