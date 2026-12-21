const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

module.exports = async function teardown() {
  const root = path.resolve(__dirname, '..', '..', '..');
  const pidFile = path.join(root, 'instance', 'playwright-e2e.pid');
  if (!fs.existsSync(pidFile)) return;

  const pid = Number(fs.readFileSync(pidFile, 'utf8').trim());
  if (!Number.isInteger(pid) || pid <= 0) return;

  try {
    if (process.platform === 'win32') {
      execFileSync('taskkill', ['/pid', String(pid), '/t', '/f'], { stdio: 'ignore' });
    } else {
      process.kill(pid, 'SIGTERM');
    }
  } catch (_) {
    // The Playwright webServer plugin may have already stopped the process.
  } finally {
    fs.rmSync(pidFile, { force: true });
  }
};
