# Why-Code-Agent

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![CI](https://github.com/zhangzhanglaila/code-graph-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangzhanglaila/code-graph-agent/actions/workflows/ci.yml)

**看懂一段代码，不用会写代码。**

粘贴任意 Python 代码，系统真的把它运行一遍，然后用大白话告诉你：它做了什么、每一步发生了什么、结果是怎么来的。为不懂代码的人设计——界面上没有开发者黑话。

---

## 它是怎么帮你看懂代码的（Web 工作台）

打开页面会自动运行示例，几秒内就有东西可看。整个界面只有两个页签，回答两个问题：

### 「看懂这段代码」——它做了什么，思路是什么

- **思路卡**：从真实执行轨迹检测代码模式（过滤收集、累加、计数、记忆表、双变量推进、求最值、递归），翻成编号的白话步骤。每一步可点击，直接跳到回放里对应的那一刻
- **一句事实结论**：如"passed 从 [] 变到 [82, 67, 93]，循环推进 6 步，最后 return {…}"
- **三问卡**：一开始有什么 / 分几步做 / 最后得到什么
- **每个东西是干嘛的**：把变量翻译成角色——"装最终结果的""循环计数""越滚越大的数"，附从初始到最终的值变化
- **逐行解释**：每行代码的白话标题、用到了谁、改变了谁；没执行到的行如实标灰
- **🔄 换个输入试试**：改一改输入重新运行，看结论和结果怎么跟着变——逻辑藏在这种对比里

### 「一步一步回放」——怎么一步步走到的

- **自动播放**：进入即播放，代码行高亮跟随，0.25 秒到 1.2 秒每步（慢/正常/快）
- **代码走到哪**：单份代码视图，当前行高亮、跳转标注
- **什么东西变了**：每个变量"原来 → 变成"，值没变就如实标"没变"
- **这一步在干嘛**：赋值/判断/循环/返回 + 白话叙述
- **🪜 调用瀑布**：发生函数嵌套时出现——每次调用一行、逐层缩进，播放头扫过，调用返回时回传值在条末端亮出（`→ 1`、`→ 2`、`→ 6`…），层层调用、层层返回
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

也可以粘贴自己的代码。当前仅 **Python** 支持执行分析；需要联网、读写文件或运行很久的代码只能解释真实跑到的那部分。

## 快速开始

```bash
# Linux / macOS
./start_frontend.sh        # 启动后端 :8000 + 前端 :5173，自动 npm install

# Windows
start_frontend.bat
```

打开 [http://localhost:5173](http://localhost:5173)。依赖：Python 3.10+（`pip install pyyaml fastapi uvicorn`）、Node.js（前端依赖脚本会自动安装）。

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
│  叙事层：模式检测 → 白话策略句；因果链折叠；运行诊断     │
├────────────────────────────────────────────────────┤
│  执行录制（sys.settrace）      静态分析（AST）          │
│  逐帧变量快照、SSA 版本、      变量/调用/配置关联、       │
│  调用树、参数与返回绑定        入口函数识别              │
├────────────────────────────────────────────────────┤
│  图融合：节点 ID 归一化后合并静态 + 动态 + 配置 + 异常    │
└────────────────────────────────────────────────────┘
```

- **对齐是硬承诺**：变量读写归属到真实产生它的那一行（settrace 行事件先于执行，diff 回挂到上一步），且顺序跨进程确定
- **白话生成是规则式的**：模式检测 + 模板填真实值，无 LLM 也能用；配 LLM Key 时可得到更深解读（未配置时自动离线）

## 工程质量

- **57 个回归测试**，含旗舰 demo 的 golden 断言：根因必须定位到 `config:auth.token_ttl`、因果链不得混入标准库帧/空行/定义行、逐行读写对齐、正常运行的回放不出现"根因/失败"字样
- 多函数代码自动选入口函数（被谁都不调用的那个）
- 前端 `npm run typecheck` / `npm run build` 纳入开发流程

## 目录结构

```
api/               FastAPI 路由与服务层（分析/回放/诊断）
frontend/          Vue 3 + Vite 工作台（两个页签、回放、瀑布）
core/              图抽象（内存图）
static/            静态分析（Python AST / JS / 配置关联）
dynamic/           执行录制与语义层（settrace、PDG、因果链引擎）
fusion/            图融合（ID 归一化合并）
reasoning/         规则式推理 + 可选 LLM 推理
query/             根因查询（加权最短路径）
visualization/     CLI 侧可视化输出
demo/              登录失败 / 遍历演示场景
tests/             回归测试（含 golden）
```

## 技术栈

Python 3.10（AST、sys.settrace、FastAPI）· Vue 3 + Vite + Pinia · Monaco 编辑器 · Cytoscape · PyYAML · 可选 Anthropic/OpenAI

## LLM 集成（可选）

```bash
export ANTHROPIC_API_KEY=sk-...   # Claude
export OPENAI_API_KEY=sk-...      # GPT-4
```

不设 Key 完全可用：根因结论、思路卡、叙述全部由内置规则从真实执行数据生成。

---

# English

**Understand a piece of code without writing code.**

Paste any Python snippet; the system actually runs it and explains in plain language what it does, step by step, and how the result comes about. Built for non-programmers — no developer jargon on screen.

## How it helps (web workbench)

Opening the page auto-runs a demo. Two tabs, two questions:

**"Understand this code"** — what it does and the idea behind it:

- **Strategy card**: patterns detected from the real trace (filter-and-collect, accumulation, counting, memo table, paired advance, best-so-far, recursion) rendered as numbered plain-language steps; click a step to jump to that replay moment
- One factual storyline sentence, three question cards (inputs / phases / output), variable roles in plain words, line-by-line explanations
- **Try different inputs**: edit the arguments and re-run — the storyline and result follow, and the logic shows up in the comparison

**"Step-by-step replay"** — how it got there:

- Auto-playing replay with line highlight, value diffs (原来 → 变成), plain narration per step
- **Call waterfall** for nested calls: one row per call, indented by depth; on return, the value lights up at the bar's end — calls stack down, results bubble back up
- The causal chain collapsed into two or three plain sentences; **runtime diagnostics** (stalled loop, runaway recursion, dead writes) without false positives on healthy runs

## Quick start

```bash
./start_frontend.sh    # backend :8000 + frontend :5173
```

Open [http://localhost:5173](http://localhost:5173). Python 3.10+ and Node.js required.

## CLI

```bash
python main.py demo
```

The login-failure demo traces the error to a config bug, not the raise site — output as shown in the Chinese section above. Root cause = weighted best path: stdlib frames, blank lines and definitions are filtered out; config-influence edges win.

## How it works

Static AST analysis + runtime recording (sys.settrace: per-frame variable snapshots, SSA versions, call tree, parameter/return bindings) fused into one graph (node IDs normalized), then narrated by rule-based templates — offline by default, optional LLM for deeper reads.

## Quality

57 regression tests including golden assertions for the flagship demo (root cause must land on the config node; no stdlib frames, blank lines or definitions in the chain; line-level read/write alignment; healthy runs never use failure wording).

## Tech

Python 3.10 (AST, sys.settrace, FastAPI) · Vue 3 + Vite + Pinia · Monaco · Cytoscape · PyYAML · optional Anthropic/OpenAI
