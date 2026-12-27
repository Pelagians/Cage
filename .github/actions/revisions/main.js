// Use the runner's native post-job hook without a bundled npm dependency.
const { spawnSync } = require('node:child_process');
const path = require('node:path');

function run(phase) {
  const result = spawnSync('python3', ['-I', path.join(__dirname, 'action.py'), phase], { stdio: 'inherit' });
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 1;
}

if (require.main === module) run('main');
module.exports = run;
