const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..', '..', '..');
const pidFile = path.join(root, 'instance', 'playwright-e2e.pid');
const serverScript = path.join(root, 'frontend', 'tests', 'e2e', 'server.py');

const delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

module.exports = async function setup() {
  fs.mkdirSync(path.dirname(pidFile), { recursive: true });
  const server = spawn(process.env.PYTHON || 'python', [serverScript], {
    cwd: root,
    env: {
      ...process.env,
      LIBRARY_ENV: 'test',
      LIBRARY_E2E_DATABASE: path.join(root, 'instance', 'playwright-e2e.db'),
      LIBRARY_SECRET_KEY: 'playwright-e2e-secret',
    },
    stdio: 'ignore',
    windowsHide: true,
  });
  fs.writeFileSync(pidFile, String(server.pid), 'utf8');

  let exited = false;
  let exitCode;
  server.once('exit', (code) => {
    exited = true;
    exitCode = code;
  });

  for (let attempt = 0; attempt < 120; attempt += 1) {
    if (exited) throw new Error(`E2E Flask server exited before startup (code ${exitCode}).`);
    try {
      const response = await fetch('http://127.0.0.1:8000/livez');
      if (response.ok) return;
    } catch (_) {
      // The server is still starting.
    }
    await delay(500);
  }

  throw new Error('Timed out waiting for the E2E Flask server.');
};
