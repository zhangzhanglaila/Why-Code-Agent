# Why-Code-Agent

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![CI](https://github.com/zhangzhanglaila/Why-Code-Agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangzhanglaila/Why-Code-Agent/actions/workflows/ci.yml)

**看懂一段代码，不用会写代码。**

粘贴任意 Python 代码，系统真的把它运行一遍，然后用大白话告诉你：它做了什么、每一步发生了什么、结果是怎么来的。为不懂代码的人设计——界面上没有开发者黑话。

![「看懂这段代码」页：一句结论 + 思路步骤 + 每个变量的角色 + 逐行解释](docs/screenshots/insight.png)

![「一步一步回放」页：当前行高亮、变量从原来的值变成新的值、这一步的白话说明、对象和指针面板（链表节点谁指着谁）](docs/screenshots/replay.png)

---

## 它是怎么帮你看懂代码的（Web 工作台）

打开页面会自动运行示例，几秒内就有东西可看。整个界面只有两个页签，回答两个问题：

### 「看懂这段代码」——它做了什么，思路是什么

- **思路卡**：从真实执行轨迹检测代码模式（累加、构建容器、过滤、排序、记忆表、查找、交换、映射等），翻成编号的白话步骤。每一步可点击，直接跳到回放里对应的那一刻
- **一句事实结论**：如"memo 从 {} 变到 {0: 0, 1: 1, …}，循环推进 9 步，最后 return memo。"
- **三问卡**：一开始有什么 / 分几步做 / 最后得到什么
- **每个东西是干嘛的**：把变量翻译成角色——"装最终结果的""循环计数""越滚越大的数"，附从初始到最终的值变化
- **逐行解释**：每行代码的白话标题、用到了谁、改变了谁、真实执行了多少次；没执行到的行如实标灰
- **🔄 换个输入试试**：改一改输入重新运行，看结论和结果怎么跟着变——逻辑藏在这种对比里

### 「一步一步回放」——怎么一步步走到的

- **自动播放**：进入即播放，代码行高亮跟随，0.25 秒到 1.2 秒每步（慢/正常/快）
- **长轨迹只跳关键步**：超过 60 步时出现「只跳关键步」开关（超过 600 步自动打开）——只保留每行第一次、调用/返回、条件和套路的关键步，滑块上的关键步用紫色标出；「这一步在干嘛」会显示「第 N / M 次走过这一行」
- **代码走到哪**：单份代码视图，当前行高亮、跳转标注
- **什么东西变了**：每个变量"原来 → 变成"，包括 `self.count` 这类对象属性的变化（`self.count 0 → 5`）；值没变就如实标"没变"
- **这一步在干嘛**：赋值/判断/循环/返回/出错 + 白话叙述，例如：
  - 异常：`这一行出错了：ZeroDivisionError: division by zero`
  - 属性：`self.count 从 0 变成 5`
  - 方法调用：`把 counts.get(w, 0) + 1 放进 counts[w]`、`把 n 加进 seen → {1}`
  - 推导式：`返回 [0, 4]`
  - 单行复合语句：`x > 3（真），于是直接返回 'big'`；`循环条件 i < n，这一行里的 i += 1 执行了 3 次；i 从 0 变成 3`；条件不成立时：`x > 3（假） 不成立，这一行的 return "big" 没执行`
- **🧱 对象和指针**：代码里有自己定义的对象（链表节点、树节点…）时出现——列出内存里的每个对象、它们之间谁指着谁（`n1.next → n2`）、当前每个变量指着哪个对象，指针走到哪一格哪一格高亮
- **🪜 调用瀑布**：发生函数嵌套时出现——每次调用一行、逐层缩进，播放头扫过，调用返回时回传值在条末端亮出（`→ 1`、`→ 2`、`→ 6`…），层层调用、层层返回
- **🏷️ 代码套路**：这次运行里检测到的模式（累加、收集进容器、条件筛选…）以标签列在顶部，播放到哪一步就高亮哪个模式、并说明"现在在做：…"；点标签直接跳到它开始的那一步
- **结果是怎么来的**：因果链折叠成三几句人话（"起点：a = 0、b = 1。中间 11 步都在重复同一件事：反复更新 a、b。最终结果 memo 来自 a。"）
- **运行诊断**：死循环、递归停不下来、白写的更新——白话描述加建议；正常的运行不会被误报

## 内置示例

| 示例 | 展示什么 |
|------|----------|
| Fibonacci | 循环递推、双变量配合 |
| 递归阶乘 | 递归 + 调用瀑布（层层调用、层层返回） |
| Linked List | 类与对象、指针移动 |
| Filter+Sort | 过滤收集 + 排序 |
| 成绩过滤 | 过滤 + 累加 + 字典返回（非演示变量名，验证泛化能力） |

也可以粘贴自己的代码。

**已知限制（如实说明）**：

- 目前只支持 **Python**。
- 需要联网、读写文件、等待输入或运行很久的代码，只能解释真实跑到的那部分（默认单次执行上限 2000 步 / 2 秒）；卡死的单行死循环（如 `while True: pass`）会被看门狗叫停并说明原因。
- 自己在外面定义的模块/类可以被 `import`，但不会展开解释其内部源码。
- **不是安全沙箱**：它会真的在本机执行你粘贴的代码（见下方安全提示）。
- 白话解释由规则从真实执行数据生成，不依赖大模型；命令行里的 LLM 推理是实验性可选功能，Web 界面不调用 LLM。

## 快速开始

```bash
# Linux / macOS
./start_frontend.sh        # 启动后端 :8000 + 前端 :5173，自动 npm install

# Windows
start_frontend.bat
```

打开 [http://localhost:5173](http://localhost:5173)。依赖：Python 3.10+（`pip install pyyaml fastapi uvicorn`）、Node.js（前端依赖脚本会自动安装）。

### Docker（单容器 / 在线部署）

```bash
docker compose up --build      # 或：docker build -t why-code-agent . && docker run -p 8000:8000 why-code-agent
```

打开 [http://localhost:8000](http://localhost:8000)。镜像分两阶段：先用 Node 构建前端，再由 FastAPI 同时提供页面和 `/api`（`frontend/dist` 存在时自动挂载，无需额外的反向代理）。部署到 Render / Fly.io / HuggingFace Spaces 这类平台时，平台会通过 `PORT` 环境变量指定端口，镜像的启动命令已经读取它。

> ⚠️ **安全提示**：这个工具会**真的在本机执行你粘贴的代码**（为了逐行录制变量变化）。它只监听 `127.0.0.1`，默认只允许本地前端访问（跨域来源白名单在 `api/server.py`，可用环境变量 `WCA_CORS_ORIGINS` 覆盖），但**不是安全沙箱**——只运行你信任的代码，不要把它直接暴露到公网。`/api/run` 使用受限子进程，限制仍然有限。

## CLI（命令行仍在）

```bash
python main.py demo            # 登录失败根因分析（见下）
python main.py analyze --project demo/ --error demo/auth.py:37 --config demo/config.yaml
python main.py explain-why --module demo.timeline_demo --func fibonacci
python main.py timeline --module demo.timeline_demo --func list_traversal
python main.py unified --module demo.timeline_demo --func list_traversal
```

### 杀手级 Demo：配置 Bug

**场景**：登录永远失败，报错在 `auth.py:37`。`python main.py demo` 的真实输出：

```
  Symptom: raise RuntimeError(f"Token expired immediately! TTL={ttl}s is invalid") — raised at auth.py:37
  Direct cause: return is_valid
  Root cause: Configuration value config:auth.token_ttl — the bug is in configuration, not in code
  Confidence: 0.8

=== Causal Chain (error → root cause) ===

   auth.py:37: raise RuntimeError(f"Token expired immediately! TTL={ttl}s is invalid")
     token.py:22: return is_valid [RUNTIME_TRACE]
       token.py:21: is_valid = current_time < expires_at    # Always False when ttl is negative [RUNTIME_TRACE]
         token.py:20: expires_at = token_data.get("expires_at", 0) [DATA_DEPENDENCY]
           token.py:8: token_data = { [DATA_DEPENDENCY]
             auth.py:33: token = create_token(username, ttl) [RUNTIME_TRACE]
               auth.py:22: ttl = config["auth"]["token_ttl"]       # reads negative TTL from config [DATA_DEPENDENCY]
              🎯 config:auth.token_ttl: auth.token_ttl = -300 [CONFIG_INFLUENCE]

Root cause: config:auth.token_ttl
  auth.token_ttl = -300
```

Bug 在 **config.yaml**，不在代码。根因判定走加权最短路径：标准库帧、空行、定义行全部过滤，配置影响边优先。

## 核心机制

```
┌────────────────────────────────────────────────────┐
│  大白话界面（思路卡 / 三问卡 / 回放 / 调用瀑布）        │
├────────────────────────────────────────────────────┤
│  叙事层：逐行白话叙述 → 模式检测 → 策略句；因果链折叠；  │
│  运行诊断                                            │
├────────────────────────────────────────────────────┤
│  执行录制（sys.settrace）      静态分析（AST）          │
│  逐帧变量快照、属性变化、异常、  变量/调用/配置关联、     │
│  同一行多遍折叠、调用树、        入口函数识别            │
│  参数与返回绑定、看门狗                                 │
├────────────────────────────────────────────────────┤
│  图融合：节点 ID 归一化后合并静态 + 动态 + 配置 + 异常    │
└────────────────────────────────────────────────────┘
```

- **对齐是硬承诺**：变量读写归属到真实产生它的那一行（settrace 行事件先于执行，diff 回挂到上一步），且顺序跨进程确定
- **同一行执行多遍也不丢信息**：例如 `for i in range(n): s += i`，只记一步，但如实记下执行了几遍、每遍之后的值、最终净变化
- **出错的代码也能看懂**：异常类型、消息和抛出位置都会被记录并翻成白话
- **停不下来的代码会被叫停**：步数上限 + 墙钟看门狗，卡死循环不会拖垮页面，并告诉你原因
- **白话生成是规则式的**：逐行叙述 + 模式检测 + 模板填真实值，完全离线可用

## 工程质量

- **160+ 个回归测试**（`python -m pytest -q`），覆盖：
  - 旗舰 demo 的 golden 断言：根因必须定位到 `config:auth.token_ttl`、因果链不得混入标准库帧/空行/定义行、逐行读写对齐、正常运行的回放不出现"根因/失败"字样
  - 叙述语言：异常、属性变化、推导式、方法接收者、嵌套解包、单行复合语句（单行 if/else、单行 while/for 的执行遍数与最终值）
  - 失控保护：普通死循环、单行紧凑死循环（`while True: pass`）都能在时限内停下，且看门狗不泄漏到后续调用
- CI（GitHub Actions）：后端 `pytest` + 前端 `npm run typecheck` / `npm run build`
- 多函数代码自动选入口函数（被谁都不调用的那个）

## 目录结构

```
api/               FastAPI 路由与服务层（分析/回放/诊断）
frontend/          Vue 3 + Vite 工作台（两个页签、回放、瀑布）
core/              图抽象（内存图）
static/            静态分析（Python AST / JS / 配置关联）
dynamic/runtime/   执行录制（settrace、限制与看门狗）
dynamic/semantic/  语义层（逐行叙述、PDG、因果链、失败归因）
fusion/            图融合（ID 归一化合并）
reasoning/         规则式洞察/结果解释 + 可选 LLM 推理（仅 CLI）
query/             根因查询（加权最短路径）
visualization/     CLI 侧可视化输出
demo/              登录失败 / 遍历演示场景
docs/              README 截图
tests/             回归测试（含 golden）
```

## 技术栈

Python 3.10（AST、sys.settrace、FastAPI）· Vue 3 + Vite + Pinia · Monaco 编辑器 · Cytoscape · PyYAML · 可选 Anthropic/OpenAI（仅 CLI）

## LLM 集成（可选，仅 CLI）

```bash
export ANTHROPIC_API_KEY=sk-...   # Claude
export OPENAI_API_KEY=sk-...      # GPT-4
python main.py analyze ... --provider anthropic
```

不设 Key 完全可用：根因结论、思路卡、叙述全部由内置规则从真实执行数据生成。Web 工作台始终使用规则引擎，不会把代码发送到任何外部服务。

---

# English

**Understand a piece of code without writing code.**

Paste any Python snippet; the system actually runs it and explains in plain language what it does, step by step, and how the result comes about. Built for non-programmers — no developer jargon on screen.

![Insight tab: one-sentence storyline, strategy steps, variable roles, line-by-line explanations](docs/screenshots/insight.png)

![Replay tab: current line highlighted, variables before → after, plain narration per step, object & pointer panel showing which linked-list node points at which](docs/screenshots/replay.png)

## How it helps (web workbench)

Opening the page auto-runs a demo. Two tabs, two questions:

**"Understand this code"** — what it does and the idea behind it:

- **Strategy card**: patterns detected from the real trace (accumulation, building, selection, ordering, memoization, search, swap, mapping) rendered as numbered plain-language steps; click a step to jump to that replay moment
- One factual storyline sentence, three question cards (inputs / phases / output), variable roles in plain words, line-by-line explanations with real execution counts (unreached lines are greyed out)
- **Try different inputs**: edit the arguments and re-run — the storyline and result follow, and the logic shows up in the comparison

**"Step-by-step replay"** — how it got there:

- Auto-playing replay with line highlight, value diffs (原来 → 变成) including object attribute changes (`self.count 0 → 5`), plain narration per step: exceptions (`ZeroDivisionError: division by zero`), method calls with receivers, comprehensions, and one-line compound statements (how many times an inline loop body ran and the net change; whether an inline `if`/`else` branch ran)
- **Key-step mode for long traces**: above 60 steps a 「只跳关键步」 toggle appears (auto-on past 600) and jumps only between first visits per line, call/return boundaries, detected pattern steps and a sparse sample of value changes; each step also shows "step N of M on this line"
- **Object & pointer panel** for user-defined objects (linked list, tree nodes): every object in memory, which attributes point at which (`n1.next → n2`), and which object each variable currently holds — the node being touched lights up as the replay advances
- **Call waterfall** for nested calls: one row per call, indented by depth; on return, the value lights up at the bar's end — calls stack down, results bubble back up
- The causal chain collapsed into two or three plain sentences; **runtime diagnostics** (stalled loop, runaway recursion, dead writes) without false positives on healthy runs
- Runaway code is stopped by a step budget plus a wall-clock watchdog (even tight one-line loops like `while True: pass`), with a plain explanation

## Known limitations

- Python only.
- Code that needs network, files, input, or long runtimes is only explained as far as it actually ran (default limit: 2000 steps / 2 s).
- **Not a sandbox**: it really executes pasted code on your machine. It binds to `127.0.0.1` and restricts CORS origins (`WCA_CORS_ORIGINS`), but do not expose it publicly.
- Narration is generated by rules from real execution data — offline, no LLM required. The web UI never calls an LLM; optional Anthropic/OpenAI reasoning exists only in the CLI.

## Quick start

```bash
./start_frontend.sh    # backend :8000 + frontend :5173  (start_frontend.bat on Windows)
```

Open [http://localhost:5173](http://localhost:5173). Python 3.10+ and Node.js required.

### Docker (single container / online deploy)

```bash
docker compose up --build      # or: docker build -t why-code-agent . && docker run -p 8000:8000 why-code-agent
```

Open [http://localhost:8000](http://localhost:8000). The image builds the frontend with Node in stage one; FastAPI then serves both the page and `/api` from one process (it mounts `frontend/dist` automatically when present, so no reverse proxy is needed). Hosts like Render / Fly.io / HuggingFace Spaces set a `PORT` env var; the container command honours it.

## CLI

```bash
python main.py demo
```

The login-failure demo traces the error to a config bug, not the raise site — output as shown in the Chinese section above. Root cause = weighted best path: stdlib frames, blank lines and definitions are filtered out; config-influence edges win.

## How it works

Static AST analysis + runtime recording (sys.settrace: per-frame variable snapshots, attribute changes, exceptions, per-line repeat folding, call tree, parameter/return bindings, watchdog) fused into one graph (node IDs normalized), then narrated by rule-based templates — offline by default, optional LLM reasoning in the CLI only.

## Quality

170 regression tests (`python -m pytest -q`) including golden assertions for the flagship demo (root cause must land on the config node; no stdlib frames, blank lines or definitions in the chain; line-level read/write alignment; healthy runs never use failure wording), narration rules for exceptions / attribute changes / comprehensions / one-line statements, and runaway-loop protection. CI runs backend pytest plus frontend typecheck and build.

## Tech

Python 3.10 (AST, sys.settrace, FastAPI) · Vue 3 + Vite + Pinia · Monaco · Cytoscape · PyYAML · optional Anthropic/OpenAI (CLI only)
