# Device runtime

This Python 3.9 standard-library relay connects a device adapter directly to the Message Center Worker over HTTPS and WebSocket. It runs on any macOS or Linux machine that hosts, or can reach over HTTP, a `wechat-selkies` container; no desktop session, USB connection, or jailbroken device is involved. The device adapter shipped here, `selkies_adapter.py`, reads the official WeChat and QQ Linux desktop clients running in that container.

## Configuration

Store a UTF-8 JSON configuration at a private local path with mode `0600`. Relative adapter, database, and media paths resolve from the configuration file directory. If omitted, `mediaDirectory` defaults to `<database>.media`; the runtime creates it with mode `0700`.

```json
{
  "serviceUrl": "https://messages.example.invalid",
  "database": "./message-center.sqlite3",
  "adapter": "./selkies_adapter.py",
  "mediaDirectory": "./message-center-media",
  "connectors": [
    {"id":"wechat-wxid_example","token":"injected-token-a",
     "kind":"wechat","accountLabel":"Account A","displayName":"WeChat A","profile":"wechat-a",
     "nativeDesktop":"DESKTOP_WECHAT_A"},
    {"id":"qq-10001","token":"injected-token-b",
     "kind":"qq","accountLabel":"Account A","displayName":"QQ A","profile":"qq-a",
     "nativeDesktop":"DESKTOP_QQ_A"}
  ],
  "outboxMaxBytes": 134217728,
  "pageLimit": 100
}
```

Use a real HTTPS origin and keep each bearer token private; the sample values are placeholders. The relay rejects redirects so credentials cannot be forwarded to another host. One process owns all configured connector identities and serializes polling and adapter calls across them. Run with `python3 device_runtime.py /path/to/private-config.json`. The supported drivers are `qq` and `wechat`.

A connector's `id` is its `kind`, a hyphen and the account it reads: the QQ number (`qq-10001`) or the WeChat ID (`wechat-wxid_…`). The adapter reads the signed-in account from the client's own data directory in the container on every scan, send and fetch (QQ: the newest `.<number>` marker in `/config/.config/QQ/global/nt_data/Login`; WeChat: the newest entry in `/config/xwechat_files/all_users/login`) and refuses with `account_mismatch` when it differs, so a client signed in to another account is never read or sent from under this connector. A connector set up before its client was ever signed in has no account to name yet; give it its real id once the client is signed in.

`receiveOnly` is optional. When `true` the connector registers only `receive_text` and `receive_images` and the runtime does not poll for commands; otherwise it also registers `send_text`, `send_files` and `send_images` and runs approved sends through the adapter. For a send with files, the runtime first downloads each file from the Worker (`GET /api/files/<id>` with the connector token) into `<mediaDirectory>/outgoing`, checks its size and SHA-256, passes the local path to the adapter, and removes the copy afterwards. A failed download is retried without anything having been sent.

`nativeDesktop` is optional: the name of the Worker's VPC service binding that reaches this connector's `wechat-selkies` desktop (`^[A-Z][A-Z0-9_]{0,63}$`). The runtime validates it when it loads the configuration and sends it in `POST /api/connectors/register`. The Worker serves the desktop at `/native/<connector id>/` behind the administrator sign-in, reaching the container privately through Cloudflare Tunnel and Workers VPC, so the desktop needs no public hostname. See the Worker README for the binding and the `NATIVE_DESKTOPS` secret.

## Device adapter

`selkies_adapter.py` implements the process contract below and reads its own configuration, `selkies_adapter.json`, from the directory it lives in. The file must have mode `0600` and map each profile name to one container:

```json
{
  "docker": "/opt/homebrew/bin/docker",
  "profiles": {
    "wechat-a": {
      "desktopUrl": "http://127.0.0.1:13000",
      "container": "selkies-wechat-a",
      "tokenFile": "~/.local/share/wechat-selkies/wechat-a/master-token",
      "readFolders": false,
      "outgoingDirectory": "~/.local/share/wechat-selkies/wechat-a/config/message-center-outgoing",
      "containerOutgoingDirectory": "/config/message-center-outgoing"
    },
    "qq-a": {
      "desktopUrl": "http://127.0.0.1:13001",
      "container": "selkies-qq-a",
      "tokenFile": "~/.local/share/wechat-selkies/qq-a/master-token",
      "outgoingDirectory": "~/.local/share/wechat-selkies/qq-a/config/message-center-outgoing",
      "containerOutgoingDirectory": "/config/message-center-outgoing"
    }
  }
}
```

