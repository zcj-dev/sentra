<div align="center">

# SENTRA · Edge AI Agent Runtime

[![GitHub release](https://img.shields.io/github/v/release/zcj-dev/sentra)](https://github.com/zcj-dev/sentra/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/zcj-dev/sentra/ci.yml)](https://github.com/zcj-dev/sentra/actions/workflows/ci.yml)
[![Secret Scan](https://img.shields.io/github/actions/workflow/status/zcj-dev/sentra/secret-scan.yml)](https://github.com/zcj-dev/sentra/actions/workflows/secret-scan.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Deps](https://img.shields.io/badge/deps-requests%20%2B%20dotenv-lightgrey)

</div>

---

> Give AI "hands" and "memory" — not a chat box for humans, but a runtime for agents to call.

SENTRA is a **hand-written** agent runtime from scratch: ReAct loop engine + three-tier memory + task planning and reflection, runs on edge CPU, with **fully auditable execution traces**.

> **Why a runtime, not an app?**
> The reality of Oct 2026: llms.txt-style "AI-friendly" pages have 97% zero requests (Ahrefs analysis of 137,210 domains).
> What agents actually consume is three things — **tools (MCP/Skill)**, **memory (persistable schema)**, and **auditable execution traces**.
> SENTRA delivers exactly these three.

---

## 1. Three Core Capabilities (all verifiable)

### 1. Auditable trace — `trace`

Every execution produces a structured trace, not a black box:

```json
[{"step":1,"kind":"tool","action":["calculator","123*456+78"],
  "observation":"56166"},
 {"step":2,"kind":"final","reply":"..."}]
```

`kind` takes: `tool` / `final` / `fix` (format correction) / `fallback` (degradation) / `nofmt` (format non-compliant) / `maxsteps`.

**This is the audit foundation for "verifiable delivery"** — enterprise procurement wants not "AI can chat", but "I can see what it did".

### 2. Edge-runnable — CPU inference

| Model | Params | Measured time | Memory |
|---|---|---|---|
| `qwen2.5:1.5b` | 1.5B | ~10s / 3 turns | ~1GB |
| `qwen2.5:7b` | 7B | ~132s / 2 turns | ~4.7GB |

Model self-selected, keys self-held, **data stays on device**. OpenAI-compatible API adapts to any vendor (Ollama / Groq / Tongyi / DeepSeek).

### 3. Degrade without crashing — adaptive fault tolerance

Three real pitfalls of edge small models (solved in sidecar):

| Pitfall | Symptom | SENTRA's handling |
|---|---|---|
| **Timeout** | Hardcoded 60s, 7B single turn takes 40–80s → ReadTimeout | Adaptive timeout by model size (≤2B:180s / ≤8B:300s / >8B:600s) + backoff retry + context shrink |
| **Format compliance failure** | Small model doesn't output `Action: tool[arg]`, confidently fabricates answers | Up to 2 format corrections, **structure only, no content** (content gets copied verbatim into answers) |
| **few-shot contamination** | Correction examples carry concrete answers → 1.5B copies example answers including years (2026→2023) | Correction prompts force reference to the user's original question |
| **Invisible trace** | `run()` returns only the final answer, tool calls unseen | `trace` fully exposed |
| **Degradation chain** | Two consecutive no-Action → whole round crashes | Degrade to direct answer marked `fallback`, no crash |

---

## 2. Architecture

```
sentra/
├── main.py                 # entry: multi-turn chat + plan mode
├── demo.py                 # demo script (4 scenes)
├── banner.svg
├── RESUME.md
├── docs/                   # place .txt/.md docs, enable RAG knowledge base
└── sentra/
    ├── __init__.py
    ├── config.py           # single config entry + logging
    ├── agent.py            # ★ SENTRAAgent: engine + session + profile + memory + planning
    ├── core/
    │   ├── llm.py          # LLM client (chat + stream)
    │   ├── tools.py        # tool structure + registry
    │   ├── session.py      # short-term memory
    │   ├── agent.py        # ★ ReActAgent engine
    │   └── sidecar.py      # ★ edge adaptation layer: timeout / correction / trace / degradation
    ├── modules/
    │   ├── profile.py      # ★ Profile persona
    │   ├── memory.py       # ★ Memory long-term memory
    │   └── planning.py     # ★ Planning task decomposition + reflection
    └── tools/
        ├── builtin.py      # built-in tools
        └── knowledge.py    # ★ RAG knowledge base retrieval
```

**Architecture idea**: `system prompt = persona section + memory section + capability section (ReAct) + tool list`
Each module injects only its own section, independent and replaceable.

---

## 3. Four Modules

| Module | File | Responsibility |
|---|---|---|
| Profile | `modules/profile.py` | who SENTRA is (persona / personality / style / boundary) |
| Memory | `modules/memory.py` | three-tier memory, long-term memory JSON persistence |
| Planning | `modules/planning.py` | task decomposition + reflection improvement |
| Action | `core/tools.py` + `tools/` | 9 tools + RAG retrieval |

### Two execution modes

| Mode | Command | Engine | Applicable |
|---|---|---|---|
| Chat | plain input | ReAct | casual chat, simple Q&A, single-step tasks |
| Plan | `plan <task>` | Plan-and-Execute + Reflexion | complex multi-step tasks |

### 9 tools

`calculator` · `current_time` · `get_weather` · `read_file` · `search_web` · `get_http` · `save_memory` · `recall_memory` · `search_docs`

---

## 4. Quick Start

```bash
# Dependencies
pip install -r requirements.txt

# Configuration
copy .env.example .env   # edit .env to fill in LLM_API_KEY / LLM_BASE_URL

# Run
python main.py           # interactive chat
python demo.py           # 4-scene demo

# Edge real test (Ollama)
ollama pull qwen2.5:1.5b
ollama pull qwen2.5:7b
```

### Use sidecar (edge / production)

```python
import sys; sys.path.insert(0, ".")
from sentra.core.tools import ToolRegistry
from sentra.tools.builtin import register_builtin_tools
from sentra.core.sidecar import SidecarLLM, SidecarReActAgent

llm = SidecarLLM(model="qwen2.5:7b")
tools = ToolRegistry(); register_builtin_tools(tools)
eng = SidecarReActAgent(llm, tools)

ans = eng.run([
    {"role": "system", "content": "You are SENTRA, a concise Chinese assistant."},
    {"role": "user", "content": "What time is it? Also calculate 123*456+78"},
], verbose=False)

print(ans)
print(eng.trace)          # ← full execution trace, auditable
print(eng.used_tools())   # ← which tools were actually called
```

---

## 5. For AI Consumers (agent-native)

SENTRA's three-layer supply form:

| Package | What AI gets | Exit | Pricing |
|---|---|---|---|
| `sentra-mcp` | Factual tools (vertical domain data query) | MCP Server → any MCP client | Machine Pay per call |
| `sentra-skill` | Workflows (edge deployment diagnosis / data pricing) | Skill → Coze / WorkBuddy / Alipay Skill Pay | buyout or subscription |
| `sentra-memory` | Migratable memory schema (Profile / Memory / Planning three tiers) | bundled into any harness | licensing / deployment fee |

**Design red line**: *never maintain a second "AI-exclusive" simplified content*. Index layer can be rebuilt (cache is not an asset), source of truth is only one.

---

## 6. Upgrade Direction

- Memory retrieval → vector retrieval (embedding + ChromaDB)
- Knowledge base retrieval → vector semantic matching
- Connect MCP client (bidirectional: agent calls tools / local agent called externally)
- Tool schema versioning + contract testing

---

## 7. Measured Baseline (2026-10-28, local CPU + Ollama)

| Scenario | Model | Factual | Tool calls | Turns | Time |
|---|---|---|---|---|---|
| Time + Calc | qwen2.5:1.5b | ⚠️ calc wrong | ❌ not called | 3 | 10.2s |
| Time + Calc | qwen2.5:7b | ⚠️ calc wrong | ❌ not called | 2 | 132.1s |

**Key conclusion**: Small models on edge "confidently fabricate answers" without calling tools — **factual correctness (F) and tool call rate (T) must be judged on two independent axes**.
Scenario delivery requires F correct; audit delivery requires both F and T. That's exactly why `trace` exists.

---

## Tests

```bash
python -m unittest discover -s tests -p "test_sidecar.py" -v
```

Offline: the LLM is a scripted fake, so it runs without Ollama or an API key. Covers adaptive timeout tiers, arithmetic auto-policy, placeholder detection (allowlist + `[1]` references), and auditable trace (tool calls, `kind=final`, Action-over-Final priority, stuck-loop breaker).

---

## 🤝 Contributing

Bug reports and Pull Requests are welcome. Please read [**CONTRIBUTING.md**](./CONTRIBUTING.md) for the contribution workflow, commit style, and license.

This project follows the [**Contributor Covenant Code of Conduct**](./CODE_OF_CONDUCT.md). By participating, you agree to uphold it.

---

## 📬 Contact

- Mail: `jzc181068@gmail.com`
- Issues and PRs: [github.com/zcj-dev/sentra](https://github.com/zcj-dev/sentra)

---

## 📄 License

This project is licensed under the [MIT License](./LICENSE).

---

*Version: 2026-10-28 v1.0 · SENTRA (formerly MONENG)*
*Positioning: edge agent runtime · agent-native supply*
