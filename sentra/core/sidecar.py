"""
SENTRA 端侧适配层 (Sidecar) v2
=====================================================

v1 教训（本机实测踩出）：

1. **超时**：原 LLMClient 硬编码 timeout=60s。端侧 CPU 推理 7B 单轮要 40-80s，
   必然 ReadTimeout。需要按模型档位自适应超时 + 退避重试 + 上下文收缩。

2. **格式遵循失败**：小模型（1.5B）经常不输出 `Action: tool[arg]`，直接"自信地编答案"。

3. **few-shot 污染（v1 最隐蔽的坑）**：纠偏用的 few-shot 里带了具体答案
   （如"现在是 2026-10-28 22:31:36"），1.5B 直接把示例答案**逐字抄进最终回答**，
   连年份都抄错成 2023。→ 纠偏提示必须只给**结构**，不给**内容**，
   并且必须重新强调"回答用户的原问题"。

4. **轨迹不可见**：原 agent.run() 只返回最终答案文本，工具到底调没调完全不可见。
   → Sidecar 加 `trace`，这是「可验收交付」的审计基础。

5. **降级链**：小模型连续两次不出 Action → 不让整轮崩，降级为直答并标记。

这是《端侧 AI 私有化部署 SOP》里的中间件层，也是可售交付物的一部分。
"""
from __future__ import annotations

import re
import time

from sentra.config import Config
from sentra.core.agent import ReActAgent
from sentra.core.llm import LLMClient

# ── 纠偏提示：只给结构，不给内容 ──
FORMAT_FIX_TEMPLATE = (
    "格式不对。请严格二选一输出，不要解释、不要复述示例：\n"
    "A) 需要外部信息时：Action: 工具名[参数]\n"
    "B) 已经能回答时：Final Answer: 你的答案\n\n"
    "结构示例（内容仅供参考，绝对不要抄进你的答案）：\n"
    "Thought: <你的思考>\n"
    "Action: <工具名>[<参数>]\n"
    "Thought: <你的思考>\n"
    "Final Answer: <针对用户原问题的答案>\n\n"
    "现在请回到用户的原问题：{question}"
)

# ── 占位符残留检测 ──
# 端侧小模型常见病灶：把 Observation 里的 "[当前时间]" 这种占位符
# 原样复读进最终答案，而不是把真实观察值代入。
# 检测到残留 → 触发一次「代入纠偏」，强制模型用真实值重答。
PLACEHOLDER_PATTERN = re.compile(
    r"\[[^\[\]]{1,20}\]"          # [当前时间] [计算结果] [观察] ...
)
# 这些方括号内容是合法的（不是占位符），白名单放行
PLACEHOLDER_ALLOWLIST = {
    "note", "todo", "提醒", "说明", "注意", "示例", "参数", "示例代码",
}


def find_placeholders(text: str):
    """找出文本里疑似未代入的占位符，返回列表（已过滤白名单）。"""
    hits = []
    for m in PLACEHOLDER_PATTERN.findall(text or ""):
        core = m.strip("[]").strip()
        if not core or core.lower() in PLACEHOLDER_ALLOWLIST:
            continue
        # 纯数字/纯符号的方括号（如 [0]、[1]）通常是引用不是占位符
        if re.fullmatch(r"[\d\W]+", core):
            continue
        hits.append(m)
    return hits


# ── 代入纠偏提示 ──
SUBSTITUTION_FIX_TEMPLATE = (
    "你的答案里有未代入的占位符 {placeholders}。\n"
    "请把下面这些工具的真实输出直接代入答案后再回答，"
    "不要保留任何方括号占位符，不要输出「[当前时间]」这类字样。\n\n"
    "工具真实输出：\n{observations}\n\n"
    "用户原问题：{question}\n\n"
    "现在输出 Final Answer: <代入真实值后的完整答案>"
)

