"""
D1 失败诊断：打印完整 trace，定位是断言过严还是真有幻觉。
"""
import json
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
llm = SidecarLLM(model=model)
tools = ToolRegistry()
register_builtin_tools(tools)
engine = SidecarReActAgent(llm, tools)

answer = engine.ask("先查当前时间，再算 100/4 的结果。",
                     persona=COMPANION.render(), verbose=False)

print("=" * 72)
print("FINAL ANSWER:", repr(answer))
print("=" * 72)
for t in engine.trace:
    print(f"\n[step {t['step']}] kind={t['kind']}")
    if t.get("action"):
        print("  action:", t["action"])
    if t.get("observation"):
        print("  observation:", repr(str(t["observation"])[:300]))
    if t.get("note"):
        print("  note:", t["note"])
    if t.get("reply"):
        print("  reply:", repr(str(t["reply"])[:400]))
print("\nused_tools:", engine.used_tools())
print("substitution_fixes:", engine.substitution_fixes,
      "| format_fixes:", engine.format_fixes,
      "| fallback:", engine.fallback_answers)
