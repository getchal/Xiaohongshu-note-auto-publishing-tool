# 小红书内容自动化：生成 + 发布

两条链路，各用各的长处：

| 层 | 位置 | 干什么 | 技术栈 |
| --- | --- | --- | --- |
| **生成层** | `src/creator/` | 标题 → 正文 → 话题 → 1080×1440 配图，落 SQLite | DeepSeek API + Playwright |
| **发布层** | `src/xiaohongshu/` 等 | 登录、填内容、加话题、点发布、采集数据 | Selenium（本仓库主干） |

发布层来自开源项目 [aki66938/xhs-toolkit](https://github.com/aki66938/xhs-toolkit)（MIT），
上游说明保留在 [docs/upstream-xhs-toolkit-README.md](docs/upstream-xhs-toolkit-README.md)。
生成层是本项目新增的，见下文「相对上游改了什么」。

---

## 快速开始

```bash
# 1. 环境（工具包依赖 pandas/cryptography，建议 Python 3.12；3.14 目前没有预编译包）
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements.txt
# Windows 激活：.venv\Scripts\activate

# 2. 密钥（.env 或 .env.local，两者都被 .gitignore 排除）
#    DEEPSEEK_API_KEY=sk-xxxx

# 3. 自检：配置 / 密钥 / 依赖 / 渲染浏览器 / 发布前置条件
python cli.py doctor

# 4. 登录（会弹出浏览器，扫码；cookies 存到 xhs_cookies.json）
python cli.py login

# 5. 先只跑文案看看
python cli.py gen --count 1 --dry-run

# 6. 生成一篇（含 3 张配图）
python cli.py gen --count 1

# 7. 发布（默认会停下来等你确认）
python cli.py publish

# 或者一步到位：生成完立刻发
python cli.py gen --count 1 --publish
```

---

## 网页界面（推荐日常使用）

```bash
python web.py            # 启动 http://127.0.0.1:8765 并自动打开浏览器
python web.py --port 9000 --no-browser
```

界面三栏：**左边填需求 → 中间手机预览 → 右边核对后一键发布**。

### 以后怎么打开

| 方式 | 操作 |
| --- | --- |
| **桌面图标**（最省事） | 双击桌面上的「小红书发布台」 |
| 项目启动脚本 | 双击项目里的 `启动发布台.bat` |
| VS Code | `Ctrl+Shift+P` → `Tasks: Run Task` → **⑬ 启动网页发布台** |
| 终端 | `.venv\Scripts\python.exe web.py` |

细节：

- 服务已经在跑时，脚本不会重复启动，只把浏览器打开；
- **关掉那个黑色命令行窗口 = 停止服务**；
- 第一次启动需要几秒，窗口里会打印地址 `http://127.0.0.1:8765`；

| 区域 | 能做什么 |
| --- | --- |
| 需求表单 | 填主题（必填，可写一句话）、风格、受众、篇数、补充要求，点「生成文案 + 配图」 |
| 手机预览 | 按 3:4 还原真实笔记：封面、缩略图、标题、正文、话题 chips；点击图片可看大图 |
| 配图墙 | 右栏并排展示全部配图（带文件大小），点任意一张进全屏查看 |
| 大图查看 | 全屏查看器：`←` `→` 翻页、`Esc` 关闭、点图片切换 100% 原始尺寸（可滚动看细节） |
| 核对 | 自动检查标题 ≤20 字、正文 ≤1000 字、配图存在、话题非空；不达标标黄并禁用发布 |
| 编辑 | 标题/正文/话题都能改，保存后预览立即更新 |
| 一键发布 | **必须勾选「我已预览确认」才能点**；执行时自动打开 Chrome 走完上传→填内容→选话题→发布 |
| 笔记列表 | 历史笔记、状态（草稿/待发布/已发布）、已发布链接 |
| 底部日志 | 生成/发布/登录的实时日志，失败原因直接看得到 |

关键设计：**预览里看到的就是真正会发出去的内容** —— 预览同样走 `fit_content` /
`normalize_topics`，和发布适配层是同一套规则，不会出现"预览 600 字、实际被裁到 1000 字"。

几个约束：

- 只监听 `127.0.0.1`，不对外网开放；
- 生成/发布在后台线程跑，页面不会卡住，关掉标签页任务仍在；
- 服务进程需要能启动浏览器，请在**普通终端**里运行（容器/沙箱里 Playwright 起不来）。

---

## 命令

### 内容流水线 `python cli.py`

| 命令 | 作用 |
| --- | --- |
| `doctor` | 逐项自检，失败给出修复建议 |
| `login [--timeout 秒]` | 扫码登录并保存 cookies |
| `gen --count N` | 生成 N 篇（含配图），状态 `ready` |
| `gen --dry-run` | 只跑标题+正文，打印预览，不落库、不出图 |
| `gen --no-images` | 只生成文案；留 `draft`，下次运行自动续跑补图 |
| `gen --publish [--yes]` | 生成后立刻发布 |
| `publish` | 发布最早一篇 `ready` 的笔记 |
| `publish --id N` | 发布指定笔记 |
| `publish --all-ready` | 依次发完所有 `ready` 笔记（按 `interval_seconds` 间隔） |
| `publish --dry-run` | 只做发布前置检查，不真发 |
| `status` | 查看笔记状态、失败原因、已发布链接 |
| `render-test` | 用内置样例验证浏览器→截图链路 |

### 工具包原生命令 `python xhs_toolkit.py`

```bash
python xhs_toolkit.py cookie save        # 另一种登录方式
python xhs_toolkit.py server start       # 启动 MCP 服务器（配合 Claude Desktop 等）
python xhs_toolkit.py status             # 工具包状态
python xhs_toolkit.py manual --help      # 手动命令（采集数据、打开浏览器等）
```

---

## 在 VS Code 中使用

`.vscode/` 已经配好，直接打开这个文件夹即可。

| 入口 | 怎么用 |
| --- | --- |
| 任务面板 | `Ctrl+Shift+P` → `Tasks: Run Task` → ①~⑫（自检 / 登录 / 生成 / 发布 / 状态 / 渲染自检 / 测试 / MCP） |
| 默认构建 | `Ctrl+Shift+B` = ① 自检 doctor |
| 测试面板 | 左侧烧瓶图标 → 99 个单元测试，可单跑、可断点 |
| 调试 | `F5` → 选「调试: 生成一篇（含配图）」「调试: 发布」「调试: 单元测试」 |

`.vscode/mcp.json` 注册了工具包自带的 MCP 服务器（stdio 模式，6 个工具：
`smart_publish_note`、`login_xiaohongshu`、`get_creator_data_analysis`、
`check_task_status`、`get_task_result`、`test_connection`）。

VS Code 1.143 已**内置** GitHub Copilot Chat，具备 MCP 客户端能力。用法：

1. 打开本文件夹并允许「工作区信任」（Workspace Trust，工作区 MCP 服务器需要它）；
2. `Ctrl+Alt+I` 打开 Chat，切到 **Agent** 模式；
3. 命令面板 → **MCP: List Servers** → 选 `xiaohongshu` → **Start**
   （**Show Output** 看服务器日志，排查用）；
4. 对话输入框的工具图标里确认 `xiaohongshu` 的工具已勾选。

> 换 Claude Desktop / Cherry Studio / Cursor 也能用同一行命令：
> `<项目>\.venv\Scripts\python.exe -m src.server.mcp_server --stdio`
>
> 自检 MCP 是否正常：`python tools/mcp_smoke.py`

---

## 配置

| 文件 | 内容 |
| --- | --- |
| `config.toml` | 生成层：主题/风格/受众/配图尺寸/重试/发布确认 |
| `.env` / `.env.local` | 密钥：`DEEPSEEK_API_KEY`；可选 `CHROME_PATH`、`WEBDRIVER_CHROME_DRIVER`、`HEADLESS` |

密钥读取顺序：进程环境变量 → `.env.local` → `.env`；`doctor` 会显示实际生效的那个。

几个容易踩的点：

| 配置 | 说明 |
| --- | --- |
| `images.width/height` | 默认 1080×1440（小红书推荐 3:4）；v1 是 750 宽，上传会发虚 |
| `publish.confirm_before_publish` | 默认 `true` = 半自动：填完内容后停下来等你回车 |
| `publish.interval_seconds` | `--all-ready` 时两篇之间的间隔 |
| `content.title_max_chars` | 小红书标题上限 20 字，这里按 emoji 算 1 个字符 |

---

## 发布流程

1. `build_note()` 把库里的笔记翻译成工具包的 `XHSNote`：
   - 正文里的 `#话题` **被剔除**，改由 `topics` 字段提交（工具包会去平台的话题下拉里选，
     这样才是可点击的真话题；v1 把 `#话题` 当纯文本敲进去，等于白丢流量入口）；
   - 正文超过 1000 字按句子边界裁剪；
   - 配图转绝对路径、校验存在性、最多 9 张。
2. `preflight()` 检查 selenium / Chrome / cookies，缺什么直接说清楚。
3. 半自动闸门：`confirm_before_publish = true` 时每篇都停一下，输入 `n` 跳过。
4. 发布成功后把 `note_url` 写回状态库，状态变 `published`，不会重复发（除非 `--force`）。

---

## 故障排除

| 现象 | 原因与处理 |
| --- | --- |
| `Unable to obtain driver for chrome` | 驱动缓存或临时目录不可写。修复集中在 [src/core/runtime_env.py](src/core/runtime_env.py)，由 `ChromeDriverManager.create_driver()` 调用，所以 **MCP / 命令行 / 发布层三条入口都生效**，缓存落在 `.selenium-cache/`、临时文件在 `.tmp/`。先跑 `python tools/browser_check.py` 定位；仍失败就手动下载 chromedriver，在 `.env.local` 设 `WEBDRIVER_CHROME_DRIVER=...` |
| `cannot create temp dir for user data dir` | 系统临时目录不可写。代码已把 `TEMP/TMP/TMPDIR` 指到 `.tmp/`；若你手动改过环境变量，清掉即可 |
| `EPERM: mkdtemp playwright-artifacts-*` | 同上，Playwright 的临时目录问题，已由 `prepare_browser_env()` 处理 |
| `HTTP 401 Authentication Fails` | DeepSeek key 失效。去控制台重新生成，写进 `.env.local` |
| 发布报「没有可用的 cookies」 | 没登录或 cookie 过期：`python cli.py login` |
| 配图内容被裁切 | 日志里有「内容溢出画布」告警；可在 `prompts.image_prompt` 里收紧字号要求 |

---

## 测试

```bash
# 单元测试：99 个，不需要浏览器、不打网络
python -m unittest discover -s tests -t . -v

# 端到端自检：桩客户端 + 真实浏览器，不消耗 API 额度
python tools/e2e_stub.py

# 浏览器自检：确认 Chrome + chromedriver 能拉起来（发布/登录的前提）
python tools/browser_check.py

# MCP 自检：stdio 握手 + 列出工具
python tools/mcp_smoke.py
```

单元测试覆盖：grapheme 安全截断、话题提取、配图分段、配置校验、状态库流转、
LLM 重试退避、渲染纯函数、以及发布层的转换规则（`XHSNote` 约束是否满足）。

---

## 相对上游改了什么

| 改动 | 原因 |
| --- | --- |
| 新增 `src/creator/` 生成层 + `cli.py` | 上游只管发布，不管内容从哪来 |
| `prepare_selenium_env()` | 受限环境（容器/沙箱/公司电脑）里驱动与临时目录不可写，上游会报看不懂的错 |
| `prepare_browser_env()` | Playwright 的临时目录同理 |
| 发布前把 `#话题` 从正文挪到 `topics` | 只有走话题输入框才会变成真话题 |
| 配图固定 1080×1440 画布 | 上游不限尺寸，AI 给的 HTML 多高图就多高，上传后被平台裁 |
| `requirements.txt` 合并并补 `playwright` | 上游把 playwright 注释掉了 |

上游原有能力（MCP 服务器、数据采集、cookie 管理、定时任务）全部保留。

---

## 安全提醒

- `.env` / `.env.local` / `xhs_cookies.json` 都已被 `.gitignore` 排除，**不要提交**。
- `xhs_cookies.json` 等价于你的账号登录态，泄露等于账号被接管。
- 自动发布有平台风险：本项目默认半自动（发前等你确认），不包含任何对抗风控的手段。
  建议保持这个默认值。
