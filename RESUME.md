# 项目：SENTRA —— 端侧智能体运行时（从零手写 Agent 引擎）

## 一句话描述
从零实现带三层记忆、任务规划反思与执行审计能力的智能体运行时，核心 Agent 循环（ReAct / Plan-and-Execute / Reflexion）全部手写，不依赖 LangChain 等现成框架，可在端侧 CPU 上运行。

## 技术亮点
- **手写 ReAct 循环引擎**：Thought → Action → Observation，无状态设计，推理与记忆解耦
- **三层记忆架构**：短期（会话上下文）/ 长期（JSON 持久化，跨会话记住用户信息）/ 工作（执行草稿）
- **Plan-and-Execute + Reflexion**：复杂任务先拆解成步骤，逐步执行后自我评估并反思改进
- **端侧适配层（sidecar）**：按模型参数量级自适应超时 + 退避重试 + 上下文收缩 + 格式纠偏 + **降级不崩**
- **执行轨迹审计（trace）**：每次执行产出结构化轨迹（tool / final / fix / fallback / nofmt / maxsteps），可审计、可验收
- **模块化系统提示词注入**：Profile（人设）/ Memory（记忆）/ Planning（规划）各自独立渲染、独立替换
- 9 个工具：计算、时间、天气、读文件、联网搜索、网页抓取、记忆写入、记忆召回、知识库检索（RAG）
- OpenAI 兼容 LLM 客户端，适配任意厂商（Ollama / Groq / 通义 / DeepSeek），支持流式输出与日志回放

## 技术栈
Python 3.11+ · OpenAI 兼容 API · Ollama 端侧推理 · MCP / Skill 生态

## 项目规模
19+ 文件 · 1000+ 行 · 9 工具 · 3 大模块 · 2 种执行模式（对话 / 规划）· 1 端侧适配层

## 定位说明
SENTRA 面向 **AI 消费者**（agent）而非人类用户：提供可审计轨迹、可迁移记忆 schema、端侧离线执行能力。
三层供给形态：`sentra-mcp`（事实型工具）/ `sentra-skill`（工作流）/ `sentra-memory`（记忆 schema）。

## 个人角色
独立完成：架构设计、核心循环引擎、记忆系统、规划与反思模块、工具系统、端侧适配层、文档与版本管理

## 简历建议写法（一句话版）
「从零实现端侧智能体运行时：手写 ReAct / Plan-and-Execute / Reflexion 循环，自研三层记忆 + 多工具调用 + 任务规划反思，端侧 CPU 可跑并输出可审计执行轨迹，适配多家大模型 API」
