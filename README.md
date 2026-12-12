# QQ 自动陪聊

## 普通 QQ 窗口自动发送

打开已配置的独立 QQ 私聊窗口。在 `config.toml` 的 `[desktop]` 下设置 `auto_send_on_start = true` 后，双击 `start.cmd` 即可启动桌面自动发送。也可以在项目目录运行以下命令。

```powershell
.\start.cmd --desktop-send
```

把聊天记录滚动到最新。看到「已记录当前聊天内容」后，让好友发一条新的文字。保持私聊窗口打开且非最小化，窗口被其他应用遮住时也能识别消息并生成回复。

窗口在前台时，程序会等鼠标键盘空闲约 0.8 秒，检查输入框并点击「发送」。窗口在后台时，电脑空闲 8 秒后会尝试将私聊切到前台。标题栏中间露在屏幕上时，程序也可以点击这段标题栏激活 QQ。如果窗口被完全盖住且 Windows 未允许切换，点回私聊即可继续。

输入框有草稿时，程序会等你处理。运行期间，待发回复保存在内存里。日志会显示收到消息、生成回复、等待原因和提交结果。发送时会临时使用剪贴板，并尝试恢复原内容。按 `Ctrl+C` 或关闭启动窗口停止并清空队列。

桌面模式会逐个识别好友的消息气泡，对 Windows OCR 漏读的短字使用本机 RapidOCR 识别。简单问候直接用本地短句回复。其他对话使用配置的 AI 服务。

## 普通 QQ 窗口预览

打开指定好友的独立 QQ 私聊窗口。在 `config.toml` 的 `[desktop]` 下，把窗口标题填入 `chat_title`。在项目目录的 PowerShell 里运行下面的命令。

```powershell
.\start.cmd --desktop-check
.\start.cmd --desktop
```

第一条命令检查 Windows 能读到的好友文字行数。第二条命令使用 Windows 本机简体中文 OCR 监视这个窗口，在启动窗口显示 AI 回复预览。让 QQ 窗口保持打开和非最小化，聊天记录滚动到最新处。启动时已显示的文字作为识别基准，后续识别到的新文字才会交给配置的 AI 服务。桌面模式适用于这类独立私聊窗口的短文字，截图在内存中处理。按 `Ctrl+C` 停止预览。

## OneBot 11 自动发送

OneBot 11 接入后，指定好友发来文字私聊时，程序会生成回复并发送正文。程序记住每位好友最近成功回复的四轮对话，关闭程序后清空。

## 1. 接入你的 QQ

1. 安装第三方接入工具 LLBot Desktop。到发布页下载 `LuckyLillia-Desktop-win-x64.zip`，解压后打开 `LuckyLillia.exe` 并启动 LLBot。[LLBot 发布页](https://github.com/LuckyLilliaDev/LuckyLilliaBot/releases/latest)
2. 在 LLBot 9.0.10 的左侧点「插件」，安装并启用「NTQQ 协议」和「OneBot 11」。打开出现的「NTQQ 协议」页面，在「登录方式」点「更改」，选择「官方 QQ 客户端桥接」并保存。点「启动 QQ」，然后用手机 QQ 扫码登录。[NTQQ 协议插件](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol)
3. 打开「OneBot 11」页面，添加「WebSocket正向」适配器，开启「启用此适配器」。监听地址填 `127.0.0.1`，端口填 `3001`，消息格式选「消息段 (array)」。在 Token 栏使用 `config.toml` 中 `token` 的值，如果还没有值就生成一串令牌并在两处填入相同的内容。保存配置。[OneBot 11 插件](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-onebot11)
4. 打开 `config.toml`，把自己的 QQ 号填入 `account`，把允许自动回复的好友 QQ 号填入 `friends`。QQ 号和令牌保留引号。如果目录里还没有 `config.toml`，复制 `config.example.toml` 并重命名即可。

如果 LLBot 提示 `native protection integrity check failed or expired`，先查看 LLBot 日志和 Windows 安全中心的「保护历史记录」。本机的 NTQQ 协议插件 1.1.2 曾触发 Defender 对 `LuckyLillia.NTQQ.node` 的严重威胁检测。出现该记录时，停止使用这个插件，保持防护开启，并等待插件开发者确认或提供修复版本。[Windows 安全中心保护历史记录](https://support.microsoft.com/zh-cn/windows/security/windows-security/protection-history-in-the-windows-security-app) · [插件问题反馈](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/issues)

## 2. 配置 AI

配置示例使用硅基流动的 `Qwen/Qwen3.5-4B`。在 `config.toml` 的 `[ai]` 下填入硅基流动的 `api_key`，通过 `style` 设置回复语气。白名单好友的消息和最近对话会发给你配置的模型服务。调用费用按你的 API 账户和所选模型计算。[硅基流动 API 文档](https://docs.siliconflow.cn/docs/api/chat-completions-post)

如果已经运行本地 Ollama，可以将 `base_url` 改成 `http://127.0.0.1:11434/v1`，`model` 填本机已安装的模型名，并将 `api_key` 留空。[Ollama API 文档](https://docs.ollama.com/api/openai-compatibility)

## 3. 预览和开启自动发送

1. 运行 `.\start.cmd --onebot`。首次运行会用 Python 3.11 或更新版本创建独立环境并安装依赖。
2. 看到「已连接 QQ，预览模式」后，用白名单内的另一个 QQ 发一条新的文字私聊。启动窗口会显示生成的回复。
3. 确认回复合适后，按 `Ctrl+C` 停止程序，把 `config.toml` 的 `preview` 改成 `false`，保存并再次运行 `.\start.cmd --onebot`。保持 LLBot 和陪聊程序运行即可。

也可以在项目目录的 PowerShell 中运行下面的命令，分别检查 QQ 和 AI。

```powershell
.\start.cmd --check
.\start.cmd --test "嗨，你平时喜欢听什么歌？"
```

`--check` 校验 OneBot 地址、访问令牌和登录账号。`--test` 只用测试句调用 AI。两条命令均不会通过 QQ 发送消息。

程序只处理启动后白名单好友发来的纯文字私聊。群消息、临时会话、图片、语音以及带有图片或表情消息段的混合消息会被跳过。修改配置后请重启程序。预览文字仅显示在启动窗口，程序不会把聊天记录写入文件。
