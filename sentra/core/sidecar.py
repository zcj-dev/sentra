"""
SENTRA 端侧适配层 (Sidecar) v3
=====================================================
本文件是 v2 与 v3 的合并版：把根目录 alita_sidecar.py（v3，五项修复）
与包内原 sidecar.py（v2，占位符防线 + 代入纠偏）合并为单一事实源。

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

v3 新增五项修复（2026-10-29 验收实测踩出）：

   ① Action 优先于 Final Answer
      原生逻辑「先看 Final Answer, 有就 return」→ 模型同轮双出时 Action 被丢弃
   ② 重复动作熔断（stuck）
      修复①的副作用：小模型每轮重复输出 Action → 永不终止
   ③ 连续观测失败熔断（error_streak）
      工具报错后小模型原地打转到 maxsteps
   ④ 框架级工具策略（policy）
      小模型无法可靠自主发起正确工具调用 → 由框架取数注入权威上下文
   ⑤ 策略命中后锁定工具（policy_tool_lock）
      模型拿到权威数据后仍多调一次工具 → 失败 → 熔断 → 把正确答案一起丢掉

v2 保留的两道防线（与 v3 不冲突）：

   防线 A：占位符残留检测 + 代入纠偏
      模型把 Observation 里的 "[当前时间]" 原样复读进答案 → 触发代入纠偏
   防线 B：工具链未完成检测
      答案提到需要查证的内容，但 trace 里没有对应工具调用 → 强制补调

熔断的黄金法则：**熔断的目的是「停止无效循环」，不是「丢弃已有成果」。**
"""
from __future__ import annotations

import re
import time
from collections import namedtuple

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

# ── 框架级权威数据注入模板 ──
GROUND_TRUTH_TEMPLATE = (
    "## 本地权威数据（框架已替你查证，直接据此作答）\n\n"
    "{blocks}\n\n"
    "以上内容由框架调用本地工具直接读取所得，**优先于你的记忆与推测**。"
    "回答时必须使用上面的原始数值，不要自行推算或套用常识。"
    "\n\n"
    "**作答约束**：\n"
    "- 必须说明答案依据的是「本地知识库」，不得声称来自互联网搜索或外部网页\n"
    "- 不得使用未在上面出现过的来源描述（如「根据搜索结果」「根据网上资料」）\n"
    "- 如果上面某个来源读取失败，**直接忽略它**，只依据成功读取的来源作答"
)

# ── 占位符残留检测 ──
# 端侧小模型常见病灶：把 Observation 里的 "[当前时间]" 这种占位符
# 原样复读进最终答案，而不是把真实观察值代入。
PLACEHOLDER_PATTERN = re.compile(r"\[[^\[\]]{1,20}\]")
PLACEHOLDER_ALLOWLIST = {
    "note", "todo", "提醒", "说明", "注意", "示例", "参数", "示例代码",
}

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
TOOL_CHAIN_CHECK_TEMPLATE = (
    "你的回答里提到了需要工具查证的内容（如时间、计算、实时数据），"
    "但本次执行中没有对应的工具调用记录。\n"
    "请先输出 Action 调用相应工具拿到真实数据，再基于观察结果输出 Final Answer。\n\n"
    "用户原问题：{question}"
)

# ── 工具策略：框架级确定性保障 ──
# 端侧 Agent 的可靠性不能建在「模型自觉调工具」上。
# 交付方知道每个场景的权威数据源是什么，那就由框架去取，
# 把结果作为「本地权威数据」注入上下文，模型只负责基于事实组织语言。
ToolPolicy = namedtuple("ToolPolicy", ["name", "trigger", "calls"])

# ── 自动工具策略：从问题里识别「必须查证」的模式 ────────────────
# 2026-10-29 D1 实测暴露的病灶：
#   模型第 1 轮同时输出 `Action: current_time[]` + `Final Answer: 25`
#   框架按「Action 优先」执行了 current_time → 拿到 2026-10-29 05:41:27
#   但第 2 轮模型只说「当前时间是 2026年10月29日」——**把 100/4=25 整段忘了**
#
# 根因：多轮工具链里，模型「拿到第一个 observation 后就认为任务已完成」。
# 靠提示词纠正 1.5B 不可靠 → 由框架把确定性的部分直接算好。
#
# 下面是两个可泛化的识别模式（不是针对某道题的硬编码）：
#   时间信号：现在几点 / 当前时间 / 今天几号 ...
#   算术表达式：100/4、3*(4+5)、12 × 5 ...
# 命中即由框架预先取数，作为「本地权威数据」注入。

