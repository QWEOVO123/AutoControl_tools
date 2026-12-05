# My AI Agent

使用 DeepSeek、LangChain 和 LangGraph 的 Python 项目，需要 Python 3.13 或更高版本。

现包含独立的 Vue 3 Web 工作台与 FastAPI 后端：账户登录、会话历史、流式回答、工具执行记录和账户设置。

## Web 工作台

在项目根目录执行：

```powershell
uv sync --locked
uv run my-ai-agent-user create --username admin
```

命令会以隐藏输入的方式询问密码，至少 12 位；没有默认账户或默认密码。
在本地 `.env` 中设置 `DEEPSEEK_API_KEY`，不要将真实密钥写入 `.env.example`。

构建前端（需要受当前 Vite 支持的 Node.js，推荐 Node 24 LTS）：

```powershell
cd frontend
npm ci
npm run build
cd ..
uv run my-ai-agent-web
```

打开 <http://127.0.0.1:8000>。后端仅监听 `127.0.0.1`，构建后也能直接提供前端文件。
如忘记密码，在本机执行 `uv run my-ai-agent-user reset-password --username admin`。

前端开发时，在项目根目录启动后端，再在 `frontend/` 中运行 `npm run dev`。
访问 Vite 输出的本机地址，`/api` 自动代理到 8000 端口。

生产使用 [Nginx 配置示例](deploy/nginx.conf.example)，前后端同源提供 HTTPS。
在本机 `.env` 配置 `AGENT_ALLOWED_HOSTS=["实际域名"]`、`AGENT_PUBLIC_ORIGIN=https://实际域名`
和 `AGENT_COOKIE_SECURE=true`。Nginx 负责终止 HTTPS、提供静态文件并转发 `/api`。
聊天 SSE 需要关闭缓冲，`/api/events` 需要按配置示例转发 WebSocket Upgrade 头。
数据默认保存在被 Git 忽略的 `.agent-data/` 中，API Key 只在后端环境中加载。

详细模块说明、事件协议和运行边界见 [Web 架构文档](docs/web-architecture.md)。
Web 账户可执行本机工具。普通启动时工具继承后端系统权限。可选的提权启动器提供独立的网页审批。

Web 输入框可以添加附件或直接粘贴截图，支持 `deepseek-flash`。每条消息最多 4 个文件，每个最多 12 MiB。
附件在发送后上传至 DeepSeek，保留在所属会话中，便于继续追问。文件引用接近过期时会用本地副本续期。
输入框的 JSON 按钮可以要求结构化输出。回答下方显示上游提供的 Token 用量和缓存命中，也可以请求朗读。
思考强度默认是「高」。新建子智能体或发送后续任务时，子智能体沿用主智能体当前轮次的档位。
「识别」支持图片或文档 OCR，以及 PCM WAV / Ogg Opus 文件转写。
「设置与工具 → 外观」支持浅色 / 深色主题、自选背景图和恢复默认，背景图保存在当前浏览器。

Web 和 CLI 都支持长会话。接近输入预算时，Agent 先缩短较早的工具输出，仍超预算时把旧历史整理成摘要检查点。
模型可以用 `context_search` 在当前会话按关键词找检查点、消息或日志，再用 `context_read` 按记录 ID 分页回读。
Agent 初始化时从 DeepSeek 的 `/models` 读取模型窗口和输出上限。压缩阈值按窗口减去本次思考档位预留的输出和 10% 余量计算。
元数据不可用时使用 120,000 Token 的估算输入预算。`AGENT_CONTEXT_TOKEN_BUDGET` 可设置更早压缩的输入上限，
`AGENT_CONTEXT_KEEP_TOKENS` 可调整近期原文保留目标（默认 16,000 Token）。

## 安装和运行

```powershell
uv sync --locked
```

在项目根目录的 `.env` 文件中配置 `DEEPSEEK_API_KEY`，然后运行：

