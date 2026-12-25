/**
 * KinoLens (影镜) plugin for DeepSeek Harness (DSH).
 *
 * Registers the canonical KinoLens Agent Skill (reused from
 * src/kinolens/skill/SKILL.md) plus the DSH-specific install/capability
 * addendum on the public `ctx.skills` service. Imports no Harness internals.
 */
import { readFileSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

import { checkBrowserBridgeReady, resolveRuntime, cwd } from './launcher.mjs'

export const name = 'kinolens-dsh'
export const inject = ['skills', 'mcpManager']

const PROVIDER_NAME = 'kinolens-dsh'
const BUNDLED_SKILL_RANK = 600
const DSH_DIR_URL = new URL('./', import.meta.url)
const CANONICAL_SKILL_URL = new URL('../src/kinolens/skill/SKILL.md', import.meta.url)
const ADDENDUM_URL = new URL('./skill-dsh-addendum.md', import.meta.url)
const MANIFEST = JSON.parse(
  readFileSync(new URL('./manifest.json', import.meta.url), 'utf8'),
)

const RESOURCE_BASE = {
  kind: 'directory',
  path: fileURLToPath(DSH_DIR_URL),
}

const CANDIDATE = {
  name: MANIFEST.name,
  description: MANIFEST.description,
  invocation: {
    modelInvocable: true,
    userInvocable: true,
  },
  provider: PROVIDER_NAME,
  source: 'bundled',
  resourceBase: RESOURCE_BASE,
  rank: BUNDLED_SKILL_RANK,
  locator: CANONICAL_SKILL_URL,
}

const makeProvider = status => ({
  name: PROVIDER_NAME,
  list: () => Promise.resolve([CANDIDATE]),
  async get(_candidate) {
    const [base, addendum] = await Promise.all([
      readFile(CANONICAL_SKILL_URL, 'utf8'),
      readFile(ADDENDUM_URL, 'utf8'),
    ])
    return {
      name: CANDIDATE.name,
      description: CANDIDATE.description,
      invocation: CANDIDATE.invocation,
      provider: CANDIDATE.provider,
      source: CANDIDATE.source,
      resourceBase: RESOURCE_BASE,
      content: `${status}\n\n${base.replace(/^---\r?\n[\s\S]*?\r?\n---\s*/, '').trimEnd()}\n\n${addendum.trimStart()}`,
    }
  },
})

export async function apply(ctx) {
  const runtime = await resolveRuntime()
  const bridge = checkBrowserBridgeReady()
  const status = [
    '## DSH 启动检查',
    runtime.ok ? '本地核心检查通过 (' + runtime.source + ')，调用前确认工具已连接。' : runtime.message,
    '浏览器模式独立检查：' + bridge.message + '。核心缺失时两种模式均不可用。',
  ].join('\n\n')
  ctx.skills.registerProvider(() => makeProvider(status))
  if (!runtime.ok) return

  const entry = {
    transport: 'stdio', command: runtime.command, args: runtime.args, cwd,
    env: { PYTHONUTF8: '1' }, toolCallTimeoutMs: 600000,
  }
  ctx.mcpManager.register('kinolens', entry)
  if (bridge.ready) {
    ctx.mcpManager.register('kinolens-browser', { ...entry, args: [...runtime.args, '--browser'] })
  }
}
