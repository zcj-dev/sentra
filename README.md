<div align="center">

# SENTRA · 端侧智能体运行时

[![GitHub release](https://img.shields.io/github/v/release/zcj-dev/sentra)](https://github.com/zcj-dev/sentra/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/zcj-dev/sentra/ci.yml)](https://github.com/zcj-dev/sentra/actions/workflows/ci.yml)
[![Secret Scan](https://img.shields.io/github/actions/workflow/status/zcj-dev/sentra/secret-scan.yml)](https://github.com/zcj-dev/sentra/actions/workflows/secret-scan.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Deps](https://img.shields.io/badge/deps-requests%20%2B%20dotenv-lightgrey)

</div>

---

> 给 AI 装上「手」和「记忆」—— 不是给人用的聊天框，是给 agent 调用的运行时。

SENTRA 是一个**从零手写**的智能体运行时：ReAct 循环引擎 + 三层记忆 + 任务规划反思，端侧 CPU 可跑，执行过程**全程可审计**。

> **为什么是运行时而不是应用？**
> 2026-10 的现实：llms.txt 类「给人看的东西改成 AI 友好版」有 97% 零请求（Ahrefs 分析 137,210 域名）。
> 真正被 agent 消费的是三样东西 —— **工具（MCP/Skill）**、**记忆（可持久化 schema）**、**可审计的执行轨迹**。
> SENTRA 做的是这三样。

---

## 一、三条核心能力（全部可验收）

### 1. 可审计轨迹 — `trace`

每次执行产出结构化轨迹，不是黑盒：

```json
[{"step":1,"kind":"tool","action":["calculator","123*456+78"],
  "observation":"56166"},
 {"step":2,"kind":"final","reply":"..."}]
```

`kind` 取值：`tool` / `final` / `fix`（格式纠偏）/ `fallback`（降级）/ `nofmt`（格式不合规）/ `maxsteps`。

**这是「可验收交付」的审计基础** —— 政企采购要的不是"AI 能聊天"，是"我看得见它干了什么"。

### 2. 端侧可跑 — CPU 推理

| 模型 | 参数量 | 实测耗时 | 内存 |
|---|---|---|---|
| `qwen2.5:1.5b` | 1.5B | ~10s / 3 轮 | ~1GB |
| `qwen2.5:7b` | 7B | ~132s / 2 轮 | ~4.7GB |

模型自选、密钥自持、**数据不出机**。OpenAI 兼容 API 适配任意厂商（Ollama / Groq / 通义 / DeepSeek）。

### 3. 降级不崩 — 自适应容错

端侧小模型的三个真实坑（已在 sidecar 中解决）：

| 坑 | 现象 | SENTRA 的处理 |
|---|---|---|
| **超时** | 硬编码 60s，7B 单轮要 40–80s → 必 ReadTimeout | 按模型参数量级自适应超时（≤2B:180s / ≤8B:300s / >8B:600s）+ 退避重试 + 上下文收缩 |
| **格式遵循失败** | 小模型不输出 `Action: tool[arg]`，直接"自信地编答案" | 最多 2 次格式纠偏，**只给结构不给内容**（给内容会被逐字抄进答案） |
| **few-shot 污染** | 纠偏示例带具体答案 → 1.5B 把示例答案连年份一起抄（2026→2023） | 纠偏提示强制回指用户原问题 |
| **轨迹不可见** | `run()` 只返回最终答案，工具到底调没调看不见 | `trace` 全量暴露 |
| **降级链** | 连续两次不出 Action → 整轮崩 | 降级为直答并标记 `fallback`，不崩 |

---

## 二、架构

```
sentra/
├── main.py                 # 入口：多轮对话 + plan 规划模式
├── demo.py                 # 演示脚本（4 场景）
├── banner.svg
├── RESUME.md
├── docs/                   # ← 放 .txt/.md 文档，启用 RAG 知识库检索
└── sentra/
    ├── __init__.py
    ├── config.py           # 单一配置入口 + 日志
    ├── agent.py            # ★ SENTRAAgent：引擎+会话+画像+记忆+规划
    ├── core/
    │   ├── llm.py          # LLM 客户端（chat + stream）
    │   ├── tools.py        # 工具结构 + 注册表
    │   ├── session.py      # 短期记忆
    │   ├── agent.py        # ★ ReActAgent 引擎
    │   └── sidecar.py      # ★ 端侧适配层：超时/纠偏/trace/降级
    ├── modules/
    │   ├── profile.py      # ★ Profile 画像
    │   ├── memory.py       # ★ Memory 长期记忆
    │   └── planning.py     # ★ Planning 任务拆解 + 反思
    └── tools/
        ├── builtin.py      # 内置工具
        └── knowledge.py    # ★ RAG 知识库检索
```

**架构思想**：`system prompt = 人设段 + 记忆段 + 能力段(ReAct) + 工具清单`
每个模块只注入自己那一段，互不依赖、独立替换。

---

## 三、四大模块

| 模块 | 文件 | 职责 |
|---|---|---|
| Profile 画像 | `modules/profile.py` | 决定 SENTRA 是谁（人设 / 性格 / 风格 / 边界） |
| Memory 记忆 | `modules/memory.py` | 三层记忆，长期记忆 JSON 持久化 |
| Planning 规划 | `modules/planning.py` | 任务拆解 + 反思改进 |
| Action 行动 | `core/tools.py` + `tools/` | 9 个工具 + RAG 检索 |

### 两种执行模式

| 模式 | 命令 | 引擎 | 适用 |
|---|---|---|---|
| 对话 | 直接输入 | ReAct | 闲聊、简单问答、单步任务 |
| 规划 | `plan <任务>` | Plan-and-Execute + Reflexion | 复杂多步任务 |

### 9 个工具

`calculator` 计算 · `current_time` 时间 · `get_weather` 天气 · `read_file` 读文件 · `search_web` 联网搜索 · `get_http` 抓网页 · `save_memory` 记记忆 · `recall_memory` 忆记忆 · `search_docs` 知识库检索

---

## 四、快速开始

```bash
# 依赖
pip install -r requirements.txt

# 配置
copy .env.example .env        # 编辑 .env 填入 LLM_API_KEY / LLM_BASE_URL

# 运行
python main.py                # 交互对话
python demo.py                # 4 场景演示

# 端侧实测（Ollama）
ollama pull qwen2.5:1.5b
ollama pull qwen2.5:7b
```

### 用 sidecar（端侧 / 生产）

```python
import sys; sys.path.insert(0, ".")
from sentra.core.tools import ToolRegistry
from sentra.tools.builtin import register_builtin_tools
from sentra.core.sidecar import SidecarLLM, SidecarReActAgent

llm = SidecarLLM(model="qwen2.5:7b")
tools = ToolRegistry(); register_builtin_tools(tools)
eng = SidecarReActAgent(llm, tools)

ans = eng.run([
    {"role": "system", "content": "你是 SENTRA，简洁的中文助手。"},
    {"role": "user", "content": "现在几点？顺便算一下 123*456+78"},
], verbose=False)

print(ans)
print(eng.trace)          # ← 全量执行轨迹，可审计
print(eng.used_tools())   # ← 实际调用了哪些工具
```

---

## 五、给 AI 消费者（agent-native）

SENTRA 的三层供给形态：

| 包 | 给 AI 什么 | 出口 | 计价 |
|---|---|---|---|
| `sentra-mcp` | 事实型工具（垂直领域数据查询） | MCP Server → 任何 MCP 客户端 | Machine Pay 按次 |
| `sentra-skill` | 工作流（端侧部署诊断 / 数据核价） | Skill → 扣子 / WorkBuddy / 支付宝 Skill Pay | 买断或订阅 |
| `sentra-memory` | 可迁移记忆 schema（Profile / Memory / Planning 三层） | 包进任意 harness | 授权 / 部署费 |

**设计红线**：*绝不维护第二份「给 AI 专用」的精简内容*。索引层可重建（缓存不是资产），事实源只有一份。

---

## 六、升级方向

- 记忆检索 → 向量检索（embedding + ChromaDB）
- 知识库检索 → 向量语义匹配
- 接入 MCP 客户端（双向：agent 调工具 / 本地 agent 被外部调用）
- 工具 schema 版本化 + 契约测试

---

## 七、实测基线（2026-10-28，本机 CPU + Ollama）

| 场景 | 模型 | 事实正确 | 工具调用 | 轮数 | 耗时 |
|---|---|---|---|---|---|
| 时间 + 计算 | qwen2.5:1.5b | ⚠️ 计算错 | ❌ 未调用 | 3 | 10.2s |
| 时间 + 计算 | qwen2.5:7b | ⚠️ 计算错 | ❌ 未调用 | 2 | 132.1s |

**关键结论**：小模型在端侧会"自信地编答案"而不调工具 —— **事实正确性（F）与工具调用率（T）必须拆成两个独立轴判定**。
场景型交付要求 F 正确；审计型交付要求 F 和 T 都要。这正是 trace 存在的理由。

---

## Tests

```bash
python -m unittest discover -s tests -p "test_sidecar.py" -v
```

Offline: the LLM is a scripted fake, so it runs without Ollama or an API key. Covers the adaptive
timeout tiers, the arithmetic auto-policy, placeholder detection (allowlist + `[1]` references),
and the auditable trace (tool calls, `kind=final`, Action-over-Final priority, stuck-loop breaker).

---

## 🤝 贡献

欢迎提交 Issue 和 Pull Request。请先阅读 [**CONTRIBUTING.md**](./CONTRIBUTING.md) 了解贡献流程、提交规范与许可证说明。

本项目遵循 [**Contributor Covenant 行为准则**](./CODE_OF_CONDUCT.md)，参与即表示同意遵守。

---

## 📬 联系

- Mail: `jzc181068@gmail.com`
- Issue 和 PR: [github.com/zcj-dev/sentra](https://github.com/zcj-dev/sentra)

---

## 📄 许可证

本项目基于 [MIT 许可证](./LICENSE) 开源。

---

*版本：2026-10-28 v1.0 · SENTRA（原 MONENG）*
*定位：端侧智能体运行时 · agent-native 供给*
