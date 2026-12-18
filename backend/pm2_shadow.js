// Runs the shadow strategies once (scripts/shadow.py run). pm2 starts it on a cron schedule; see ecosystem.config.js.
const { spawn, execSync } = require('child_process');
const path = require('path');

let pythonPath = 'python';
for (const name of ['python3', 'python']) {
  try {
    pythonPath = execSync(`where ${name}`, { windowsHide: true, shell: true }).toString().split('\n')[0].trim();
    break;
  } catch {}
}

const proc = spawn(pythonPath, [path.join(__dirname, '..', 'scripts', 'shadow.py'), 'run'], {
  cwd: __dirname,
  shell: false,
  windowsHide: true,
  stdio: 'inherit',
  env: { ...process.env, PYTHONUNBUFFERED: '1' },
});

proc.on('exit', (code) => process.exit(code ?? 1));
