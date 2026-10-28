"""
通用 trace 诊断：python tests/diag_trace.py "<问题>"
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sentra"))

os.environ.setdefault("LLM_BASE_URL", "http://127.0.0.1:11434/v1")
os.environ.setdefault("LLM_API_KEY", "ollama")
os.environ.setdefault("MAX_STEPS", "6")
os.environ.setdefault("TEMPERATURE", "0.0")

from sentra.core.sidecar import SidecarLLM, SidecarReActAgent   # noqa: E402
from sentra.core.tools import ToolRegistry                      # noqa: E402
from sentra.modules.profile import COMPANION                    # noqa: E402
from sentra.tools.builtin import register_builtin_tools         # noqa: E402

model = sys.argv[1] if len(sys.argv) > 1 else "qwen2.5:1.5b"
question = sys.argv[2] if len(sys.argv) > 2 else "请计算 3*(4+5) 并告诉我结果，必须使用 calculator 工具。"

llm = SidecarLLM(model=model)
tools = ToolRegistry()
register_builtin_tools(tools)
engine = SidecarReActAgent(llm, tools)

answer = engine.ask(question, persona=COMPANION.render(), verbose=False)

print("=" * 72)
print("Q:", question)
print("FINAL ANSWER:", repr(answer))
print("=" * 72)
for t in engine.trace:
    print(f"\n[step {t['step']}] kind={t['kind']}")
    if t.get("action"):
        print("  action:", t["action"])
    if t.get("observation"):
        print("  observation:", repr(str(t["observation"])[:200]))
    if t.get("note"):
        print("  note:", t["note"])
    if t.get("reply"):
        print("  reply:", repr(str(t["reply"])[:300]))
print("\nused_tools:", engine.used_tools())
print("policy_hits:", engine.policy_hits,
      "| policy_obs:", engine.policy_observations)
