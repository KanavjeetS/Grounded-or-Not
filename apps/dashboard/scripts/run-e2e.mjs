import { createHash, randomBytes } from 'node:crypto';
import { execFileSync, spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { basename, dirname, resolve, sep, join } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';

const dashboardDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const repoRoot = resolve(dashboardDir, '../..');
const tempParent = resolve(tmpdir());
const workDir = mkdtempSync(join(tempParent, 'grounded-dashboard-e2e-'));
const demoDir = join(workDir, 'signed-demo');
const tenantKeysFile = join(workDir, 'tenant-api-keys.json');
const stateFile = join(workDir, 'active-demo-state.json');

try {
  execFileSync('uv', ['run', '--locked', 'python', 'scripts/create_synthetic_active_policy_demo.py', '--out', demoDir], {
    cwd: repoRoot,
    stdio: 'inherit',
  });

  const token = randomBytes(48).toString('base64url');
  const tokenHash = createHash('sha256').update(token, 'ascii').digest('hex');
  writeFileSync(tenantKeysFile, JSON.stringify({
    schema_version: '1',
    keys: [{
      key_id: 'dashboard-e2e', tenant_id: 'synthetic-tenant', token_sha256: tokenHash,
      scopes: ['policy:read', 'verification:run'],
    }],
  }, null, 2), { encoding: 'utf8', mode: 0o600 });
  writeFileSync(stateFile, JSON.stringify({ demoDir, token }), { encoding: 'utf8', mode: 0o600 });

  const childEnv = { ...process.env };
  delete childEnv.GROUNDED_API_KEY;
  delete childEnv.GROUNDED_API_KEY_FILE;
  childEnv.GROUNDED_E2E_ACTIVE_DEMO_STATE = stateFile;
  childEnv.GROUNDED_E2E_TENANT_KEYS_FILE = tenantKeysFile;
  childEnv.GROUNDED_E2E_POLICY_STORE_DIR = join(demoDir, 'policy-store');
  childEnv.GROUNDED_E2E_POLICY_KEYRINGS_DIR = join(demoDir, 'tenant-keyrings');

  const cli = resolve(dashboardDir, 'node_modules/@playwright/test/cli.js');
  const result = spawnSync(process.execPath, [cli, 'test'], { cwd: dashboardDir, env: childEnv, stdio: 'inherit' });
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 1;
} finally {
  const target = resolve(workDir);
  if (dirname(target) !== tempParent || !basename(target).startsWith('grounded-dashboard-e2e-') ||
      !(target + sep).startsWith(tempParent + sep)) {
    throw new Error('Refusing to remove an unexpected dashboard E2E temp path.');
  }
  rmSync(target, { recursive: true, force: true });
}
