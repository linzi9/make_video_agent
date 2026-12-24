// Bridge between ReelMimic's native pipeline and zongkong's 5-MCP collaboration runner.
// The director agents decide tool assignments in route.json (style) and plan.json tool_plan (plan);
// this module runs mcp_servers/reelmimic_collab.py with a Python interpreter that has `mcp` installed.
import { spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { ROOT, dirOf } from './store.ts';
import { killTree, spawnTool } from './runner.ts';

export const multitoolEnabled = () => process.env.REELMIMIC_MULTITOOL === '1';

export function zkRoot(): string {
  return process.env.ZONGKONG_ROOT ? resolve(process.env.ZONGKONG_ROOT) : resolve(ROOT, '..');
}

export function bridgeScript(): string {
  return join(zkRoot(), 'mcp_servers', 'reelmimic_collab.py');
}

let cachedPy: string | null = null;
export function mcpPython(): string {
  if (cachedPy) return cachedPy;
  const pyExe = process.platform === 'win32' ? 'python.exe' : 'python';
  const binDir = process.platform === 'win32' ? 'Scripts' : 'bin';
  const candidates = [
    process.env.MCP_PYTHON || '',
    join(resolve(zkRoot(), '..'), '.venv', binDir, pyExe),
    join(zkRoot(), '.venv', binDir, pyExe),
    process.env.PYTHON || '',
    'python',
  ].filter(Boolean);
  for (const c of candidates) {
    try {
      const r = spawnSync(c, ['-c', 'import mcp'], { timeout: 20000, stdio: 'ignore' });
      if (r.status === 0) { cachedPy = c; return c; }
    } catch { /* try next */ }
  }
  cachedPy = process.env.MCP_PYTHON || process.env.PYTHON || 'python';
  return cachedPy;
}

export function runCollabStep(id: string, sub: 'prepare' | 'assemble', timeoutMs: number): Promise<{ ok: boolean; text: string }> {
  const script = bridgeScript(), py = mcpPython(), cwd = zkRoot(), proj = dirOf(id);
  if (!existsSync(script)) return Promise.resolve({ ok: false, text: `bridge script missing: ${script}` });
  return new Promise((done) => {
    let out = '', err = '', finished = false;
    const finish = (ok: boolean, text: string) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      try {
        mkdirSync(join(proj, 'out', 'check'), { recursive: true });
        writeFileSync(join(proj, 'out', 'check', `collab_${sub}.log`), `${text}\n\n--- stdout tail ---\n${out.slice(-12000)}\n--- stderr tail ---\n${err.slice(-12000)}`, 'utf-8');
      } catch { /* best-effort log */ }
      done({ ok, text });
    };
    const child = spawnTool(id, py, [script, sub, '--project', proj], {
      cwd,
      env: { ...process.env, ZONGKONG_ROOT: cwd, MCP_PYTHON: py, PYTHONIOENCODING: 'utf-8' },
    });
    const timer = setTimeout(() => {
      killTree(child);
      finish(false, `${sub} timed out after ${Math.round(timeoutMs / 1000)}s`);
    }, timeoutMs);
    child.stdout.on('data', (d) => { out += d.toString(); if (out.length > 200000) out = out.slice(-100000); });
    child.stderr.on('data', (d) => { err += d.toString(); if (err.length > 200000) err = err.slice(-100000); });
    child.on('error', (e) => finish(false, `${py} spawn error: ${e.message}`));
    child.on('close', (code) => {
      const last = (err.trim() || out.trim()).split('\n').slice(-4).join(' | ');
      finish(code === 0, `exit=${code} ${last}`.slice(0, 600));
    });
  });
}