TIME_SIGNALS = (
    "现在几点", "几点了", "当前时间", "现在的时间", "现在时间",
    "今天几号", "今天日期", "当前日期", "现在日期", "此刻",
)

# 算术表达式：
#   atom = 数字 或 括号表达式
#   expr = atom (运算符 atom)+      ← 至少一个运算符
#   减号必须带空格（排除 "2026-10-29" / "6000-8000 元/月" 这类日期与区间）
#   × ÷ x * / + 无条件可识别
_ATOM = r"(?:\d+(?:\.\d+)?|\([^()]*\))"
_OP = r"(?:\+|×|x|\*|÷|/|\s-\s)"
_ARITH_PATTERN = re.compile(
    rf"{_ATOM}\s*(?:{_OP}\s*{_ATOM})+"
)

# 计算意图词 —— 分两级：
#   STRONG：明确在要求计算 → 减号也允许（"300-200 是多少"）
#   WEAK  ：只是问数值     → 只允许强运算符（避免 "工资 6000-8000 元/月" 误判）
# 必须同时命中「有算式」和「有计算意图」才预取，
# 否则 "i5-10400 / 16GB 内存" 这类规格描述会被误判成除法。
CALC_CUES_STRONG = (
    "计算", "算一下", "算下", "算一算", "算出", "算个", "算得", "等于",
    "再算", "重算", "算出来", "加起来", "相加", "相乘", "相除",
    "乘以", "除以", "求值", "等于多少",
)
CALC_CUES_WEAK = ("是多少", "得多少", "多少")

# 强运算符：出现即可识别
_STRONG_OP = r"(?:\+|×|x|\*|÷|/)"
# 弱运算符：减号（必须带空格）
_WEAK_OP = r"(?:\s-\s)"

_ATOM = r"(?:\d+(?:\.\d+)?|\([^()]*\))"
_ARITH_STRONG = re.compile(rf"{_ATOM}\s*(?:{_STRONG_OP}\s*{_ATOM})+")
_ARITH_WEAK = re.compile(rf"{_ATOM}\s*(?:{_STRONG_OP}|{_WEAK_OP})\s*{_ATOM}+")


def _detect_arithmetic(question: str):
    """从问题里抽出算术表达式，标准化成 calculator 能算的写法。

    双重条件：既要有算式，又要有计算意图词 —— 避免把
    "i5-10400 / 16GB 内存"、"工资 6000-8000 元/月" 误判为算式。
    """
    if not question:
        return None
    strong = any(cue in question for cue in CALC_CUES_STRONG)
    weak = any(cue in question for cue in CALC_CUES_WEAK)
    if not (strong or weak):
        return None

    pattern = _ARITH_STRONG if strong else _ARITH_WEAK
    best = None
    for m in pattern.finditer(question):
        expr = m.group(0).strip()
        if not re.search(r"[+×x*/÷]|\s-\s", expr):
            continue
        # 标准化：中文乘号 → *，全角斜杠 → /
        expr = expr.replace("×", "*").replace("x", "*").replace("÷", "/")
        expr = re.sub(r"\s+", " ", expr).strip()
        if best is None or len(expr) > len(best):
            best = expr
    return best


def auto_policy_for(question: str):
    """从用户问题自动推导框架级工具策略。

    返回 ToolPolicy 或 None。命中即为「确定性可预取」的部分，
    由框架先取数，模型只负责基于事实组织语言。
    """
    q = question or ""
    calls = []

    if any(s in q for s in TIME_SIGNALS):
        calls.append(("current_time", ""))

    expr = _detect_arithmetic(q)
    if expr:
        calls.append(("calculator", expr))

    if not calls:
        return None
    name = "+".join(t for t, _ in calls)
    return ToolPolicy(name=f"auto:{name}", trigger=(), calls=calls)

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