The adapter reads windows, accessibility trees and screenshots through Pelorus at `desktopUrl`, and sends clicks, keys and text with `xdotool` inside `container` through `docker exec`, using the absolute `docker` path (launchd gives the runtime a minimal `PATH`): Pelorus pauses about a second after every action it performs, while `docker exec xdotool` takes about 0.1 second, and `xdotool type` enters CJK text and 「」 as they are.

The pointer moves the way a hand moves it. Clicks, scrolls and hovers go through `mc-input`, an executor the image adds (see below): it reads the pointer position, draws a path with [ghost-cursor](https://github.com/Xetera/ghost-cursor) — a Bézier curve whose number of steps follows Fitts's law, ending at a random point inside the target away from its edges, overshooting then correcting on moves longer than 500 px — and replays it with one `xdotool` call, one step every 4–8 ms, pressing and releasing the button 60–120 ms apart and sending wheel notches 10–30 ms apart. One action is one `docker exec`; a move across the screen takes about half a second. A window is brought forward by clicking an empty patch of its title strip, only when it is not already focused.

`outgoingDirectory` is a folder inside the container's mounted config volume and `containerOutgoingDirectory` is the same folder as the container sees it; files to send are copied there under their own names (recipients see them) and removed after a day. Without both, sends with files are refused before anything is sent. `tokenFile` holds the container's Selkies master token (`SELKIES_MASTER_TOKEN`), which the adapter sends as `Authorization: Bearer`; it stays outside the repository. The runtime starts the adapter directly, so keep it executable (`chmod 755 selkies_adapter.py`). Run one container per client account (`AUTO_START_WECHAT` / `AUTO_START_QQ` pick the client), so each desktop has one client to restore, maximize and read, and a second account is one more container. A container costs about 0.3 GB for the desktop and streaming stack (with audio, printing and the TURN server turned off as below) plus 0.4–1 GB for its client, which grows the longer it runs. The adapter keeps each profile's chat names and recent sends, and nothing else, in `selkies_adapter.<profile>.state.json` beside itself (mode `0600`), so two accounts in the same group do not take each other's messages for their own.

### Container requirements

The adapter reads the desktop through the container's accessibility API. WeChat exposes it by default. QQ exposes its chat list only when started with `--force-renderer-accessibility`. `/usr/bin/qq` in the stock image is a symlink to `/opt/QQ/qq`, so bind-mounting a wrapper over it would overwrite the real binary.

The container runs in Selkies secure mode: a master token protects every API and stream for the adapter, and a controller session token, which the Worker adds to every request it forwards, serves the web UI's native view.

The image is built from [`container/Dockerfile`](container/Dockerfile): upstream `ghcr.io/nickrunning/wechat-selkies:latest`, followed on every build with `--pull`, plus our own layer. The layer replaces `/usr/bin/qq` with the accessibility wrapper; lets `SELKIES_ENABLE_BASIC_AUTH` turn off the basic auth the stock start script forces on (the build fails if that line of the upstream script changes); drops the audio services, which nothing here uses; and installs `sqlcipher` (for `qq_store.py`, below), `xdotool` and the `mc-input` executor (`container/mc-input.mjs`, Node with ghost-cursor pinned by `container/pnpm-lock.yaml`): `mc-input move X Y W H`, `mc-input click X Y W H [left|right]` and `mc-input scroll X Y up|down N` on `DISPLAY :20`, exiting 2 on bad arguments and 1 when `xdotool` fails.

[`container/run-container.sh`](container/run-container.sh) `<instance> <port> <wechat|qq>` rebuilds the image and recreates `selkies-<instance>` with the settings below, only when the image or the settings changed: the container carries a `mc.settings` label with a checksum of the image id, the script and the instance's files, and a running container with the same label is left as it is. A container being replaced gets 60 seconds to stop (`docker stop --time 60`, and `--stop-timeout 60` for host shutdowns), so the clients exit cleanly and keep their sessions. Adapter changes never need a new container. `DESKTOP_ROOT` (default `~/.local/share/wechat-selkies`) holds the shared `password` and `frame-ancestors` files and one folder per instance with its config volume, tokens and machine identity.

Generate two random tokens (for example `openssl rand -hex 32`), keep them in mode-`0600` files, and write the session token into a tokens file inside the container's config volume, also mode `0600`: `{"<session-token>": {"role": "controller", "mk_control": true}}`. The same session token goes into the Worker's `NATIVE_DESKTOPS` secret. Then run the container with:

- `SELKIES_ENABLE_BASIC_AUTH=false`, `SELKIES_MASTER_TOKEN=<master-token>`, `SELKIES_TOKENS_FILE=/config/selkies-tokens.json`
- `SELKIES_FRAME_ANCESTORS=<Message Center origin>` so only Message Center can frame the desktop
- `--cap-add SYS_PTRACE`: lets `qq_store.py` read the QQ client's memory for its database key (the kernel's Yama setting allows reading another process's memory only with this capability)
- `SELKIES_MANUAL_RESOLUTION="true|locked"`, `SELKIES_MANUAL_WIDTH=1280`, `SELKIES_MANUAL_HEIGHT=720`: the desktop stays 1280×720 whether or not a viewer is connected and whatever the viewer's window size, so client windows and the coordinates the adapter reads never shift under a resize
- `SELKIES_AUDIO_ENABLED=false`, `SELKIES_PRINTING_ENABLED=false` and `SELKIES_ENABLE_DUAL_MODE=false`: the native view streams over WebSockets, so the TURN server, the print queue and audio capture are not started
- the published port bound to `127.0.0.1` only; the Worker reaches it through a Cloudflare Tunnel (`cloudflared` on the same machine, QUIC transport) and a Workers VPC HTTP service pointing at `127.0.0.1:<port>`
- `AUTO_START_WECHAT` / `AUTO_START_QQ` set to `true` for the one client this container runs, and a non-empty `PASSWORD` (the start script still requires one)
- one machine identity per instance that survives restarts and recreation: `--hostname`, `--mac-address` (a Realtek OUI), and a `machine-id` and DMI `product_uuid` bind-mounted read-only over `/etc/machine-id`, `/var/lib/dbus/machine-id` and `/sys/devices/virtual/dmi/id/product_uuid`. The stock image ships one machine-id for every container and Docker gives each new container a random MAC, so without these a recreated container looks like a new device to QQ and WeChat. `run-container.sh` generates them once per instance

Sign each client in once in Message Center's native view. Tick QQ's 自动登录 so it signs in again after a restart; WeChat asks for a confirmation on the phone after each container restart.

### What is read

- Each scan reads the chat-list last-message previews. It never opens a chat, so nothing is marked read.
- A scan first compares the list as it stands with the last full scan, without scrolling or taking a screenshot. When every row's preview and mute state are as last seen, no unread count grew and the folder row is unchanged, it reports nothing; otherwise, and at least every five minutes, it runs the full scan described here. QQ pins are therefore refreshed on full scans only.
- A chat is reported when it is new, its preview changed, or its unread count grew; the first scan therefore reports each chat's current preview once. On WeChat the preview is the message.
- A group chat is recognised by the `sender: ` or `sender：` prefix of its preview and remembered afterwards. A preview with the `[有人@我]` marker is a `mention` trigger; other group messages are `background`.
- Aggregate rows such as 公众号, 折叠的聊天, and 群助手 are not conversations and are not reported themselves.
- Each chat's 免打扰 (muted) and pinned state is synchronized with its conversation profile. WeChat names pinned rows 已置顶. QQ does not expose pinning in its accessibility tree, so the adapter scrolls the QQ list to the top, moves the pointer onto the title bar (a hovered row is drawn highlighted) and samples each row's background in a screenshot: a row whose colour differs from the most common row colour is pinned. The open chat is highlighted either way; it counts as pinned when it sits above an unpinned chat with a newer message, and otherwise keeps its last known state.
- Chat pictures are sent with the conversation profile at most once a week per chat. A scan that would otherwise report nothing still runs while a visible chat lacks a picture.
  - QQ: the group's or contact's public profile picture from QQ's own avatar service (`p.qlogo.cn/gh/<group>/<group>/100`, `q.qlogo.cn/headimg_dl?dst_uin=<number>&spec=100`), with the group or contact number read from the client's database (below).
  - WeChat: cut from one screenshot of the list, for rows on screen with no unread badge (WeChat draws the badge over the picture). Every row draws its picture at the same place, so the place is learned from the rows whose picture stands out from the row background (the first run of inked columns at the row's left end, if it is square) and used for every row, so a picture with a light background is cut whole.
- QQ messages come from the client's own database, read through `qq_store.py` as described under Fetching media. For each chat the list shows as changed, the adapter reads the messages after that chat's cursor (the time of the last message read and the ids at that time, kept in the source cursor), oldest first. Each is reported with its own id (`<conversation>:m<message id>`), time, sender name and `senderId` (`qq-<QQ number>`), its full text as the client shows it, and a quoted reply (`reply.sourceText`). Faces become `[名字]`, pictures `[图片]` or `[动画表情]`, files `[文件] name`, and voice, video, cards, red packets, forwarded chats and calls a bracketed label. A message that @-mentions the owner is a `mention` trigger. Grey notices (joins, recalls, pats, admin changes) are rendered from the notice's own parts and sent as system messages. A chat read for the first time reports only its newest message. At most `limit` messages go out per scan; a chat whose messages did not all fit is read again by the next scan. Senders' profile pictures come from the same avatar service, at most once a week per sender, as `senderAvatars`. Every known chat's unread count is read from the same database (the newest message's sequence number minus the last one read there, from `msg_unread_info_table`), so a chat read on another device, folded chats included, shows as read; a change in it makes the scan run in full. Chat and sender names lose the inline markup some QQ names carry. When the database cannot be read the scan falls back to the previews below.
- When the 群助手 / 折叠的聊天 row itself is pinned it cannot move, so the adapter opens it as described below even without `readFolders`; chats pinned inside 群助手 are recognised the same way.
- With `readFolders: true` the adapter also opens 群助手 (QQ) or 折叠的聊天 (WeChat) when that row changes, or every 10 minutes, reads the chats on screen inside it with placement `folded`, and returns to the main list. Opening the folder means clicking its row in a list that reorders whenever a message arrives; the adapter clicks only after two reads 400 ms apart agree on the row and every row above it, but a message landing in between can still turn the click into opening the chat that moved into place, which marks it read. Pinning 群助手 in QQ keeps the row in place. The option is off by default.
- Only rows on screen are visible to the accessibility tree, so the adapter restores and maximizes the client window before reading. A client hidden to the panel tray is shown again from its tray button, also when only a QQ chat opened in a window of its own is left on screen; such chat windows are closed, since they float over the main window and take its clicks. The adapter never presses Escape, which hides both clients to the tray.
- A client that started before the network was up (as after the host restarts) stays on its login page. When no chat list is found, the adapter looks at the client's windows. A saved account's one-press login button (QQ 登录, WeChat 进入微信) is pressed and the scan reports `client_signing_in`. A page that says the network is down (网络连接已断开) makes the adapter restart the client inside the running container and report `client_restarting`; the container itself is never stopped. The restart stops the client's processes with SIGTERM (SIGKILL after 10 seconds) and starts it again the way the desktop's start script does, as the desktop user and with the replaced process's environment, at most once per ten minutes per client. A restarted client signs in with its saved session; a client that needs a QR scan or a phone confirmation still reports `client_signed_out`.
- Failures such as `client_not_running`, `client_signed_out`, `account_mismatch`, `desktop_unreachable`, and `desktop_auth_refused` return `{"ok":false,"sourceReadStatus":"failed","error":code}`; the runtime marks the source failed and backs off.

## Adapter process contract

The relay invokes the configured executable directly, without a shell. Each invocation gets one UTF-8 JSON request on stdin and must write exactly one UTF-8 JSON object to stdout. Diagnostics belong on stderr. Requests are bounded by a timeout.

Every `scan` response must include `sourceReadStatus` as `complete` or `failed`; the former `sourceReadOk` field and any other value are rejected. `complete` must use `ok: true` and may still report `health: degraded`. `failed` must use `ok: false` and follows the source failure path without committing scan progress. Only validated messages and the candidate cursor are committed.

Scan requests also include a connector-specific `mediaDirectory` and `maxMediaBytes`, the remaining connector outbox byte budget for staged images. An adapter may return at most 20 image attachments per message with `{externalId,fileName,mimeType,sizeBytes,sha256,stagingKey}` after atomically writing each completed file under that directory. A staging key is a single filename matching `^[A-Za-z0-9][A-Za-z0-9._-]{0,179}$`; it cannot contain a path. The runtime checks the file type, size, and SHA-256 with 64 KiB reads, then streams uploads in 64 KiB chunks. It counts image bytes in the durable outbox ceiling and commits source cursor and event metadata together. `stagingKey` stays local and is removed from cloud metadata. A lost upload or ingest response is retried with the same external attachment ID. The Worker binds an attachment ID to one message, and the same sticker arrives in many messages, so the Selkies adapter makes each ID unique per staged file (`fetch-<profile>-<sha256>-<nonce>`). Repeated events with the same external ID and body may add uploaded attachments; conflicting metadata or content is rejected. Routine inbound `group` + `background` messages (`isSelf` absent or false), including image messages, use the Worker's isolated group-text-backups endpoint and remain outside `agent_queue`; image-only events use body `[图片]`. Self-authored background group messages use normal event ingestion. QQ's and WeChat's grey notices (someone joined, left or was removed, a recall, a pat such as `我拍了拍 "name" 说`, a name, admin or mute change), which the chat list shows as the last message with no sender, are sent with `presentation: "system"` and `isSelf: false` through normal event ingestion, which shows them as notices rather than chat and keeps them out of the agent queue. `history` remains false in routine scans.

A scan may also return `conversationProfiles`, with at most 20 entries. Each entry contains `conversationExternalId` and `displayName`, plus optional type, placement, pin, unread count, preview and ISO timestamp fields. The runtime synchronizes these through the existing conversation profile API before committing the scan cursor. A failed update leaves the cursor unchanged.

Every request also carries `account`, the account named by the connector id, which the adapter compares with the signed-in account.

`send` request: `{"op":"send","profile":"profile-a","account":"10001","commandId":"...","idempotencyKey":"...","conversationExternalId":"...","body":"...","attachments":[]}`. Response success is `{"ok":true,"receipt":"..."}` with a nonempty receipt. A retryable failure must explicitly mean the operation was not dispatched: `{"ok":false,"retryable":true,"dispatched":false,"error":"short_code"}`. A definite pre-dispatch refusal is `{"ok":false,"dispatched":false,"error":"short_code"}`. Ambiguous or dispatched-without-receipt outcomes are uncertain. A process restart after the operation begins is treated as uncertain and is never automatically sent again. `selkies_adapter.py` sends text and up to 20 files to a chat a scan has seen; attachments are `{fileName, mimeType, localPath}` entries:

- It opens the chat: WeChat by scrolling the chat list (or 折叠的聊天) to the row and clicking it once two reads agree, QQ through the search box, whose results do not reorder. Results are matched to the chat's name ignoring spaces, which QQ drops between highlighted pieces; when the whole name finds nothing, the adapter searches again with the name's first run of letters, digits or Chinese characters.
- It checks that the input box belongs to that chat and holds no draft.
- Each file goes in first, one at a time, through the client's own file picker: WeChat's 发送文件 (images arrive as 图片, GIFs as 动画表情), QQ's 图片 button for images (or 文件 where the chat has none, such as 我的手机) and 文件 for other files, whose confirmation must name the chat and the file before the adapter presses 发送(n). After sending, it waits up to 90 seconds for the file to appear as the last message (QQ files: until they show 已发送).
- Then it types the text (new lines with Shift+Enter) and reads the input back; any mismatch clears the input and refuses with `dispatched: false`, or, once a file already went out, reports an uncertain result.
- It sends (WeChat with Enter, QQ with the 发送 button), then waits until the input is empty and the last message in the chat equals the text. Only then does it answer with a receipt. A result it cannot confirm carries no `dispatched: false`, so the runtime records it as uncertain for manual review and never sends it again.
- The next scans recognise the chat-list preview of a message the adapter just sent and do not report it as an incoming message; the outbound message already exists in Message Center.

`send` may carry `mentions`, display names whose `@<name>` appears in the body (group chats only). Each one is typed as `@` and the name, and the member is chosen from the client's suggestion list: WeChat's list is a small window of its own whose best match is taken with Enter, and only once that window is open, since Enter without it would send the draft; QQ's suggestion row naming the member is clicked. WeChat turns the mention into one U+FFFC object in the input, so the read-back compares the text around the mentions and counts them.

`pat` request: `{"op":"pat", ..., "conversationExternalId", "senderName", "messageText"}` pats the member who sent a group message (拍一拍) from their avatar's context menu, which offers `@ <name>` and 拍一拍:

- QQ names each avatar `<name>的头像`; the adapter right-clicks the newest one and clicks the 拍一拍 menu item.
- WeChat's message rows carry neither positions nor senders, so the adapter finds the avatar squares down the list's left (others) and right (own) edges in a screenshot, pairs them with the message rows from the bottom up (time and notice rows have no avatar), and takes the newest message from someone else whose text starts with `messageText`. Its menu is not in the tree either; 拍一拍 is its second entry, below the pointer.
- The client then adds a notice such as `我拍了拍「<name>」`; a new last row with 拍了拍 and the name is the receipt. Without it the result is uncertain, and a mention left in the input by a stray click is cleared. Never press Escape in the WeChat window: it hides the client to the tray.

To try a send on a real account, send an ordinary message of the kind the account would send anyway, to a chat you own (文件传输助手, 我的手机), not marker text such as numbered test strings: QQ and WeChat watch for automated-looking traffic, and such text also lingers in real chats.

### Fetching media

Chat-list previews only say that a message is an image (`[图片]`), a sticker (`[动画表情]`) or a file (`[文件] name`); the content is in the chat itself.

A scan fetches pictures on its own for every scanned message whose text contains `[图片]` or `[动画表情]`.

On QQ the adapter first reads the client's own records through [`qq_store.py`](qq_store.py), which it pipes into `python3` in the container with `docker exec` (standard library plus the image's `sqlcipher`):

