// Runs the server and restarts it if it exits. Used by the scheduled task so a
// crash (or an accidental kill) does not end the automation for the night.
//
//   node daemon.mjs
//
// Everything the server prints goes to state/server.log (rotated at ~10MB).

import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const logDir = path.join(here, 'state');
const logFile = path.join(logDir, 'server.log');
fs.mkdirSync(logDir, { recursive: true });

const MAX_BYTES = 10 * 1024 * 1024;
let restarts = 0;
let lastStart = 0;

function stamp() {
  return new Date().toLocaleString('zh-CN', { hour12: false });
}

function write(line) {
  try {
    if (fs.existsSync(logFile) && fs.statSync(logFile).size > MAX_BYTES) {
      fs.renameSync(logFile, logFile.replace(/\.log$/, `.${Date.now()}.log`));
    }
    fs.appendFileSync(logFile, `[${stamp()}] ${line}\n`, 'utf8');
  } catch {}
}

function start() {
  lastStart = Date.now();
  const child = spawn(process.execPath, ['src/index.mjs', 'serve'], {
    cwd: here,
    stdio: ['ignore', 'pipe', 'pipe'],
    windowsHide: true,
  });

  const relay = (buf) => {
    const text = buf.toString('utf8').replace(/\s+$/, '');
    if (!text) return;
    for (const line of text.split('\n')) {
      // the server already prefixes its own timestamp; don't double it
      const clean = line.replace(/^\[\d{4}\/\d{1,2}\/\d{1,2} \d{2}:\d{2}:\d{2}\]\s*/, '');
      write(clean);
      console.log(line);
    }
  };
  child.stdout.on('data', relay);
  child.stderr.on('data', relay);

  child.on('exit', (code, signal) => {
    const aliveMs = Date.now() - lastStart;
    write(`[daemon] 服务退出 code=${code} signal=${signal}，运行了 ${Math.round(aliveMs / 1000)} 秒`);

    // If it exits immediately and repeatedly, back off instead of spinning.
    const quickFail = aliveMs < 30000;
    restarts = quickFail ? restarts + 1 : 0;
    const delay = quickFail ? Math.min(60000, 3000 * restarts) : 2000;
    write(`[daemon] ${Math.round(delay / 1000)} 秒后重启（连续快速失败 ${restarts} 次）`);
    setTimeout(start, delay);
  });

  write(`[daemon] 已启动 pid=${child.pid}`);
}

process.on('SIGINT', () => { write('[daemon] 收到 SIGINT，退出'); process.exit(0); });
process.on('SIGTERM', () => { write('[daemon] 收到 SIGTERM，退出'); process.exit(0); });

write('[daemon] 守护进程启动');
start();
