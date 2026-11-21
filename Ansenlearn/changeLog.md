# 协同修改日志（Change Log）

> 本文件用于多个协同工作空间同时改动本项目代码时，记录每次修改、同步改动状态，避免盲改覆盖。

## 使用机制（规则）

1. **修改者名单**：当前两名协作者——**主线** 与 **支线-1**。
2. **改动前必读**：每次动手改代码前，先读本文件的「表格内容」，检查**自己那一列**是否有「已读」标记。
3. **已读标记**：表格中「主线」「支线-1」各占一列。**新增条目时，只在修改者自己那一列打「已读」，其他协作者的列留空。判断时只看自己那一列：没有「已读」（即空）就表示未读。**
4. **修改前先登记**：协作者动手改代码前，先在表格**尾部追加一条**改动记录（自己那一列打「已读」，其他列留空），再开始改。
5. **本文件只记表格**：本文件只保留「表格内容」（每条改动的序号/时间/修改者/文件/概要/已读状态）。
6. **概述另存**：每次改动的「修改概述」（详细说明）写入 `Ansenlearn/improvement.md`，**使用与表格相同的编号**一一对应。
7. **一切尾部追加**：表格内容与 `improvement.md` 的概述，一律尾部追加，不覆盖、不重排。

---

## 表格内容

| 序号 | 修改时间 | 修改者 | 改动文件 | 改动内容概要 | 是否完成 |主线 | 支线-1 |
|------|----------|--------|----------|--------------|----|------|--------|
| （示例）01 | 2026-11-10 | 主线 | — | 初始化本变更日志文件 | 已完成 | 已读 | 已读 |
| 02 | 2026-11-10 | 支线-1 | `app/test_shop.py`(新)、`static/shop.html`(新)、`static/shop.js`(新)、`app/store.py`、`app/main.py`、`static/index.html`、`static/chat.js` | 新增「测试购买」入口 + 商品页 + 订单/物流模拟接口（方案 A：Redis uuid 绑定 MySQL users.id） | 已完成 | | 已读 |
| 03 | 2026-11-10 | 支线-1 | `static/index.html`、`static/chat.js`、`static/shop.html`、`static/shop.js` | 修复「测试购买」按钮点击无反应：内联 onclick、静态资源版本号、token 实时读取、hidden 样式 | 已完成 |  | 已读 |
| 04 | 2026-11-11 | 主线 | `app/agents/experts.py`、`app/agents/handoff.py`、`app/graph.py` | 售后「超阈值订单」代码兜底的脆弱点（学习笔记/改进提案） | 未完成 | 已读 |  |
| 05 | 2026-11-11 | 主线 | `app/state.py`、`app/main.py`、`app/tools.py`、`app/agents/experts.py` | 订单操作增加「归属校验」：用户只能操作自己的订单 | 已完成 | 已读 | 已读 |
| 06 | 2026-11-13 | 主线 | `app/main.py`、`app/agents/experts.py`、`app/agents/router.py`、`static/chat.js` | 聊天回答改「流式输出」复杂版：含工具调用过程展示、逐字流式、日志补全 | 已完成 | 已读 |  |
| 07 | 2026-11-21 | 主线 | `app/metrics.py`、`app/main.py`、`app/llm.py`、`app/config.py`、`requirements.txt`、`prometheus.yml`(新)、`docker-compose.monitoring.yml`(新)、`grafana/dashboard.json`(新) | 接入 Prometheus + Grafana 监控（替换进程内自绘看板）；修复流式下 token 读取失效（stream_usage）；新增精细成本指标 `cs_llm_cost_yuan_total` | 已完成 | 已读 |  |

---