- QQ keeps its messages in `nt_db/nt_msg.db`: a 1024-byte header, then a SQLCipher database (16-character passphrase, `kdf_iter` 4000, HMAC-SHA1, PBKDF2-HMAC-SHA512, 4096-byte pages). The passphrase sits in the running client's memory: the helper reads the client's writable memory through `/proc/<pid>/mem`, takes every 16-character printable string between NUL bytes and keeps the one whose first-page HMAC matches. The adapter stores it in its state and finds it again when the database stops accepting it.
- Each lookup copies the database without its header, and its WAL, to a temporary folder, and opens the copy read-only. The chat name is matched (ignoring spaces) to `recent_contact_v3_table` column 40094. A chat whose name two contacts share is left to the screenshot path.
- The adapter reads that chat's last messages from `group_msg_table` or `c2c_msg_table` and takes the newest picture element in their body (column 40800, a protobuf). A picture element has element type 45002 = 2; field 45406 holds the picture's MD5, for photos and stickers alike.
- The client caches a picture under `nt_data/Pic/<month>/` or `nt_data/Emoji/emoji-recv/<month>/`, as `Ori/<md5>.<ext>` or `Thumb/<md5>_0.<ext>` / `_720.<ext>`. An original is used only when its content matches the MD5. When the cache has the file, it is attached as it is (JPEG, PNG, GIF or WebP, animation kept) without opening the chat.
- A picture missing from the cache is downloaded from QQ's media server with the address its message carries (fields 45816 and 45804, the original size) and a download key (`rkey`) the running client holds, which the helper reads from the client's memory like the database key; the adapter keeps the keys for 20 minutes, reads them again when none works, and keeps the download only when its MD5 matches.