```powershell
uv run my-ai-agent
```

也可以使用 `uv run python -m my_ai_agent`，或保留原来的 `uv run python src/main.py`。
输入 `exit` 退出。当前命令入口运行带工具和会话记忆的 Agent；Agent 工厂位于
`my_ai_agent.Agents.core.init_agent`。

## 内置工具

Web 的「设置与工具」会显示当前账号可调用的工具。CLI 默认启用本地工具。

- **文件与执行**支持 Git unified diff、原子写入、文件版本校验、本地图片、Bash 和 PowerShell、后台任务及持久终端。并行修改时，把读取返回的 `version` 作为 `expected_version` 使用。
- **协作与历史**支持子智能体、后续消息、团队任务板、Git worktree、技能和会话追溯。从新生成的检查点可回溯到原始归档记录。子智能体控制句柄会随进程退出，已归档的对话会保留。
- **Web 会话**支持向用户提问、计划审批、附件式交付、会话内定时任务及同一账户下的跨会话发送。定时任务由正在运行的 Web 后端执行。
- **浏览器与编排**支持通过 Playwright 驱动会话内浏览器、编排内置工具和检查可用工具目录。

可选集成安装方式如下。

    uv sync --locked --extra browser --extra terminal
    uv run --extra browser playwright install chromium

已安装 Chrome 或 Edge 时，可用 `AGENT_BROWSER_CHANNEL=chrome` 或 `msedge`。本地网页调试需要
`AGENT_BROWSER_ALLOW_LOCAL=true`。Windows 的持久终端使用 `terminal` 依赖，POSIX 使用系统 PTY。

`run_code` 通过 Python 子进程编排工具，`workflow` 接受声明式步骤。普通命令、终端和 Python 进程沿用当前应用的系统权限。
程序化编排和浏览器按本项目的工具参数调用，工具清单可用 `cordis_inspect` 查询。

### 管理员权限

用 `python -I -m my_ai_agent.elevation.launcher` 启动网页工作台和审批助手。Agent 用 `elevated_tool_request` 申请一次目录查询、文件读写、Shell、Python 或固定步骤的工作流。网页提示会打开独立审批页，展示本次实际参数。审批有效两分钟，每次只能执行一次。执行结果随后回到对话。
提交时设置 `background=true` 可先取得任务 ID，再用 `elevated_job_output` 查询状态和结果。

部署时生成独立的长随机审批密钥，只把 SHA-256 的十六进制摘要写入 `--approval-key-hash-file` 指定的文件。原始密钥由管理员保管，在独立审批页输入。可用下面的命令从终端安全输入密钥并得到摘要。

    python -c "from getpass import getpass; from hashlib import sha256; print(sha256(getpass().encode()).hexdigest())"

**Windows** 从普通桌面启动，不需要新建 Windows 账户。审批地址默认是 `http://localhost:8765`，独立于工作台的 `http://127.0.0.1:8000`。批准后，Windows 用 `runas` 启动一次性助手并按系统策略显示 UAC。启动提权助手前会检查 Python 环境与包的安装权限。请使用管理员维护的安装目录和非 editable 安装。

    python -I -m my_ai_agent.elevation.launcher --approval-key-hash-file C:\path\to\approval.sha256

Windows 两个进程沿用同一个登录账号，操作系统授权由 UAC 提供。当前 Windows 启动器使用普通令牌启动。

**Linux 无界面服务器** 从 root 控制的 Python 安装启动，例如 `/opt/my-ai-agent/venv`。预先创建无 sudo 权限的专用普通账号并授予其工作目录和 Web 数据目录的读写权限。审批密钥摘要和 Unix socket 的父目录由 root 管理，摘要文件只允许 root 读写。通过独立的 HTTPS 域名代理 socket 的 `/approve/` 路由。

    nohup /opt/my-ai-agent/venv/bin/python -I -m my_ai_agent.elevation.launcher \
        --worker-user agent-worker --workspace /srv/agent-workspace \
        --approval-key-hash-file /etc/my-ai-agent/approval.sha256 \
        --approval-socket /run/my-ai-agent/approval.sock \
        --approval-url https://approve.example.com > /var/log/my-ai-agent.log 2>&1 &

