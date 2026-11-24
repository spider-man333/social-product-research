# 独立调研智能体（不依赖 dsh）

用**任意 OpenAI 兼容中转站**驱动这套 Reddit 调研管线：tool-calling 循环 + `reddit_research` 工具（12 个 action，与 dsh 版参数面一致）+ 七步方法论提示词。数据落在 `DSH_HOME/reddit-research/<调研名>/`（默认 `~/.dsh/reddit-research`，与 dsh 面板/5188 预览共用）。

## 配置

```powershell
$env:RELAY_BASE_URL = "https://你的中转站/v1"   # OpenAI 兼容根路径，通常以 /v1 结尾
$env:RELAY_API_KEY  = "sk-xxx"
$env:RELAY_MODEL    = "deepseek-chat"           # 任何支持 function calling 的模型
```

也接受 `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL`，或用 `--base-url --api-key --model` 旗标传入。

## 运行

```powershell
npm run agent -- "调研一下 r/esp32 最近在抱怨什么"   # 单任务
npm run agent                                       # 交互模式（每行一个任务，exit 退出）
npm run agent -- --max-rounds 60 "假发品类值不值得做，深度调研"
node agent/selftest.mjs                             # 离线自测（假 LLM + 假 Arctic Shift，零网络零密钥）
```

## 行为

- 模型按七步流程自主调用工具：create → probe（自动定窗）→ fetch（断点续传）→ themes（\b 词边界）→ analyze（五分类+评分卡）→ comments（痛点层补刀）→ report → **verify 数字闭环**（没跑 verify 会自动被追补）。
- 每轮工具调用与回执摘要打印到 stderr，最终报告输出到 stdout。
- 4xx 诊断：404 → base_url 缺 `/v1`；401/403 → key 错；400 提到 tool/function → 模型不支持 function calling，换模型。
- 数据与 dsh 插件同目录，报告可在面板（dsh Web 侧栏或 `npm run dev` 的 5188 预览）里查看。

## 文件

- `agent.mjs` — 循环 + CLI（`runAgent` 可被程序化调用）
- `tools.mjs` — `reddit_research` 工具（移植自 `src/host.js`，去 dsh 依赖）
- `prompt.mjs` — 系统提示词（蒸馏自 `skills/reddit-research/SKILL.md`）
- `selftest.mjs` — 离线自测