For a picture neither in the cache nor downloadable, and on WeChat, the adapter opens the chat, at most 3 per scan and only within the scan's first 20 seconds. On QQ, with the MD5 known, it waits up to 6 seconds for the client to download that picture into its cache and attaches the file. Otherwise it waits for the last on-screen image to finish loading, cuts it from a screenshot and attaches that. Opening a chat marks it read in the client, so the client's unread count is carried in the adapter state and added to the reported `unreadCount` until a new message arrives already read (read on another device). After opening any chat the adapter opens the account's own chat (WeChat 文件传输, QQ 我的手机), so the fetched chat does not stay open and read its next messages.

Files, and pictures a scan skipped, are fetched when the owner asks for them: a `fetch_media` command (`{externalConversationId, kind: "image" | "file", fileName}`) makes the runtime call the adapter with `{"op":"fetch", ..., "mediaDirectory", "maxMediaBytes"}`. The adapter takes the last element of that kind (for a file, the last one with that name; the Worker accepts a fetch only for a chat's newest image or newest file of that name):

- an image or sticker on QQ read from the database (message id `<conversation>:m<id>`, which the Worker passes as `messageExternalId`) is taken by that message's own picture from the cache or the media server, without opening the chat and whichever message it is; other QQ images are taken from the cache as above, or the chat is opened and the client's download is taken;
- any other image or sticker comes from opening the chat, cut from a screenshot as a PNG (a still picture, at screen resolution);
- a file named `fileName` that WeChat already downloaded is read from `msg/file/<month>/` (the newest copy, counting the `name(1).ext` copies WeChat makes of a repeated name) without opening the chat;
- any other file named `fileName` is saved through its context menu's 另存为 into the outgoing folder (only that exact menu item is clicked; the same menu holds 撤回 and 删除), and read once its size stops changing.

It answers `{"ok":true,"attachment":{externalId,fileName,mimeType,sizeBytes,sha256,stagingKey}}`; the runtime uploads the file through `PUT /api/connectors/files/<externalId>` and completes the command with the attachment metadata, which the Worker attaches to the requested message. Nothing is sent, so a failed fetch is simply reported as failed.

## Runtime limits

The single process scans configured profiles sequentially, one page of at most `pageLimit` messages each (default and maximum 100), every 2 seconds while a page reports `more`, 5 seconds while `active`, and 300 seconds otherwise; each connector keeps a WebSocket open to `/api/connectors/signal` (`command_signal.py`, standard library only, a `ping` every 60 seconds, under the edge's 100-second idle limit). The Worker's `CommandSignal` Durable Object holds these sockets hibernated and writes `command` to a connector's sockets when a command is queued for it; the runtime then leases it at once. The same socket carries every JSON API call (register, heartbeat, events, group-text backups, command lease/complete, conversation profile and sender avatar PUTs) as `{"t":"req","id","method","path","headers","body","bodyEncoding"}` frames answered by `{"t":"res","id","status","body"}`, so these calls do not count as separate HTTP requests. A call waits up to 20 seconds for a down socket to reconnect and then fails like a failed request, which the usual backoff handles. File upload and download, and bodies over 900 KiB, still use HTTPS directly. Profile and avatar PUTs whose content equals the last one the Worker accepted are skipped; the digests are kept in the runtime database. While a socket is connected the runtime polls each connector every 10 minutes in case a signal was lost and sends its heartbeat every 10 minutes or on a state change, since the Worker counts a socket that answered a ping within 150 seconds as presence (a connector then stays online for 15 minutes after its last heartbeat instead of 90 seconds). Without a socket it polls on every pass (about 5 seconds) and heartbeats every 30 seconds. The heartbeat state is `fault` while the last scan failed or scans have stalled, `busy` before the first scan since start, while a page reported `more` or the outbox holds more than one pass of deliveries or is full (scans then wait for it to drain), and `online` otherwise; the Worker shows `offline` once the device stops reporting. A failed scan backs off with bounded exponential delay up to 300 seconds. Every outbound connection of the runtime and adapter (`network.py`: Worker API, signal socket, uploads, picture and avatar downloads) tries IPv4 and IPv6 addresses alternately, IPv4 first, with 2 seconds per address, so a network that silently drops IPv6 does not stall a scan past its 60-second limit or an upload for a full timeout. A staged attachment whose file is gone is left off its message, which stays fetchable, instead of blocking the outbox. Normal event responses with `suppressed > 0` do not acknowledge or remove the outbox record. The outbox has a byte ceiling; pending records are drained before new scans, and a full queue stops collection so the source cursor cannot move past unspooled messages. Delivery rotates fairly across connectors and removes a record only after a successful Worker response. A failed connector is skipped while other connectors continue draining.

An optional macOS launchd sample is provided in `launchd.plist.example`; replace every placeholder path before enabling it. It keeps `/usr/bin/python3 device_runtime.py <config>` running. This package does not install or activate a background service automatically.
