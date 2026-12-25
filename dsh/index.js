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

export const name = 'kinolens-dsh'
export const inject = ['skills']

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

const provider = {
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
      content: `${base.trimEnd()}\n\n${addendum.trimStart()}`,
    }
  },
}

/**
 * Register the KinoLens skill provider on `ctx.skills`.
 * @param {any} ctx
 */
export function apply(ctx) {
  if (!ctx?.skills?.registerProvider) {
    ctx?.logger?.warn?.('kinolens-dsh: ctx.skills is unavailable; skill not registered')
    return
  }
  ctx.skills.registerProvider(() => provider)
}
