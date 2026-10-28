"""
sentra-mcp · 梧州工厂事实库 MCP Server
=====================================================
把「你手里最干净的真事实库」变成任何 MCP 客户端都能调用的工具。

设计原则（SENTRA 红线）：
  **绝不维护第二份"给 AI 专用"的精简内容。**
  事实源只有一份（data/wuzhou_factories.json），索引层可重建（缓存不是资产）。

对外暴露的工具（全部只读）：
  query_factory_wage(city, factory_alias)   —— 薪资/门槛查询（最常用）
  list_factories(city, shift)               —— 按园区/班次筛选
  match_factory(alias)                      —— 工厂别名 → 标准记录
  check_eligibility(factory_alias, profile) —— 硬门槛/禁忌人群匹配
  route_plan(day, park)                     —— 一日面试路线规划
  fact_pack_stats()                         —— 数据新鲜度与库完整性

传输：stdio（默认，任何 MCP 客户端可直接 spawn）
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

# ── 路径自举：无论从哪个目录启动，都能找到 data/ ──
HERE = Path(__file__).resolve().parent
DATA_FILE = HERE / "data" / "wuzhou_factories.json"

if not DATA_FILE.exists():
    # 兼容 sentra/ 仓库内的相对布局
    alt = HERE.parent / "data" / "wuzhou_factories.json"
    if alt.exists():
        DATA_FILE = alt

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer(
    name="sentra-wuzhou-factory",
    title="SENTRA · 梧州工厂事实库",
    version="1.0.0",
    instructions=(
        "本服务器提供广西梧州 14 家工厂的招聘事实（薪资、班次、门槛、面试时间、"
        "园区分布）。所有数据来自用户提供的原始招聘广告，未经推测。"
        "回答相关问题时必须调用本服务器的工具取数，不要依赖模型记忆。"
        "数据带 updated_at，返回结果中必须向用户说明数据截止日期。"
    ),
)

# ── 数据加载（单次加载，进程内缓存）────────────────────────────
_DB: dict | None = None
_DB_MTIME: float = 0.0


def db() -> dict:
    """加载事实库；文件变更后自动重载（索引可重建，缓存不是资产）。"""
    global _DB, _DB_MTIME
    if not DATA_FILE.exists():
        raise FileNotFoundError(f"事实库不存在: {DATA_FILE}")
    mtime = DATA_FILE.stat().st_mtime
    if _DB is None or mtime != _DB_MTIME:
        _DB = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        _DB_MTIME = mtime
    return _DB


def _all_factories() -> list:
    return db()["factories"]


def _find(alias: str) -> dict | None:
    """按 id / name / aliases 模糊匹配一家工厂。"""
    if not alias:
        return None
    q = alias.strip().lower()
    for f in _all_factories():
        if f["id"].lower() == q or f["name"].lower() == q:
            return f
        for a in f.get("aliases", []):
            if a.lower() == q:
                return f
    # 退化：子串包含
    for f in _all_factories():
        hay = [f["id"], f["name"], *f.get("aliases", [])]
        if any(q in h.lower() for h in hay):
            return f
    return None


def _fmt_money(val) -> str:
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, dict):
        return " / ".join(f"{k}:{v}" for k, v in val.items())
    return "未明确"


def _fmt_range(rng) -> str:
    if not rng:
        return "未明确"
    return f"{rng[0]}-{rng[1]} 岁"


def _fmt_wage(rng) -> str:
    """月薪区间 —— 不能用「岁」后缀（这是年龄的量纲，不是钱的）。"""
    if not rng:
        return "未明确"
    return f"{rng[0]}-{rng[1]} 元/月"


def _fmt_list(items) -> str:
    if not items:
        return "无"
    return "、".join(str(i) for i in items)


def _freshness() -> str:
    meta = db()["meta"]
    updated = meta.get("updated_at", "")
    return f"数据截至 {updated}（原始采集 {meta.get('collected_at', '未知')}）"


# ── 工具 1：薪资查询 ──────────────────────────────────────────
@mcp.tool(
    name="query_factory_wage",
    title="查询工厂薪资与门槛",
    description=(
        "查询梧州某家工厂的时薪/底薪、月薪区间、班次、年龄门槛、拒收人群、"
        "吃住保险等隐性成本。参数 city 为城市（梧州/藤县/苍梧），"
        "factory_alias 为厂名或别名（可留空则返回该城市全部厂）。"
    ),
)
def query_factory_wage(city: str = "", factory_alias: str = "") -> str:
    """按城市或厂名查询薪资结构与入职门槛。"""
    factories = _all_factories()

    if factory_alias:
        f = _find(factory_alias)
        if f is None:
            names = "、".join(x["name"] for x in factories)
            return (f"未找到「{factory_alias}」。当前库内工厂：{names}。"
                    f"\n{_freshness()}")
        targets = [f]
    elif city:
        c = city.strip()
        targets = [f for f in factories
                   if c in (f.get("area") or "") or c in (f.get("park") or "")]
        if not targets:
            return f"未找到「{city}」区域的工厂。{_freshness()}"
    else:
        targets = factories

    out = [f"## 薪资与门槛（{len(targets)} 家）", "", _freshness(), ""]
    for f in targets:
        out.append(f"### {f['name']}（{f.get('area') or '未标注园区'}）")
        out.append(f"- **班次**：{f.get('shift', '未明确')}")
        out.append(f"- **月薪预估**：{_fmt_wage(f.get('monthly_estimate'))}")
        out.append(f"- **时薪/底薪**：{_fmt_money(f.get('wage_per_hour'))}")
        out.append(f"- **年龄门槛**：{_fmt_range(f.get('age_range'))}")
        if f.get("gender_preference"):
            out.append(f"- **性别限制**：{f['gender_preference']}")
        out.append(f"- **硬性要求**：{_fmt_list(f.get('hard_requirements'))}")
        if f.get("rejects"):
            out.append(f"- **明确拒收**：{_fmt_list(f.get('rejects'))}")
        perks = f.get("perks", {})
        out.append(f"- **吃住**：吃 {perks.get('meal', '未明确')} / "
                   f"住 {perks.get('housing', '未明确')} / "
                   f"保险 {perks.get('insurance_monthly', 0)} 元/月 / "
                   f"社保 {'有' if perks.get('social_insurance') else '无'}")
        out.append(f"- **借支/预支**：{f.get('advance_payment', '未明确')}")
        out.append(f"- **面试**：{f.get('interview', {}).get('days', '')} "
                   f"{f.get('interview', {}).get('time', '')} "
                   f"@ {f.get('interview', {}).get('location', '')}")
        if f.get("notes"):
            out.append(f"- **避坑**：{f['notes']}")
        out.append("")

    # 隐性成本排序：这是求职者真正会算错的数
    ranked = sorted(targets, key=lambda x: x.get("monthly_deductions", 0))
    if len(targets) > 1:
        out.append("## 隐性成本排序（越靠前扣得越少）")
        for f in ranked:
            out.append(f"- {f['name']}：月固定扣除约 "
                       f"{f.get('monthly_deductions', 0)} 元"
                       + ("（餐补倒贴，实际为负）"
                          if f.get("monthly_deductions", 0) < 0 else ""))
        out.append("")

    out.append("⚠️ 面试时间与薪资政策随旺淡季变动，去之前务必电话/微信确认。")
    return "\n".join(out)


# ── 工具 2：按条件筛选 ────────────────────────────────────────
@mcp.tool(
    name="list_factories",
    title="按园区/班次/上限筛选工厂",
    description=(
        "列出符合筛选条件的工厂。city 为城市或园区名（旺铺工业园/龙圩工业园/"
        "塘源粤桂区/苍梧县/藤县/旺甫高新区，可留空），shift 为班次偏好"
        "（长白班/两班倒/可选，留空则不过滤），min_wage 为月薪下限。"
    ),
)
def list_factories(city: str = "", shift: str = "", min_wage: int = 0) -> str:
    """按园区、班次、薪资下限筛选工厂列表。"""
    factories = _all_factories()
    targets = factories

    if city:
        c = city.strip()
        targets = [f for f in targets
                   if c in (f.get("area") or "") or c in (f.get("park") or "")]
        if not targets:
            parks = sorted({f.get("park") or f.get("area") or "未标注"
                            for f in factories})
            return (f"未找到「{city}」。可用区域：{'、'.join(parks)}。"
                    f"\n{_freshness()}")

    if shift:
        s = shift.strip()
        targets = [f for f in targets
                   if s in f.get("shift_type", "") or s in f.get("shift", "")]

    if min_wage:
        targets = [f for f in targets
                   if (f.get("monthly_estimate") or [0, 0])[1] >= min_wage]

    if not targets:
        return f"没有符合条件的工厂。{_freshness()}"

    out = [f"## 符合条件：{len(targets)} 家", "", _freshness(), "",
           "| 工厂 | 区域 | 班次 | 月薪上限 | 年龄 | 亮点 |",
           "| --- | --- | --- | --- | --- | --- |"]
    for f in sorted(targets, key=lambda x: -(x.get("monthly_estimate") or [0, 0])[1]):
        out.append(
            f"| {f['name']} | {f.get('area') or '未标注'} | {f.get('shift', '')} | "
            f"{(f.get('monthly_estimate') or ['?'])[-1]} | "
            f"{_fmt_range(f.get('age_range'))} | "
            f"{_fmt_list(f.get('highlights')[:3])} |")
    out.append("")
    out.append("用 query_factory_wage 查具体某家的完整信息。")
    return "\n".join(out)


# ── 工具 3：别名匹配 ──────────────────────────────────────────
@mcp.tool(
    name="match_factory",
    title="工厂别名标准化",
    description="把用户口语里的厂名/别名匹配到库内标准记录，返回标准名与 id。",
)
def match_factory(alias: str) -> str:
    """别名 → 标准记录。"""
    f = _find(alias)
    if f is None:
        return f"「{alias}」未命中任何工厂。可用别名见 list_factories 结果。"
    return json.dumps({
        "id": f["id"],
        "name": f["name"],
        "aliases": f.get("aliases", []),
        "area": f.get("area"),
        "park": f.get("park"),
        "shift_type": f.get("shift_type"),
    }, ensure_ascii=False, indent=2)


# ── 工具 4：门槛匹配（禁行/可推荐）────────────────────────────
@mcp.tool(
    name="check_eligibility",
    title="入职门槛匹配（劝退/推荐）",
    description=(
        "根据用户画像判断能不能进某家厂。profile 里用 key=value 逗号分隔描述："
        "age=25, gender=男, tattoo=是, colorblind=否, can_shift=是, "
        "health_cert=是, need_social_insurance=是, want_white_shift=是, "
        "months=2（打算做多久月）。返回劝退项与推荐理由。"
    ),
)
def check_eligibility(factory_alias: str, profile: str = "") -> str:
    """按用户画像匹配硬门槛，给出劝退项与推荐理由。"""
    f = _find(factory_alias)
    if f is None:
        return f"未找到「{factory_alias}」。请先用 list_factories 确认厂名。"

    p: dict = {}
    for part in (profile or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            p[k.strip().lower()] = v.strip().lower()

    def truthy(v) -> bool:
        return str(v).strip().lower() in ("1", "true", "yes", "是", "y", "有")

    blockers: list[str] = []
    warns: list[str] = []
    reasons: list[str] = []

    # 年龄
    age = p.get("age")
    ar = f.get("age_range")
    if age and ar:
        try:
            a = int(float(age))
            if a < ar[0] or a > ar[1]:
                blockers.append(f"年龄 {a} 岁超出该厂门槛 {ar[0]}-{ar[1]} 岁")
            else:
                reasons.append(f"年龄 {a} 岁符合 {ar[0]}-{ar[1]} 门槛")
        except ValueError:
            pass

    # 性别
    g = p.get("gender")
    pref = (f.get("gender_preference") or "")
    if g and pref:
        if "仅限男" in pref and g not in ("男", "male", "m"):
            blockers.append(f"该厂{pref}，与画像不符")
        elif "女" in pref and g in ("男", "male", "m") and "男女" not in pref:
            warns.append(f"该厂偏好：{pref}")

    # 纹身染发
    if truthy(p.get("tattoo")):
        rej = f.get("rejects", [])
        if any("纹身" in r for r in rej):
            blockers.append("该厂明确拒收纹身/染发")
        else:
            reasons.append("纹身染发不被拒（有相关说明）")

    # 色盲 / 不识字母
    if truthy(p.get("colorblind")):
        if any("色盲" in r for r in f.get("rejects", [])):
            blockers.append("该厂明确不安排色盲色弱")

    # 班次
    if p.get("can_shift") and truthy(p.get("can_shift")):
        if f.get("shift_type") == "长白班":
            reasons.append("可接受两班倒，但该厂是长白班（对你有利）")
        else:
            reasons.append(f"班次：{f.get('shift')}")
    elif p.get("can_shift") is not None and not truthy(p.get("can_shift")):
        if f.get("shift_type") == "两班倒":
            blockers.append("该厂必须两班倒")
        else:
            reasons.append(f"班次：{f.get('shift')}（非强制两班倒）")

    # 健康证
    if truthy(p.get("need_health_cert")):
        if any("健康证" in h for h in f.get("hard_requirements", [])):
            warns.append("需先办健康证，办证时间与费用要算进成本")
    if p.get("health_cert") and truthy(p.get("health_cert")):
        reasons.append("已有健康证")

    # 社保
    if truthy(p.get("need_social_insurance")):
        si = f.get("perks", {}).get("social_insurance")
        if si and si is not True:
            reasons.append(f"社保：{si}")
        else:
            warns.append("该厂入职即无社保/仅转正后购买")

    # 短期工陷阱
    months = p.get("months")
    if months:
        try:
            m = float(months)
            if m < 3:
                for h in f.get("hard_requirements", []) + [f.get("notes", "")]:
                    if "不满" in h or "扣" in h or "报销" in h:
                        warns.append(f"计划做 {m} 个月：该厂有「不满期扣款/垫付后报销」条款"
                                     "（短期工血亏）")
                        break
        except ValueError:
            pass

    out = [f"## {f['name']} · 门槛匹配", "", _freshness(), ""]
    if blockers:
        out.append("### ❌ 劝退项")
        out += [f"- {b}" for b in blockers]
        out.append("")
    else:
        out.append("### ✅ 无硬性劝退项")
        out.append("")
    if warns:
        out.append("### ⚠️ 需注意")
        out += [f"- {w}" for w in warns]
        out.append("")
    if reasons:
        out.append("### 👍 匹配点")
        out += [f"- {r}" for r in reasons]
        out.append("")
    out.append(f"**结论**：{'不建议投这家' if blockers else '可以投'}"
               f" · 薪资预估 {_fmt_wage(f.get('monthly_estimate'))}")
    return "\n".join(out)


# ── 工具 5：一日面试路线 ──────────────────────────────────────
@mcp.tool(
    name="route_plan",
    title="一日面试路线规划",
    description=(
        "按星期与园区规划一天的面试路线。day 填 1-7（1=周一），"
        "park 可指定园区（旺铺工业园/龙圩工业园/塘源粤桂区/苍梧县/藤县/旺甫高新区），"
        "留空则返回全部可串面园区。"
    ),
)
def route_plan(day: int = 1, park: str = "") -> str:
    """规划一日面试路线。"""
    factories = _all_factories()
    cn_day = {1: "周一", 2: "周二", 3: "周三", 4: "周四",
              5: "周五", 6: "周六", 7: "周日"}

    def day_ok(f) -> bool:
        d = f.get("interview", {}).get("days", "")
        if d in ("未固定", ""):
            return False
        if "周一至六" in d:
            return day <= 6
        if "周一至五" in d:
            return day <= 5
        if "周一至四" in d:
            return day <= 4
        return cn_day.get(day, "") in d

    targets = [f for f in factories if day_ok(f)]
    if park:
        targets = [f for f in targets
                   if park in (f.get("park") or "") or park in (f.get("area") or "")]
        if not targets:
            return f"{cn_day.get(day, '')} 在「{park}」没有可面试的厂。"

    groups: dict = {}
    for f in targets:
        key = f.get("park") or f.get("area") or "未标注园区"
        groups.setdefault(key, []).append(f)

    out = [f"## {cn_day.get(day, '未知')} 面试路线", "", _freshness(), ""]
    if not groups:
        out.append("当天没有已知的面试安排。建议改日或电话确认。")
        return "\n".join(out)

    for key, fs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        out.append(f"### {key}（{len(fs)} 家，可串面）")
        for f in fs:
            iv = f.get("interview", {})
            out.append(f"- **{f['name']}** · {iv.get('time', '未明确')} "
                       f"· 薪资 {_fmt_wage(f.get('monthly_estimate'))}")
        out.append("")

    out.append("## 串面建议")
    for key, fs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(fs) >= 2:
            out.append(f"- {key}：{len(fs)} 家同园区，一天可串面 {len(fs)} 家")
    out.append("")
    out.append("⚠️ 面试时间频繁调整，出发前务必电话/微信确认。")
    return "\n".join(out)


# ── 工具 6：数据新鲜度 ────────────────────────────────────────
@mcp.tool(
    name="fact_pack_stats",
    title="事实库元信息与新鲜度",
    description="返回事实库的工厂数量、区域分布、更新时间与数据来源说明。",
)
def fact_pack_stats() -> str:
    """事实库元信息。"""
    d = db()
    meta = d["meta"]
    factories = d["factories"]
    parks: dict = {}
    for f in factories:
        k = f.get("park") or f.get("area") or "未标注"
        parks.setdefault(k, []).append(f["name"])
    out = {
        "factory_count": len(factories),
        "factory_count_declared": meta.get("factory_count"),
        "factory_count_note": meta.get("factory_count_note"),
        "region": meta.get("region"),
        "source": meta.get("source"),
        "collected_at": meta.get("collected_at"),
        "updated_at": meta.get("updated_at"),
        "note": meta.get("note"),
        "parks": {k: len(v) for k, v in sorted(parks.items(),
                                            key=lambda kv: -len(kv[1]))},
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "max_age_warning_days": 30,
    }
    return json.dumps(out, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    transport = os.getenv("SENTRA_MCP_TRANSPORT", "stdio")
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport=transport)