Linux 工具进程以专用账号运行，并清除附加组和 capabilities，启用 `no_new_privs`。提权文件操作使用绝对路径，验证文件版本和路径所有权。审批任意 Shell 或 Python 内容会以管理员权限执行该内容，命令中引用的脚本和依赖也应来自受信任位置。

### MCP 连接与高级开发工具

- 在「设置与工具 → MCP 连接」输入 Streamable HTTP 的端点并点击「连接」。本地 stdio 服务由部署者在 `AGENT_MCP_SERVERS` 配置启动参数，网页按名称连接。
- 也可以在聊天中告诉 Agent 端点或预配置名称。首次连接时，网页会弹出确认框。握手成功后，授权按账号保存，同一端点下次可以直接使用。可以在设置中移除连接以撤回授权。
- LSP 是内置工具。配置 `AGENT_LSP_SERVERS` 后，Agent 可查询定义、引用、实现和悬停信息。
- 「高级开发工具」默认关闭。开启后，Agent 可以使用 `AGENT_PLUGIN_MODULES` 中预装的本地插件。插件模块通过 `AGENT_TOOLS` 字典声明可调用函数。关闭后会收回插件调用权限，包括子智能体发起的调用。

MCP 的 HTTP 端点使用无需额外授权头的连接。URL 不含凭据、查询参数或片段。上述授权覆盖 MCP 和高级开发工具的应用入口。Agent 的 Shell、终端和 Python 工具使用后端的系统权限。

### 提醒与定时执行

- “现在提醒我”以及任务完成后的“弄好后提醒我”使用 `reminder_notify`，立即发送，无需填写延迟。
- “一分钟后提醒我取外卖”使用 `reminder_create`。后端保存提醒文案，到点通过 WebSocket 发送。右上角弹窗约 5.5 秒后收起，可在通知中心单条或批量清除。浏览器允许声音后会播放提示音，也可以在通知中心关闭声音。
- “一分钟后在本会话执行检查”使用 `schedule_create`。到点在原会话创建标为「定时执行」的任务，打开该会话的网页会即时显示进度和回复。如果会话正在运行其他任务，到空闲后再执行。
- 网页关闭或掉线时，后端仍会保存已送达的提醒。重新打开网页可在通知中心查看。Web 后端重启后会继续处理尚未送达的提醒。

模型在工具调用之间发出的文字分别显示在「工作过程」里。任务结束后自动收起，
最终答复留在正文中，展开可查看分段过程、思考和执行记录。

## 项目结构

应用源码位于 `src/my_ai_agent/`，避免与第三方 `langchain` 包重名。
`Agents/` 存放 Agent，`LLM_init/` 初始化模型，`Tools/` 定义工具，
`Prompts/system.md` 存放系统提示词。

## 本地工具

| 工具 | 用途 |
| --- | --- |
| `execute_shell` | 执行非交互命令，返回 stdout、stderr、退出码和超时状态 |
| `web_search` / `web_fetch` | 通过 DeepSeek 检索公开网页或读取链接正文，工具记录中可查看来源 |
| `http_request` | 从本机读取公开 HTTP API 的原始正文、响应头及状态码，支持响应快照分页 |
| `job_start` / `job_output` / `job_cancel` | 启动、查询和取消后台任务。任务超时可自定，设为 null 时持续运行。输出支持按游标续读 |
| `context_search` / `context_read` | 当前会话的关键词检索和原文回读，覆盖检查点、消息和已归档的工具输出 |
| `sleep` | 定时暂停当前 Agent，唤醒时返回实际等待时长和传入的上下文 |
| `math_compute` | 算术、实数函数、数论、组合、统计、位运算、进制和线性代数。用 `operation="list"` 查看目录 |
| `execute_python` | 用项目 Python 解释器执行临时脚本，支持参数、后台执行与输出续读 |
| `list_directory` | 查看目录直接子项 |
| `find_files` | 按 glob 检索文件名 |
| `search_text` | 按字面文本或 Python 正则搜索文件内容，返回行号 |
| `read_file` | 分段读取 UTF-8 文本，输出带行号 |
| `write_file` | 创建文件，默认拒绝覆盖 |
| `edit_file` | 精确替换，默认要求唯一匹配，保留 BOM 和换行风格 |
| `get_current_time` / `get_system_info` / `multiply` | 时间、环境和乘法 |