# ── 工具链未完成检测 ──
# 模型宣称"已经查过时间"但 trace 里没有对应工具调用 → 事实不可信。
# 触发一次「工具链核对」，强制补调。
TOOL_CHAIN_CHECK_TEMPLATE = (
    "你的回答里提到了需要工具查证的内容（如时间、计算、实时数据），"
    "但本次执行中没有对应的工具调用记录。\n"
    "请先输出 Action 调用相应工具拿到真实数据，再基于观察结果输出 Final Answer。\n\n"
    "用户原问题：{question}"
)

# 超时档位：按模型规模自适应
TIMEOUT_TIERS = [
    (2.0, 180),    # <=2B   20 tok/s, 很安全
    (8.0, 300),    # <=8B   5 tok/s, 单轮可能 60-120s
    (99.0, 600),   # >8B    更慢
]


def timeout_for(model: str) -> int:
    """按模型名推断参数量级，返回合适的超时秒数。"""
    m = model.lower()
    for pat in (r":(\d+(?:\.\d+)?)b", r"-(\d+(?:\.\d+)?)b"):
        hit = re.search(pat, m)
        if hit:
            size = float(hit.group(1))
            for cap, secs in TIMEOUT_TIERS:
                if size <= cap:
                    return secs
    if "1.5" in m:
        return 180
    if any(k in m for k in ("7b", "8b", "9b", "12b", "14b")):
        return 300
    return 600


class SidecarLLM(LLMClient):
    """带自适应超时 + 轻量重试的 LLM 客户端。"""

    def __init__(self, base_url=None, api_key=None, model=None, retries=2):
        super().__init__(base_url=base_url, api_key=api_key, model=model)
        self.timeout = timeout_for(self.model)
        self.retries = retries
        self.stats = {"calls": 0, "timeouts": 0, "retries": 0, "total_seconds": 0.0}

    def chat(self, messages, temperature=None, max_tokens=1024):
        import requests

        last_err = None
        for attempt in range(self.retries + 1):
            t0 = time.time()
            self.stats["calls"] += 1
            try:
                resp = requests.post(
                    f"{self.base_url}/chat/completions",
                    json=self._payload(messages, temperature, max_tokens),
                    headers=self._headers(),
                    timeout=self.timeout,
                )
                if resp.status_code != 200:
                    raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
                self.stats["total_seconds"] += time.time() - t0
                return resp.json()["choices"][0]["message"]["content"]
            except Exception as e:  # noqa: BLE001
                last_err = e
                msg = str(e).lower()
                if "timed out" in msg or "timeout" in msg:
                    self.stats["timeouts"] += 1
                self.stats["total_seconds"] += time.time() - t0
                if attempt < self.retries:
                    self.stats["retries"] += 1
                    time.sleep(2 * (attempt + 1))
                    # 端侧 ctx 大时更容易超时 → 收缩上下文
                    if len(messages) > 6:
                        messages = messages[:2] + messages[-4:]
        raise last_err


