"""
sentra-mcp 端到端验收脚本
=====================================================
用真实 MCP 客户端 spawn 服务器并调用全部 6 个工具，
逐条检查返回是否包含预期关键事实。

这不是"跑通就算"——每条断言都指向一个事实库里的具体数值，
因为客户拿到的是这些数字，数字错了整单就翻车。

用法：
    python mcp/test_mcp_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER = HERE / "server.py"
PYTHON = sys.executable

from mcp import ClientSession, StdioServerParameters          # noqa: E402
from mcp.client.stdio import stdio_client                    # noqa: E402


# ── 断言清单：每条 = (工具名, 参数, 必须出现的关键事实) ─────────
CASES = [
    ("fact_pack_stats", {}, ["factory_count", "13"]),
    ("query_factory_wage", {"factory_alias": "龙圩电池"},
     ["龙圩电池厂", "6000-8000 元/月", "仅限男", "312"]),
    ("query_factory_wage", {"city": "藤县"}, ["藤县陶瓷厂", "3200-6000"]),
    ("list_factories", {"city": "旺铺工业园"},
     ["旺铺汽配厂", "旺铺玩具厂", "旺铺屠宰厂"]),
    ("list_factories", {"shift": "长白班"},
     ["梧州汽车配件厂", "喇叭音响电子厂"]),
    ("match_factory", {"alias": "动漫厂"}, ["cangwu_anime", "苍梧动漫厂"]),
    ("check_eligibility",
     {"factory_alias": "粤桂喇叭", "profile": "tattoo=是,age=25"},
     ["拒收纹身"]),
    ("check_eligibility",
     {"factory_alias": "龙圩电池", "profile": "gender=女,age=25"},
     ["仅限男"]),
    ("check_eligibility",
     {"factory_alias": "苍梧动漫", "profile": "age=50,can_shift=是"},
     ["年龄 50 岁符合"]),
    ("route_plan", {"day": 1}, ["龙圩工业园", "旺铺工业园"]),
    ("route_plan", {"day": 6, "park": "旺铺工业园"}, ["旺铺工业园"]),
]


async def main() -> int:
    params = StdioServerParameters(
        command=PYTHON,
        args=[str(SERVER)],
        env=None,
    )
    passed = failed = 0
    failures = []

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"已连接 · server={init.server_info.name} "
                  f"v{init.server_info.version}")

            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print(f"工具清单（{len(names)}）：{', '.join(names)}")
            expect_tools = {"query_factory_wage", "list_factories",
                            "match_factory", "check_eligibility",
                            "route_plan", "fact_pack_stats"}
            missing = expect_tools - set(names)
            if missing:
                print(f"❌ 缺少工具: {missing}")
                return 1
            print("✅ 工具齐全\n")

            for tool_name, args, expects in CASES:
                label = f"{tool_name}({', '.join(f'{k}={v}' for k, v in args.items())})"
                try:
                    res = await session.call_tool(tool_name, args)
                    text = "".join(
                        c.text for c in res.content if hasattr(c, "text")
                    )
                except Exception as e:  # noqa: BLE001
                    failed += 1
                    failures.append((label, f"EXCEPTION {type(e).__name__}: {e}"))
                    print(f"❌ {label}\n   {e}")
                    continue

                miss = [e for e in expects if e not in text]
                if miss:
                    failed += 1
                    failures.append((label, f"缺少关键事实: {miss}"))
                    print(f"❌ {label}")
                    print(f"   期望包含 {miss}")
                    print(f"   实际返回前 300 字: {text[:300]}")
                else:
                    passed += 1
                    print(f"✅ {label}")
                    print(f"   {text[:180].replace(chr(10), ' / ')}")

    print("\n" + "=" * 66)
    print(f"  端到端验收：{passed}/{passed + failed} 通过")
    if failures:
        print("  失败明细：")
        for label, why in failures:
            print(f"   - {label}: {why}")
    print("=" * 66)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