# 工具观测失败的特征串 —— 用于连续失败熔断
ERROR_MARKERS = (
    "错误：", "错误:", "读取失败", "文件不存在", "不是文件",
    "文件超过", "没有找到", "失败", "error", "exception",
)


def _is_error_observation(observation) -> bool:
    """判断一次工具观测是否为失败返回。"""
    if observation is None:
        return True
    text = str(observation).strip().lower()
    if not text:
        return True
    return any(m.lower() in text for m in ERROR_MARKERS)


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
    """加「格式纠偏 + 轨迹审计 + 降级 + 五项框架级修复」的 ReAct 引擎。

    trace 结构（可验收交付的审计基础）：
        [{"step":1, "reply":..., "action":("name","arg")|None,
          "observation":..., "kind":"tool"|"final"|"fix"|"fallback"}]
    """

    def __init__(self, llm, tools, max_format_fix=2, max_substitution_fix=1,
                 max_policy_retry=2, policies=None, flags=None):
        super().__init__(llm, tools)
        self.max_format_fix = max_format_fix
        self.max_substitution_fix = max_substitution_fix
        self.max_policy_retry = max_policy_retry
        self.policy_retry = 0
        self.format_fixes = 0
        self.substitution_fixes = 0
        self.fallback_answers = 0
        self.trace = []
        # 工具策略：框架级确定性保障（见 ToolPolicy 注释）
        self.policies = list(policies or [])
        self.policy_hits = 0
        # 框架预取成功的权威数据（供最终答案合成用）
        self.policy_observations = []
        # 消融开关（默认全开）：用于量化每项修复的独立贡献
        self.flags = {
            "action_priority": True,
            "stuck_guard": True,
            "error_guard": True,
            "policy": True,
            "policy_tool_lock": True,
            "auto_policy": True,
        }
        if flags:
            self.flags.update(flags)

    # ── 工具策略 ────────────────────────────────────────────────
    def _match_policy(self, question: str):
        """按关键词匹配工具策略，返回命中的 ToolPolicy 或 None。"""
        q = (question or "").lower()
        for p in self.policies:
            if any(k.lower() in q for k in p.trigger):
                return p
        return None

    def _run_policy(self, policy, question: str) -> str:
        """执行策略指定的工具调用，把结果拼成「本地权威数据」区块。

        返回注入上下文的内容字符串；若全部失败则返回空串（走原生 ReAct）。

        只注入**成功读取**的来源 —— 失败信息不进入上下文：
          模型看到「读取失败」这类噪声，容易转而去调别的工具（实测 S2
          调 search_web 报错，答案里却写「根据互联网搜索结果」），
          或者在答案里编造来源。失败信息保留在 trace 里供审计即可。
        """
        blocks = []
        for tool_name, arg in policy.calls:
            observation = self.tools.call(tool_name, arg)
            failed = _is_error_observation(observation)
            self.trace.append({
                "step": 0, "kind": "policy_tool", "reply": None,
                "action": [tool_name, arg], "observation": observation,
                "ok": not failed,
                "note": ("框架级工具策略执行（未依赖模型自主发起）"
                         + ("；读取失败，未注入上下文" if failed else "")),
            })
            if not failed:
                self.policy_observations.append((tool_name, arg, observation))
                blocks.append(f"### 来源：{tool_name}\n```\n{str(observation)[:4000]}\n```")
        if not blocks:
            return ""
        return GROUND_TRUTH_TEMPLATE.format(blocks="\n\n".join(blocks))

    def _best_available_final(self, working, reply=None):
        """从当前回复或历史上下文里找回「模型已经给出的可用答案」。

        消融实验（2026-10-29）暴露的架构冲突：
          G4(全开) F=50%  <  G5(仅策略) F=100%
        根因:框架策略已注入权威数据后,模型仍会多余地调一次外部工具
          (如 search_web),该工具失败 → error_guard 熔断 → **把本已正确的
          答案一起丢掉**,最终返回一句错误提示。

        → 熔断的目的是「停止无效循环」,不是「丢弃已有成果」。
          所以熔断时必须回头找:模型在失败工具那一步的同一轮里,
          其实已经写出了正确的 Final Answer。
        """
        # 1) 当前回复里的 Final Answer
        if reply and "Final Answer:" in reply:
            return self._clean_final(reply)
        # 2) 历史上下文里最近的 Final Answer（跳过 system/user 角色）
        for m in reversed(working or []):
            if m.get("role") == "assistant":
                content = m.get("content") or ""
                if "Final Answer:" in content:
                    return self._clean_final(content)
        return None

    def _compose_authoritative_answer(self, policy_observations, model_answer):
        """把框架预取的权威数据与模型答案合成一份**完整**答案。

        2026-10-29 D1 实测：1.5B 拿到「时间 + 计算结果」两份权威数据后，
        连续两轮都只输出「当前时间为…」——**把 100/4=25 整段丢了**。
        提示词层面的「必须覆盖每一项」约束对它无效。

        → 结论：确定性数据不该指望模型复述，应该由框架直接呈现在答案里。
          模型答案作为**解读与说明**，框架数据作为**事实主体**。

        返回 (最终答案, 是否缺项)。
        缺项判断是**按值覆盖**而非按工具数：
          - C1「计算结果是 27」已包含 calculator 的 27 → 判定覆盖 → 直接采纳
          - D1「当前时间为…」不含 25 → 判定缺项 → 要求模型重答
        """
        if not policy_observations:
            return model_answer, False

        def covered(obs, ans) -> bool:
            """权威数据的**值**是否已出现在模型答案里。"""
            s = str(obs)
            # 取等号右侧的值（"100/4 = 25.0" → "25.0"）
            core = s.split("=")[-1].strip() if "=" in s else s
            if not core:
                return True
            if core in ans:
                return True
            # 数值等价：25.0 vs 25
            try:
                num = float(core)
                # 答案里出现同值（整数形式或带小数形式）即算覆盖
                for form in (str(int(num)) if num == int(num) else None,
                             str(num), core):
                    if form and form in ans:
                        return True
            except ValueError:
                pass
            # 时间值：2026-10-29 05:51:31 → 只要日期或时分部分出现
            if re.match(r"\d{4}-\d{2}-\d{2}", core):
                date_part, _, time_part = core.partition(" ")
                if date_part in ans:
                    return True
                if time_part:
                    hhmm = time_part[:5]
                    if hhmm in ans or time_part[:8] in ans:
                        return True
            return False

        ans = (model_answer or "").strip()
        missing = [(t, a, o) for t, a, o in policy_observations if not covered(o, ans)]
        if not missing:
            return ans, False
        if not ans:
            facts = "\n".join(f"- {t} → {o}" for t, a, o in policy_observations)
            return "已获取本地权威数据：\n" + facts, False
        # 模型答案有缺项 → 交给调用方决定是否要求重答
        return ans, True

    def _append_authoritative_facts(self, model_answer, policy_observations):
        """把模型答案里缺失的权威数据直接补进答案（框架兜底，不指望模型复述）。"""
        ans = (model_answer or "").strip()
        facts = []
        for tool_name, arg, obs in policy_observations:
            core = str(obs).split("=")[-1].strip() if "=" in str(obs) else str(obs)
            if core and core not in ans:
                facts.append(f"- {tool_name} → {obs}")
        if not facts:
            return ans
        return ans + "\n\n补充（框架实测数据）：\n" + "\n".join(facts)

    def run(self, messages, verbose=True):
        working = list(messages)
        self.trace = []
        self.policy_observations = []
        self.policy_retry = 0
        fix_count = 0
        sub_count = 0
        no_action_streak = 0
        error_streak = 0          # 连续观测失败次数
        last_action = None        # 上一轮实际执行的 (tool, arg)
        last_obs_fed = False      # 上一轮的 observation 是否已回喂给模型
        # 找回用户原问题，用于纠偏提示
        user_q = next((m["content"] for m in reversed(messages)
                       if m.get("role") == "user"), "")

        # ── v3 关键修复 ④：框架级工具策略（确定性保障）────────────
        policy = self._match_policy(user_q) if self.flags.get("policy", True) else None
        # 自动策略：显式策略优先；没有显式策略时，从问题里自动识别
        # 「必须查证」的模式（时间 / 算术），由框架先取数。
        auto_policy = None
        if policy is None and self.flags.get("auto_policy", True):
            auto_policy = auto_policy_for(user_q)
        effective_policy = policy or auto_policy
        if effective_policy is not None:
            ground_truth = self._run_policy(effective_policy, user_q)
            if ground_truth:
                self.policy_hits += 1
                # 注入到 system prompt 末尾（权威度最高的上下文位置）
                working[0] = {
                    "role": working[0].get("role", "system"),
                    "content": working[0].get("content", "") + "\n\n" + ground_truth,
                }
                # 关键约束:权威数据已就位时,**禁止模型再发起外部工具调用**。
                working[0] = {
                    "role": working[0].get("role", "system"),
                    "content": working[0].get("content", "")
                    + "\n\n**工具调用约束**：上述本地权威数据已包含回答所需事实。"
                              "**请直接基于它输出 Final Answer，不要再调用任何工具。**"
                              "\n\n**作答完整性约束**：你的回答必须覆盖用户问题里的"
                              "**每一个**要求（例如既问时间又问计算，就必须同时给出两项），"
                              "不得只回答其中一项就收尾。",
                }
                if verbose:
                    print(f"\n[框架策略] 已注入本地权威数据 · policy={effective_policy.name}"
                          f" · 已禁止后续工具调用")

        for step in range(1, Config.MAX_STEPS + 1):
            reply = self.llm.chat(working)
            if verbose:
                print(f"\n--- 第 {step} 轮 ---")
                print(reply)

            # ── v3 关键修复 ①：Action 优先于 Final Answer ───────────
            # 原生 ALITA 的判断顺序是「先看 Final Answer, 有就 return」,
            # 于是当模型**同时**输出 Action 和 Final Answer 时（端侧小模型的
            # 典型输出格式）,Action 被整条丢弃 → 工具从未被调用 → 模型只能
            # 用「猜」的答案收尾。
            action = self._extract_action(reply)
            has_final = "Final Answer:" in reply

            # ── v3 关键修复 ⑤：策略命中后拦截模型的多余工具调用 ───
            if (action is not None and effective_policy is not None and self.policy_hits
                    and self.flags.get("policy_tool_lock", True)):
                # ⚠️ 2026-10-29 D1/C1 实测踩到的两个坑：
                #
                #   坑 1（D1 漏项）：模型同轮输出 `Action: current_time[]` +
                #     `Final Answer: 当前时间为…` —— 这个 Final Answer
                #     **只答了时间，漏掉了「再算 100/4」这一半**。
                #     框架两个数据都取到了，答案却缺一半。
                #
                #   坑 2（C1 死循环）：如果对「半成品答案」一律要求重答，
                #     模型会每轮重复输出同一个 Action → 永不终止 → maxsteps。
                #     实测 C1「计算结果是 27」其实**已经覆盖**了 calculator 的值，
                #     只是它同时又输出了 Action 行。
                #
                # → 正确判据是**覆盖度**，不是「有没有 Action」：
                #     模型答案已包含全部权威数据的值 → 直接采纳（不再重问）
                #     缺项 → 要求重答（最多 2 次，仍缺则由框架补齐）
                if has_final:
                    candidate = self._clean_final(reply)
                    composed, has_gap = self._compose_authoritative_answer(
                        self.policy_observations, candidate)
                    if not has_gap:
                        self.trace.append({
                            "step": step, "kind": "policy_lock_resolved",
                            "reply": reply, "action": [action[0], action[1]],
                            "observation": None,
                            "note": "框架策略已提供权威数据；模型答案已覆盖全部权威值，"
                                    "直接采纳其 Final Answer"})
                        return composed
                    # 有缺项：要求重答，但设上限，避免死循环
                    if self.policy_retry < self.max_policy_retry:
                        self.policy_retry += 1
                        self.trace.append({
                            "step": step, "kind": "policy_lock",
                            "reply": reply, "action": [action[0], action[1]],
                            "observation": None,
                            "note": f"框架策略已提供权威数据，但模型答案缺项"
                                    f"（第 {self.policy_retry} 次要求重答）；"
                                    f"不采纳半成品 Final Answer"})
                        working.append({"role": "assistant", "content": reply})
                        working.append({
                            "role": "user",
                            "content": "本地权威数据已在上方给出。"
                                       "请**不要调用工具**，直接基于该数据输出 Final Answer。"
                                       "\n**必须覆盖用户问题里的每一项要求**，"
                                       "不得只回答其中一项。",
                        })
                        continue
                    # 重答次数用尽 → 由框架直接把缺的数据补进答案
                    self.trace.append({
                        "step": step, "kind": "policy_lock_exhausted",
                        "reply": reply, "action": [action[0], action[1]],
                        "observation": None,
                        "note": "模型重答后仍缺项，已达重答上限；由框架补齐权威数据"})
                    return self._append_authoritative_facts(
                        candidate, self.policy_observations)

                self.trace.append({
                    "step": step, "kind": "policy_lock",
                    "reply": reply, "action": [action[0], action[1]],
                    "observation": None,
                    "note": "框架策略已提供权威数据,拦截本次工具调用；"
                            "要求模型基于权威数据重新完整作答"})
                working.append({"role": "assistant", "content": reply})
                working.append({
                    "role": "user",
                    "content": "本地权威数据已在上方给出。请**不要调用工具**，"
                               "直接基于该数据输出 Final Answer 回答用户原问题。\n"
                               "**必须覆盖用户问题里的每一项要求**，不得只回答其中一项。",
                })
                continue

            # ── v3 关键修复 ②：死循环熔断 ─────────────────────────
            if (action is not None and last_obs_fed and action == last_action
                    and self.flags.get("stuck_guard", True)):
                if has_final:
                    self.trace.append({
                        "step": step, "kind": "stuck_resolved",
                        "reply": reply, "action": [action[0], action[1]],
                        "observation": None,
                        "note": "检测到重复动作(已见过同一 observation),"
                                "判定模型已消化结果,直接采纳其 Final Answer"})
                    return self._append_authoritative_facts(
                        self._clean_final(reply), self.policy_observations)
                # 熔断前先找回模型此前已给出的答案（消融实验发现的关键修正）
                salvaged = self._best_available_final(working, reply)
                if salvaged:
                    self.trace.append({
                        "step": step, "kind": "stuck_salvaged",
                        "reply": reply, "action": [action[0], action[1]],
                        "observation": None,
                        "note": "检测到重复动作,已熔断；"
                                "但从历史上下文中找回模型先前给出的答案并予以保留"})
                    return self._append_authoritative_facts(
                        salvaged, self.policy_observations)
                self.trace.append({
                    "step": step, "kind": "stuck",
                    "reply": reply, "action": [action[0], action[1]],
                    "observation": None,
                    "note": "检测到重复动作且无可用答案,熔断并按降级处理"})
                self.fallback_answers += 1
                return "（工具调用陷入重复,已熔断。请检查工具参数或改写问题。）"

            if action is None:
                # 没有 Action —— 此时才看是不是已经给出最终回答
                if has_final:
                    self.trace.append({
                        "step": step, "kind": "final",
                        "reply": reply, "action": None, "observation": None})
                    # ── 防线 A：占位符残留 → 代入纠偏 ──
                    final = self._clean_final(reply)
                    ph = find_placeholders(final)
                    if ph and sub_count < self.max_substitution_fix:
                        sub_count += 1
                        self.substitution_fixes += 1
                        obs = "\n".join(
                            f"- {t['action'][0]}[{t['action'][1]}] => {t['observation']}"
                            for t in self.trace
                            if t.get("kind") in ("tool", "policy_tool") and t.get("action")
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
                    # ── 防线 B：工具链未完成 → 强制补调 ──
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
                    self.trace.append({"step": step, "kind": "final_resolved",
                                       "reply": reply, "action": None,
                                       "observation": None})
                    return self._append_authoritative_facts(
                        final, self.policy_observations)

                no_action_streak += 1
                self.trace.append({"step": step, "kind": "nofmt", "reply": reply,
                                   "action": None, "observation": None})
                if fix_count < self.max_format_fix:
                    fix_count += 1
                    self.format_fixes = fix_count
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
                if has_final:
                    # 记录这个「同轮双出」的格式混乱，作为审计线索
                    self.trace.append({"step": step, "kind": "dualout",
                                       "reply": reply, "action": None,
                                       "observation": None,
                                       "note": "模型同轮输出 Action 与 Final Answer，"
                                               "已按 Action 优先策略执行工具"})

            tool_name, arg = action
            observation = self.tools.call(tool_name, arg)
            self.trace.append({"step": step, "kind": "tool", "reply": reply,
                               "action": [tool_name, arg],
                               "observation": observation})
            if verbose:
                print(f"Observation: {observation}")

            # ── v3 关键修复 ③：连续观测失败熔断 ───────────────────
            if _is_error_observation(observation):
                error_streak += 1
            else:
                error_streak = 0
            if error_streak >= 2 and self.flags.get("error_guard", True):
                # 熔断前先找回模型此前已给出的答案
                salvaged = self._best_available_final(working, reply)
                if salvaged:
                    self.trace.append({
                        "step": step, "kind": "error_streak_salvaged",
                        "reply": reply, "action": [tool_name, arg],
                        "observation": observation,
                        "note": f"连续 {error_streak} 次工具观测失败,已熔断；"
                                "从历史上下文中找回模型先前给出的答案并予以保留"})
                    return self._append_authoritative_facts(
                        salvaged, self.policy_observations)
                self.trace.append({
                    "step": step, "kind": "error_streak",
                    "reply": reply,
                    "action": [tool_name, arg], "observation": observation,
                    "note": f"连续 {error_streak} 次工具观测失败,熔断"})
                self.fallback_answers += 1
                return (f"（连续 {error_streak} 次调用工具「{tool_name}」失败,"
                        f"最后一次返回：{str(observation)[:200]}。"
                        f"该问题在当前知识库/工具配置下无法自动作答，"
                        f"需人工确认数据源或改用正确参数。）")

            working.append({"role": "assistant", "content": reply})
            working.append({"role": "user",
                            "content": f"Observation: {observation}"})
            last_action = (tool_name, arg)
            last_obs_fed = True

        self.trace.append({"step": Config.MAX_STEPS, "kind": "maxsteps",
                           "reply": None, "action": None, "observation": None})
        return "（达到最大步数仍未完成，请尝试简化问题或增加 MAX_STEPS）"

    def used_tools(self):
        """本轮真正调用过的工具名列表（审计用）。

        注意：必须把 `policy_tool`（框架级策略执行）一起算进去 ——
        否则会误判为「模型没调工具」，而实际是框架替它调了。
        审计的目的是「确认数据确实来自工具」，不是「确认模型自己动手了」。
        """
        return [t["action"][0] for t in self.trace
                if t.get("kind") in ("tool", "policy_tool") and t.get("action")]

    def _has_tool_call(self):
        """本轮是否真的调用过工具（含框架级策略执行）。"""
        return any(t.get("kind") in ("tool", "policy_tool") for t in self.trace)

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

    @staticmethod
    def _clean_final(text: str) -> str:
        """抽取最终答案时清掉同轮混入的 Action 行。

        原生 `_extract_final` 是 `text.split("Final Answer:")[-1].strip()`，
        当模型同轮输出 `Action: xxx[...]` + `Final Answer: ...` 时，
        由于按最后一个 "Final Answer:" 切，Action 行会被留在**前面**的段落里
        （不进答案），但当模型输出 `Result: ...` / `Thought: ...` 等夹杂内容时，
        这些噪声会污染最终交付给客户的文本。

        这里额外做两件事：
          1. 去掉答案正文里的残留 `Action:` 行
          2. 去掉多余的 "Thought:" 前缀
        """
        ans = text.split("Final Answer:", 1)[-1].strip()
        lines = []
        for line in ans.splitlines():
            stripped = line.strip()
            if re.match(r"^Action\s*:", stripped, re.IGNORECASE):
                continue
            if re.match(r"^Thought\s*:", stripped, re.IGNORECASE):
                stripped = re.sub(r"^Thought\s*:\s*", "", stripped, flags=re.IGNORECASE)
            if stripped:
                lines.append(stripped)
        cleaned = "\n".join(lines).strip()
        return cleaned or ans