class SidecarReActAgent(ReActAgent):
    """加「格式纠偏 + 轨迹审计 + 降级」的 ReAct 引擎。

    trace 结构（可验收交付的审计基础）：
        [{"step":1, "reply":..., "action":("name","arg")|None,
          "observation":..., "kind":"tool"|"final"|"fix"|"fallback"}]
    """

    def __init__(self, llm, tools, max_format_fix=2, max_substitution_fix=1):
        super().__init__(llm, tools)
        self.max_format_fix = max_format_fix
        self.max_substitution_fix = max_substitution_fix
        self.format_fixes = 0
        self.substitution_fixes = 0
        self.fallback_answers = 0
        self.trace = []

    def run(self, messages, verbose=True):
        working = list(messages)
        self.trace = []
        fix_count = 0
        sub_count = 0
        no_action_streak = 0
        # 找回用户原问题，用于纠偏提示
        user_q = next((m["content"] for m in reversed(messages)
                       if m.get("role") == "user"), "")

        for step in range(1, Config.MAX_STEPS + 1):
            reply = self.llm.chat(working)
            if verbose:
                print(f"\n--- 第 {step} 轮 ---")
                print(reply)

            if "Final Answer:" in reply:
                final = self._extract_final(reply)

                # ── 防线 1：占位符残留 ──
                # 模型把 Observation 里的 [当前时间] 原样复读进答案 → 触发代入纠偏
                ph = find_placeholders(final)
                if ph and sub_count < self.max_substitution_fix:
                    sub_count += 1
                    self.substitution_fixes += 1
                    obs = "\n".join(
                        f"- {t['action'][0]}[{t['action'][1]}] => {t['observation']}"
                        for t in self.trace if t.get("kind") == "tool" and t.get("action")
                    )
                    self.trace.append({"step": step, "kind": "subst",
                                       "reply": reply, "action": None,
                                       "observation": None})
                    working.append({"role": "assistant", "content": reply})
                    working.append({
                        "role": "user",
                        "content": SUBSTITUTION_FIX_TEMPLATE.format(
                            placeholders="、".join(ph),
                            observations=obs or "（无工具输出，请自行调用工具）",
                            question=user_q,
                        ),
                    })
                    continue

                # ── 防线 2：工具链未完成 ──
                # 答案提到需要查证的内容，但本次没有任何工具调用 → 触发核对
                if self._needs_tool_but_none(final) and not self._has_tool_call():
                    self.trace.append({"step": step, "kind": "toolfix",
                                       "reply": reply, "action": None,
                                       "observation": None})
                    working.append({"role": "assistant", "content": reply})
                    working.append({
                        "role": "user",
                        "content": TOOL_CHAIN_CHECK_TEMPLATE.format(question=user_q),
                    })
                    continue

                self.trace.append({"step": step, "kind": "final",
                                   "reply": reply, "action": None,
                                   "observation": None})
                return final


            action = self._extract_action(reply)
            if action is None:
                no_action_streak += 1
                self.trace.append({"step": step, "kind": "nofmt", "reply": reply,
                                   "action": None, "observation": None})
                if fix_count < self.max_format_fix:
                    fix_count += 1
                    self.format_fixes += 1
                    working.append({"role": "assistant", "content": reply})
                    working.append({
                        "role": "user",
                        "content": FORMAT_FIX_TEMPLATE.format(question=user_q),
                    })
                    continue
                if no_action_streak >= 2:
                    # 降级：不让整轮崩，但明确标记
                    self.fallback_answers += 1
                    self.trace.append({"step": step, "kind": "fallback",
                                       "reply": reply, "action": None,
                                       "observation": None})
                    return reply.strip()
            else:
                no_action_streak = 0

            tool_name, arg = action
            observation = self.tools.call(tool_name, arg)
            self.trace.append({"step": step, "kind": "tool", "reply": reply,
                               "action": [tool_name, arg],
                               "observation": observation})
            if verbose:
                print(f"Observation: {observation}")

            working.append({"role": "assistant", "content": reply})
            working.append({"role": "user",
                            "content": f"Observation: {observation}"})

        self.trace.append({"step": Config.MAX_STEPS, "kind": "maxsteps",
                           "reply": None, "action": None, "observation": None})
        return "（达到最大步数仍未完成，请尝试简化问题或增加 MAX_STEPS）"

    def used_tools(self):
        """本轮真正调用过的工具名列表（审计用）。"""
        return [t["action"][0] for t in self.trace if t.get("kind") == "tool" and t.get("action")]

    def _has_tool_call(self):
        """本轮是否真的调用过工具。"""
        return any(t.get("kind") == "tool" for t in self.trace)

    @staticmethod
    def _needs_tool_but_none(text: str):
        """答案里出现了「需要查证」类信号，但结果不可信。

        只检测明确的时间/日期表述——这是最容易被模型幻觉的高频项。
        宁可多触发一次核对，也不要放过一个假时间。
        """
        if not text:
            return False
        signals = [
            r"\d{4}\s*年",           # 2026年
            r"\d{1,2}\s*:\s*\d{2}",  # 14:30
            r"(现在|目前|当前)\s*(是|为)?\s*(今天|时间|几点)",
            r"实时|最新|今天\s*的",
        ]
        return any(re.search(p, text) for p in signals)

