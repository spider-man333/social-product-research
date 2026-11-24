# Reddit 调研台（独立运行版）

从 subreddit 抓取真实用户讨论（Arctic Shift 免认证档案 API），由**你自己的中转站模型**驱动调研智能体，输出痛点评分卡、商业信号（购买/付费/流失/退货）、竞品口碑与选品决策报告——**全部结论带原帖链接可复算**（数字闭环校验）。

不依赖任何对话宿主：模型走 OpenAI 兼容中转 API（需支持 function calling），面板与智能体内置在同一个本地服务里。

## 在本仓库中的角色

这个目录可以用两种方式使用：

1. **独立运行**：`npm run dev` 起自己的面板（5188），按本文档操作。
2. **作为「社媒找需求」的需求验证阶段**：`社媒找需求/src/demand-validation.mjs` 会
   `import '../../reddit需求调研/agent/agent.mjs'` 和 `../../reddit需求调研/lib/analyze.js`，
   在流水线里自动跑七步调研，结果写回 `社媒找需求/reports/<月份>/demand-validation/`。

因为它被兄弟项目直接 import，**目录名（`reddit需求调研`）和兄弟位置不能改**，否则需求验证阶段会报模块找不到。源码不依赖任何第三方包（`node_modules/` 只是本地残留，仓库不含，也不影响）——已验证 `社媒找需求` 能直接 `import` 本目录的 `agent/agent.mjs` 与 `lib/analyze.js`。

## 快速开始

```powershell
npm i            # 安装依赖（当前为 0 个运行时依赖，仅校验）
$env:RELAY_BASE_URL = "https://你的中转站/v1"   # OpenAI 兼容根路径
$env:RELAY_API_KEY  = "sk-xxx"
$env:RELAY_MODEL    = "deepseek-chat"           # 支持 function calling 的模型
npm run dev        # 启动集成服务（默认 http://127.0.0.1:5188/reddit-research/）
```

面板左侧：

- **调研库** — 全部调研与状态（采集中/已分析/✓闭环）
- **＋ 发起调研** — 填一行研究问题，跳到对话页自动开跑
- **调研对话** — 输入任务实时看 agent 工具调用（SSE），最终结论 Markdown 渲染；同一时间一个任务
- **海外动态** — 16 个精选 Reddit 社区最新帖流；「深度分析」把已加载帖子直接带进对话

命令行同样可用：`npm run agent -- "调研 r/esp32 最近在抱怨什么"`（环境变量同上）。

## 七步流程（agent 自主执行）

```
create 建调研 → probe 探活自动定窗（≤20 页预算，超了缩窗）→ fetch 全量拉取（断点续传）
  → themes 主题表（短词 \b 词边界）→ analyze 五分类+评分卡（普遍度50×严重度30×趋势20）
  → comments 评论树补刀（只抓痛点层候选）→ report 固定格式报告 → verify 数字闭环
```

## 数据

`$DSH_HOME/reddit-research/<调研名>/`（默认 `~/.dsh/reddit-research`；`RR_STUDIES_ROOT` 可覆盖）：`project.json` + `data/<sub>.json` + `themes.json` + `analysis.md` + `comments.md` + `report.md` + `journal.jsonl`，原子写。

## 环境变量

| 变量 | 作用 |
|---|---|
| `RELAY_BASE_URL` / `OPENAI_BASE_URL` | 中转站 OpenAI 兼容根路径（通常 /v1 结尾） |
| `RELAY_API_KEY` / `OPENAI_API_KEY` | 中转站密钥 |
| `RELAY_MODEL` / `OPENAI_MODEL` | 模型名（需支持 function calling） |
| `DSH_HOME` / `RR_STUDIES_ROOT` | 数据根目录 |
| `REDDIT_API_BASE` | Arctic Shift 端点覆盖（测试用） |

## 开发

```bash
npm test           # 26 个单测（五分类判据/词边界/评分卡/趋势/商业信号/KOC/422 重试/断点续传/闭环三查/全链）
npm run smoke      # 离线冒烟：假 Arctic Shift + 工具直调 + 面板 API 全路由 + 集成检查
npm run selftest   # 智能体自测：假 LLM + 假 Arctic Shift，离线跑通七步 + 数字闭环
npm run live       # 真实 API 全链：probe→fetch→analyze→comments→verify（esp32 3 天 ≈ 30s）
```

## 结构

```
server.mjs             集成服务：面板（lib/api.js 路由 + lab 静态）+ 智能体 SSE（/api/agent/run）
agent/agent.mjs        tool-calling 循环 + CLI（runAgent 可程序化调用）
agent/tools.mjs        reddit_research 工具（12 action，与面板共用 lib/ops.js）
agent/prompt.mjs       七步方法论系统提示词
agent/selftest.mjs     离线自测（假 LLM + 假 Arctic Shift）
lib/reddit.js          Arctic Shift 客户端（分页+断点/422 退避/400 快败/空响应重试/防卡死）
lib/analyze.js         标题级五分类 + 评分卡 + 商业信号 + 数据体检 + KOC 检测
lib/comments.js        评论级分析（剔 [removed]/机器人）
lib/verify.js          数字闭环校验器（ID/score/comments/日期三查）
lib/store.js / ops.js  数据持久化 + 业务层（智能体与面板共用）
lib/api.js             /reddit-research 面板路由
lab/                   面板前端（调研库/发起调研/调研对话/海外动态/说明）
skills/reddit-research/ 方法论全文（references/ 保留 api_endpoints + deep_research_10_modules）
```

## 合规与边界

定位：个人/一次性市场与产品研究。Arctic Shift 为未经 Reddit 明确授权的社区档案，此类使用通常被默许但无任何保证。**禁止**做成对外产品功能、用于 AI 模型训练（Reddit 2024+ ToS 明令禁止）、转售数据。**只读**：不含任何发帖/评论/点赞自动化。公开引用保留原帖链接与作者名。

## License

MIT。方法论源自 liangdabiao/reddit-research（Python 全量重写为 Node，零 Python 依赖）；Arctic Shift API 使用受其服务条款约束。
