"""Offline unit tests for SENTRA's sidecar layer (the side that survives small models).

No network and no API key: the LLM is a scripted fake, and `requests` is stubbed
when the runtime dependency is not installed so the suite still runs locally.

What is pinned here is the behaviour that took real 1.5B / 7B runs to discover:
adaptive timeouts, the arithmetic auto-policy, placeholder detection, and the fact
that a tool call is recorded in the auditable trace.
"""
import sys
import types
import unittest
from pathlib import Path

try:  # pragma: no cover - depends on the environment
    import requests  # noqa: F401
except ImportError:  # pragma: no cover
    _stub = types.ModuleType("requests")
    _stub.get = None  # type: ignore[attr-defined]
    _stub.post = None  # type: ignore[attr-defined]
    sys.modules["requests"] = _stub

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sentra.core.sidecar import (  # noqa: E402
    SidecarReActAgent,
    auto_policy_for,
    find_placeholders,
    timeout_for,
)
from sentra.core.tools import Tool, ToolRegistry  # noqa: E402


class FakeLLM:
    """Scripted reply list; counts how many rounds the loop asked for."""

    def __init__(self, replies, timeout=60):
        self.replies = list(replies)
        self.calls = 0
        self.timeout = timeout
        self.stats = {"calls": 0, "timeouts": 0, "retries": 0, "total_seconds": 0.0}

    def chat(self, messages, **kwargs):
        self.calls += 1
        self.stats["calls"] += 1
        if not self.replies:
            return "Final Answer: done"
        return self.replies.pop(0)


def make_agent(replies):
    tools = ToolRegistry()
    tools.register(Tool(name="calculator", description="calc", func=lambda a: "42"))
    tools.register(Tool(name="current_time", description="time", func=lambda _: "2026-12-14 21:00:00"))
    return SidecarReActAgent(FakeLLM(replies), tools)


class TestAdaptiveTimeout(unittest.TestCase):
    def test_small_model_gets_short_timeout(self):
        self.assertEqual(timeout_for("qwen2.5:1.5b"), 180)

    def test_7b_gets_longer_timeout(self):
        self.assertEqual(timeout_for("qwen2.5:7b"), 300)

    def test_unknown_model_falls_back_not_crash(self):
        self.assertGreater(timeout_for("some-unknown-model"), 0)

    def test_ollama_tag_with_dash_is_parsed(self):
        self.assertEqual(timeout_for("llama3-8b"), 300)


class TestAutoPolicy(unittest.TestCase):
    def test_time_question_selects_current_time(self):
        policy = auto_policy_for("现在几点了？")
        self.assertIsNotNone(policy)
        self.assertIn("current_time", policy.name)

    def test_arithmetic_question_selects_calculator(self):
        policy = auto_policy_for("帮我算一下 123*456+78")
        self.assertIsNotNone(policy)
        self.assertIn("calculator", policy.name)

    def test_non_question_returns_none(self):
        # "i5-10400 / 16GB" is a spec, not an arithmetic request
        self.assertIsNone(auto_policy_for("i5-10400 / 16GB 内存够不够"))

    def test_combined_question_has_both_calls(self):
        policy = auto_policy_for("现在几点了？顺便算一下 123*456+78")
        self.assertIsNotNone(policy)
        names = [name for name, _ in policy.calls]
        self.assertIn("current_time", names)
        self.assertIn("calculator", names)


class TestPlaceholderDetection(unittest.TestCase):
    def test_finds_placeholder(self):
        self.assertIn("[当前时间]", find_placeholders("现在是 [当前时间]。"))

    def test_allowlisted_placeholder_ignored(self):
        self.assertEqual(find_placeholders("这是一个 [todo] 条目"), [])

    def test_numeric_bracket_is_not_a_placeholder(self):
        self.assertEqual(find_placeholders("引用 [1] 和 [2]"), [])

    def test_no_placeholder_returns_empty(self):
        self.assertEqual(find_placeholders("16777216 是答案"), [])


class TestSidecarLoop(unittest.TestCase):
    def test_final_answer_without_tool(self):
        agent = make_agent(["Final Answer: 27"])
        out = agent.run([{"role": "user", "content": "3*(4+5)"}], verbose=False)
        self.assertIn("27", out)
        self.assertEqual(agent.used_tools(), [])

    def test_tool_call_is_recorded_in_trace(self):
        agent = make_agent([
            "Thought: need a calc\nAction: calculator[6*7]",
            "Thought: done\nFinal Answer: 42",
        ])
        out = agent.run([{"role": "user", "content": "6*7?"}], verbose=False)
        self.assertIn("42", out)
        self.assertIn("calculator", agent.used_tools())
        self.assertTrue(any(t.get("kind") == "tool" for t in agent.trace))

    def test_action_takes_priority_over_final_answer_in_same_reply(self):
        # v3 fix ①: small models sometimes emit both in one turn
        agent = make_agent([
            "Final Answer: 42\nAction: calculator[6*7]",
            "Final Answer: 42",
        ])
        out = agent.run([{"role": "user", "content": "6*7?"}], verbose=False)
        self.assertIn("42", out)
        self.assertIn("calculator", agent.used_tools())

    def test_repeated_action_breaker_ends_loop(self):
        agent = make_agent(["Action: calculator[1+1]"] * 10)
        out = agent.run([{"role": "user", "content": "loop me"}], verbose=False)
        self.assertIsInstance(out, str)
        self.assertTrue(out)  # never raises, never returns None

    def test_trace_carries_kind_final(self):
        agent = make_agent(["Final Answer: done"])
        agent.run([{"role": "user", "content": "hi"}], verbose=False)
        self.assertTrue(any(t.get("kind") == "final" for t in agent.trace))


if __name__ == "__main__":
    unittest.main(verbosity=2)