例如可以问：“找出模型初始化代码，说明调用流程”“运行 uv pip check”
或“新建一个计算函数并运行验证”。相对路径基于启动命令所在目录。

Windows Shell 优先使用 `pwsh`，然后使用 Windows PowerShell。Linux 和其他 POSIX 系统默认使用 Bash，并开启 `errexit` 和 `pipefail`。前台用 `execute_shell`，后台用 `job_start`，两者都接受 `shell` 参数。Bash 在 `if`、`&&`、`||` 等条件上下文中仍遵循其退出规则。关键构建用 `workdir` 设置目录，并检查本次生成的产物。

Shell、Python 和后台任务统一用 `stdout.text`、`stderr.text` 读取输出。后台分页用各自的 `next_offset`。未提交的进度行通过 `partial` 展示，完成后只保留最后一次刷新。后台工具提供 PID，Linux 还提供 PGID 和可见的 TCP 监听端口快照。

`http_request` 从运行 Agent 的主机发出 GET 或 HEAD 请求，保留响应正文和分页、限额等响应头。用 `response_id` 续读同一响应。在后端用 `AGENT_HTTP_BEARER_TOKENS` 按 HTTPS 来源配置 Bearer 令牌，例如为 `https://api.github.com` 配置单独的令牌。

构建前用 `load_workspace_dependencies` 检查项目清单和命令。已安装并核验版本的工具链可用 `register_toolchain` 登记到运行账号的 `~/.agent/toolchains.sqlite3`，以便后续会话复用绝对路径。
前台 `execute_shell` 每次调用独立，默认超时 30 秒，最多 120 秒。超时会尝试终止进程树。
输出分别限制 stdout/stderr 长度，进程不接受交互输入。
后台任务限当前会话访问，状态和输出保存在当前后端进程中。每路输出保留最近的 256,000 字符，可分页读取。
Web 停止生成会取消当前的 `sleep` 等待，后台任务可用 `job_cancel` 单独停止。后端重启后，等待不会恢复。

文件检索跳过凭据、常见缓存、虚拟环境和符号链接，不依赖额外安装 ripgrep。
文本读取限 UTF-8、单文件最多 1 MiB；大文件或二进制文件需要专门处理。
专用文件工具拒绝访问 `.env`、私钥、`secrets/` 和 Git 内部数据，`.env.example` 可读写。
Shell 以当前用户权限运行；这些文件过滤和提示词约定不构成 Shell 沙箱或程序级审批机制。

提示词参考 [OpenCode 公开提示词](https://github.com/anomalyco/opencode/blob/dev/packages/core/src/plugin/system-prompt/meta.txt)
和 [工具文档](https://opencode.ai/docs/tools/)，按本项目实际工具重写，涵盖先调查后修改、专用工具优先、结果验证和凭据保护。
Agent 初始化时还会加入实际工作目录、操作系统和 Python 解释器信息。

## 检查和构建

```powershell
uv lock --check
uv pip check
uv build
uv run python -m unittest discover -s tests -v
```

前端检查：在 `frontend/` 中运行 `npm test` 和 `npm run build`。
