import os from 'node:os';
import { loadConfig, ensureDirs, log } from './config.mjs';
import { ensureBrowser, checkLogin } from './browser.mjs';
import { collect } from './collector.mjs';
import { createServer, startScheduler, dateModeActive } from './server.mjs';
import { startPipeline } from './pipeline.mjs';

const cmd = process.argv[2] || 'serve';
const cfg = loadConfig();
await ensureDirs(cfg);

if (cmd === 'once') {
  log('单次采集开始...');
  await ensureBrowser(cfg);
  const login = await checkLogin(cfg);
  if (!login.loggedIn) {
    log('Reddit 未登录，请先在调试 Chrome 中登录。');
    process.exit(2);
  }
  const runCfg = { ...cfg, maxPosts: Number(cfg.countMode?.count) || Number(cfg.dateMode?.countPerRun) || cfg.maxPosts };
  const { posts, run } = await collect(runCfg, { onProgress: (p) => log(p.message) });
  log(`完成：本次 ${posts.length} 条，文档 ${run.docCount} 个。文档目录：${cfg.reportDir}`);
  process.exit(0);
}

if (cmd === 'check') {
  await ensureBrowser(cfg);
  const login = await checkLogin(cfg);
  log(login.loggedIn ? `已登录${login.name ? '：' + login.name : ''}` : '未登录');
  process.exit(login.loggedIn ? 0 : 1);
}

if (cmd === 'serve' || cmd === 'scheduler') {
  let sched = null;
  let pipe = null;
  const { server, runOnce, status, applyPipelineProgress, isBusy, setStageStatus, registerPipelineControl } = createServer(cfg, {
    onModeChange: () => { if (sched) sched.arm(); },
    onPipelineChange: () => { if (pipe) pipe.arm(); },
  });
  sched = startScheduler(cfg, runOnce, status);
  pipe = startPipeline(cfg, {
    isBusy,
    setStageStatus,
    onProgress: (p) => {
      applyPipelineProgress(p);
      if (p.phase === 'stage') log(`[流水线] ${p.stageName}${p.detail ? ' · ' + p.detail : ''}`);
      else if (p.phase === 'error') log(`[流水线] 失败：${p.message}`);
    },
  });
  // 把流水线实例交给 server，供单阶段启停接口使用
  registerPipelineControl?.(pipe);

  server.listen(cfg.webPort, cfg.host || '127.0.0.1', () => {
    const nets = Object.values(os.networkInterfaces()).flat()
      .filter((n) => n && n.family === 'IPv4' && !n.internal)
      .map((n) => n.address);
    log(`Web 面板：http://127.0.0.1:${cfg.webPort}`);
    for (const ip of nets) log(`内网访问：http://${ip}:${cfg.webPort}`);
    if (cfg.host === '127.0.0.1') log('（当前仅本机可访问，把 config.json 的 host 改成 0.0.0.0 可让内网访问）');
    if (cmd === 'scheduler') log('调度器运行中，请在网页里选择模式。');
  });

  const shutdown = () => { log('正在退出...'); process.exit(0); };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);
} else {
  log('未知命令。可用：serve | once | scheduler | check');
  process.exit(1);
}
