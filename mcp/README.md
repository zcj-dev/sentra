# sentra-mcp · 梧州工厂事实库 MCP Server

> **这是 SENTRA 的第一个「agent-native 出口」。**
> 不是一个 demo，是一个可以被任何 MCP 客户端 spawn 的真实服务，
> 且**所有返回值都有可核对的数字**。

---

## 0. 三十秒接入

```jsonc
// 任意 MCP 客户端的配置文件（Claude Desktop / Cursor / Cline / 自研 harness）
{
  "mcpServers": {
    "sentra-wuzhou-factory": {
      "command": "C:\\Users\\chan\\LobeHub\\sandbox\\agt_0s2LjP5XnqdD\\mcp-venv\\Scripts\\python.exe",
      "args": [
        "C:\\Users\\chan\\LobeHub\\sandbox\\agt_0s2LjP5XnqdD\\sentra\\mcp\\server.py"
      ]
    }
  }
}
```

启动后它会在 stdio 上等待 MCP 握手，**不需要端口、不需要常驻服务**。

---

## 1. 它暴露什么

| 工具 | 干什么 | 典型问法 |
| --- | --- | --- |
| `query_factory_wage(city, factory_alias)` | 薪资结构 + 硬门槛 + 隐性成本 | 「龙圩电池厂时薪多少」 |
| `list_factories(city, shift, min_wage)` | 按园区/班次/薪资下限筛选 | 「旺铺工业园有哪些长白班厂」 |
| `match_factory(alias)` | 口语别名 → 标准记录 | 「动漫厂」「电池厂」 |
| `check_eligibility(factory_alias, profile)` | 按画像给劝退项 + 推荐理由 | 「我有纹身，能进粤桂喇叭吗」 |
| `route_plan(day, park)` | 一日面试路线 + 串面建议 | 「周六去旺铺能面几家」 |
| `fact_pack_stats()` | 数据新鲜度 + 园区分布 | 「这份数据什么时候更新的」 |

---

## 2. 设计红线

**绝不维护第二份「给 AI 专用」的精简内容。**

事实源只有一份：`data/wuzhou_factories.json`。
索引层（别名匹配、筛选、路由）可重建，**缓存不是资产**。
文件变更后进程会自动重载（按 mtime 判断）。

---

## 3. 数据现状

| 项 | 值 |
| --- | --- |
| 工厂数 | **13 家**（原始广告 14 条，第 14 条是第 1 条重复，已合并去重） |
| 区域 | 广西 · 梧州（旺铺/龙圩/塘源粤桂/苍梧/藤县/旺甫 6 个园区） |
| 来源 | 用户提供的原始招聘广告文本，未推测 |
| 采集日期 | 2026-10-19 |
| 库内更新 | 2026-10-29 |

> ⚠️ 每个工具的返回都带「数据截至 XXXX-XX-XX」和「出发前务必电话确认」的提醒。
> **这不是免责套话，是事实库的真实边界**——面试时间和薪资政策随旺淡季变动。

---

## 4. 端到端验收

```powershell
$env:PYTHONIOENCODING="utf-8"
.\mcp-venv\Scripts\python.exe sentra\mcp\test_mcp_e2e.py
```

测试方式：**真实 MCP 客户端 spawn 服务进程**，走 stdio 协议，
逐条断言返回内容里必须出现的具体数字。

```
已连接 · server=sentra-wuzhou-factory v1.0.0
工具清单（6）：query_factory_wage, list_factories, match_factory,
               check_eligibility, route_plan, fact_pack_stats
✅ 工具齐全
...
==================================================================
  端到端验收：11/11 通过
==================================================================
```

**为什么断言要写死数字**：客户拿到的是这些数字。数字错了整单翻车，
所以「跑通就算」不算验收，「返回 6000-8000 元/月」才算。

---

## 5. 这一轮它抓到的三个 bug

| # | bug | 现象 | 根因 | 修法 |
| --- | --- | --- | --- | --- |
| 1 | **月薪区间被写成「岁」** | 「月薪预估：6000-8000 岁」 | 复用了年龄区间的格式化函数 | 拆出 `_fmt_wage()`，量纲分开 |
| 2 | **meta 声称 14 家、实际 13 条** | `factory_count` 与记录数不符 | 原文档第 14 条是第 1 条重复，且已合并 | 改为 13 + 加 `factory_count_note` 说明去重依据 |
| 3 | **MCP 2.x API 变更** | `FastMCP` 已更名为 `MCPServer` | SDK 2.x 改了命名 | 用 `from mcp.server.mcpserver import MCPServer`；客户端字段也从 `serverInfo` 改成 `server_info` |

> bug 3 是**依赖升级必踩的坑**——`requirements.txt` 里如果只写 `mcp>=1.2.0`，
> 未来会拿到 2.x 直接崩。已在本目录加 `requirements.txt` 锁 `mcp>=2.0,<3.0`。

---

## 6. 商业定位

这是 SENTRA 三层供给里的第一层：

| 包 | 给 AI 什么 | 出口 | 计价 |
| --- | --- | --- | --- |
| **`sentra-mcp`** | 事实型工具（垂直领域数据查询） | MCP Server → 任何 MCP 客户端 | Machine Pay 按次 |
| `sentra-skill` | 工作流（端侧部署诊断 / 数据核价） | Skill → 扣子 / WorkBuddy / 支付宝 Skill Pay | 买断或订阅 |
| `sentra-memory` | 可迁移记忆 schema | 包进任意 harness | 授权 / 部署费 |

**为什么从「招聘事实」开始而不是端侧部署**：
端侧部署是**服务**（要上门、要验收、要发票），起单慢；
事实查询是**工具**（装上就用、可按次计价），起单快。
先用工具跑出付费意愿，再推服务。

**起步定价纪律**：真实成交带在 0.5–99 元。前 3 个月当质检期，不是提款机。

---

## 7. 下一步

1. 加 `fact_pack` 通用加载器，让同一套代码能装第二个事实包（招聘 → 薪资/社保/公积金 → 厂房招租）
2. 接入支付宝 Skill Pay / Cloudflare Monetization Gateway 做按次计费
3. 在扣子技能商店 / WorkBuddy 免费发布测试
4. 把 `check_eligibility` 的 profile 语法做成结构化 JSON schema（现在是 `key=value` 逗号分隔，够用但不够优雅）

---

*文档版本：2026-10-29 v1.0 · 端到端验收 11/11 · 事实库 13 家*
