import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

// The rules of the agents stay short, in one place, and without broken references.
// The limits come from documentation/00_getting_started/AGENT_PROCESS_SPEC.md. The first
// CI job runs this file on every pull request, also when only the rules changed.

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const PROCESS = { names: ['cronos-implement', 'cronos-review', 'cronos-specify'], words: 700 }
const KNOWLEDGE = { count: 6, words: 800 }
const ANNEX = { path: '.agents/skills/cronos-frontend/ui-rules.md', words: 750 }
const AGENTS_WORDS = 1000

const read = (root, path) => readFileSync(join(root, path), 'utf8').replaceAll('\r\n', '\n')
const wordsOf = (text) => text.split(/\s+/).filter(Boolean).length
const markdownIn = (root, folder) => (existsSync(join(root, folder))
  ? readdirSync(join(root, folder), { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && entry.name.endsWith('.md'))
    .map((entry) => join(entry.parentPath, entry.name).slice(root.length + 1).replaceAll('\\', '/')).sort()
  : [])

const withoutCode = (text) => text.replace(/^```[\s\S]*?^```/gm, '')

// The anchors that GitHub gives to the headings of a file.
function anchorsOf(text) {
  const seen = new Map()
  return new Set([...withoutCode(text).matchAll(/^#{1,6} (.+)$/gm)].map(([, title]) => {
    const slug = title.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1').trim().toLowerCase().replace(/[^\p{L}\p{N}\s_-]/gu, '').replaceAll(' ', '-')
    const repeated = seen.get(slug) ?? 0
    seen.set(slug, repeated + 1)
    return repeated ? `${slug}-${repeated}` : slug
  }))
}

function brokenLinks(root, path) {
  const problems = []
  for (const [, target] of withoutCode(read(root, path)).matchAll(/\]\(([^)\s]+)(?: "[^"]*")?\)/g)) {
    if (/^[a-z]+:/i.test(target)) continue
    const [file, anchor] = decodeURIComponent(target).split('#')
    const linked = file ? join(root, dirname(path), file) : join(root, path)
    if (!existsSync(linked)) problems.push(`${path}: broken link ${target}`)
    else if (anchor && linked.endsWith('.md') && !anchorsOf(readFileSync(linked, 'utf8').replaceAll('\r\n', '\n')).has(anchor)) {
      problems.push(`${path}: no heading for ${target}`)
    }
  }
  return problems
}

// `backend/app/{a,b}.py` names two files. A path with `<` or `*` is a pattern, not a file.
const LOCAL_ONLY = /^\.agents\/ai-orchestration\//
function missingPaths(root, path) {
  // A path counts alone and inside a command, in a code span or in a code block.
  // A test name (`file.py::test`) or the punctuation after a path is not part of it.
  const code = [...read(root, path).matchAll(/^```[\s\S]*?^```|`[^`\n]+`/gm)].map(([span]) => span).join('\n')
  const named = [...code.matchAll(/(?<![\w./<>-])(?:backend|frontend|scripts|documentation|\.agents|\.claude|\.github)\/[^`\s"')]*/g)].map(([name]) => name)
  return named.flatMap((name) => {
    const [, before, options, after] = /^(.*)\{(.+)\}(.*)$/.exec(name) ?? [null, name, '', '']
    return options.split(',').map((option) => `${before}${option}${after}`)
  }).filter((name) => !/[<*]/.test(name) && !LOCAL_ONLY.test(name) && !existsSync(join(root, name.replace(/(:.*|[,;.]+)$/, ''))))
    .map((name) => `${path}: ${name} does not exist`)
}

export function ruleProblems(root) {
  const problems = []
  const limit = (path, words) => {
    const count = wordsOf(read(root, path))
    if (count > words) problems.push(`${path}: ${count} words, the limit is ${words}`)
  }
  const skills = readdirSync(join(root, '.agents/skills')).filter((name) => name.startsWith('cronos-')).sort()
  const knowledge = skills.filter((name) => !PROCESS.names.includes(name))
  if (knowledge.length > KNOWLEDGE.count) problems.push(`${knowledge.length} knowledge skills, the limit is ${KNOWLEDGE.count}: ${knowledge.join(', ')}`)
  limit('AGENTS.md', AGENTS_WORDS)
  for (const name of skills) {
    const source = `.agents/skills/${name}/SKILL.md`
    limit(source, PROCESS.names.includes(name) ? PROCESS.words : KNOWLEDGE.words)
    const frontmatter = /^---\n[\s\S]*?\n---\n/.exec(read(root, source))?.[0]
    const adapter = `.claude/skills/${name}/SKILL.md`
    const expected = `${frontmatter}\n# ${name} (adapter)\n\nThe source of this skill is \`${source}\`.\nRead that file now and follow it. Do not edit this adapter; edit the source instead.\n`
    if (!existsSync(join(root, adapter)) || read(root, adapter) !== expected) problems.push(`${adapter}: not equal to its skill`)
  }
  for (const name of readdirSync(join(root, '.claude/skills'))) {
    if (!skills.includes(name)) problems.push(`.claude/skills/${name}: no skill has this name`)
  }
  const skillFiles = skills.flatMap((name) => markdownIn(root, `.agents/skills/${name}`))
  for (const extra of skillFiles.filter((path) => !path.endsWith('/SKILL.md') && path !== ANNEX.path)) problems.push(`${extra}: only the UI rules may be an annex`)
  limit(ANNEX.path, ANNEX.words)
  const agentFiles = ['AGENTS.md', '.agents/README.md', '.agents/PROCESS_LOG.md', ...skillFiles, ...markdownIn(root, '.claude/agents'), ...markdownIn(root, '.claude/skills')]
  for (const path of agentFiles) problems.push(...brokenLinks(root, path), ...missingPaths(root, path))
  for (const path of ['README.md', '.github/agents/Agent_Cronos.md', ...markdownIn(root, 'documentation')]) problems.push(...brokenLinks(root, path))
  return problems
}

test('the rules of the agents respect their limits and have no broken reference', () => {
  assert.deepEqual(ruleProblems(ROOT), [])
})

test('each broken rule is found', () => {
  const copy = mkdtempSync(join(tmpdir(), 'cronos-rules-'))
  try {
    // Only the tracked files: a developer machine also has ignored folders.
    const tracked = execFileSync('git', ['ls-files', '-co', '--exclude-standard'], { cwd: ROOT, encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }) // NOSONAR - git from PATH, as in the runner
      .split('\n').filter((path) => path && existsSync(join(ROOT, path)))
    for (const path of tracked) {
      mkdirSync(dirname(join(copy, path)), { recursive: true })
      if (path.endsWith('.md')) cpSync(join(ROOT, path), join(copy, path))
      else writeFileSync(join(copy, path), '')
    }
    assert.deepEqual(ruleProblems(copy), [])
    const domain = read(copy, '.agents/skills/cronos-domain/SKILL.md')
    const valid = '`pytest backend/app/main.py::test_x` `backend/app/main.py:app` `cat scripts/test.mjs; ls` `scripts/test.mjs, scripts/ci-budget.mjs`'
    writeFileSync(join(copy, '.agents/skills/cronos-domain/SKILL.md'), `${domain}\n${valid}\n`)
    assert.deepEqual(ruleProblems(copy), [])
    writeFileSync(join(copy, '.agents/skills/cronos-domain/SKILL.md'), domain)
    const long = 'word '.repeat(1001)
    for (const [path, addition, expected] of [
      ['AGENTS.md', long, /AGENTS\.md: \d+ words, the limit is 1000/],
      ['.agents/skills/cronos-review/SKILL.md', long, /cronos-review\/SKILL\.md: \d+ words, the limit is 700/],
      ['.agents/skills/cronos-domain/SKILL.md', long, /cronos-domain\/SKILL\.md: \d+ words, the limit is 800/],
      [ANNEX.path, long, /ui-rules\.md: \d+ words, the limit is 750/],
      ['.agents/skills/cronos-domain/SKILL.md', '[a](../missing.md)', /broken link \.\.\/missing\.md/],
      ['.agents/skills/cronos-domain/SKILL.md', '[a](../../../AGENTS.md#nothing)', /no heading for/],
      ['.agents/skills/cronos-domain/SKILL.md', '`backend/app/missing.py`', /backend\/app\/missing\.py does not exist/],
      ['.agents/skills/cronos-domain/SKILL.md', '`node scripts/missing.mjs --all`', /scripts\/missing\.mjs does not exist/],
      ['.agents/skills/cronos-domain/SKILL.md', '```\nnode scripts/missing.mjs\n```', /scripts\/missing\.mjs does not exist/],
      ['.agents/skills/cronos-domain/SKILL.md', '[a](../missing.md "title")', /broken link \.\.\/missing\.md/],
      ['.claude/agents/cronos-worker.md', '`scripts/missing.mjs`', /scripts\/missing\.mjs does not exist/],
      ['AGENTS.md', '[a](MISSING.md)', /AGENTS\.md: broken link MISSING\.md/],
      ['.agents/README.md', '[a](MISSING.md)', /README\.md: broken link MISSING\.md/],
      ['.agents/PROCESS_LOG.md', '[a](MISSING.md)', /PROCESS_LOG\.md: broken link MISSING\.md/],
      ['README.md', '[a](MISSING.md)', /broken link MISSING\.md/],
      ['.github/agents/Agent_Cronos.md', '[a](MISSING.md)', /broken link MISSING\.md/],
      ['.claude/skills/cronos-domain/SKILL.md', 'changed', /not equal to its skill/],
      ['documentation/00_getting_started/GLOSSARY.md', '[a](MISSING.md)', /broken link MISSING\.md/],
    ]) {
      const before = read(copy, path)
      writeFileSync(join(copy, path), `${before}\n${addition}\n`)
      assert.match(ruleProblems(copy).join('\n'), expected)
      writeFileSync(join(copy, path), before)
    }
    mkdirSync(join(copy, '.agents/skills/cronos-extra'))
    writeFileSync(join(copy, '.agents/skills/cronos-extra/SKILL.md'), '---\nname: cronos-extra\n---\n')
    writeFileSync(join(copy, '.agents/skills/cronos-domain/more.md'), 'text')
    mkdirSync(join(copy, '.claude/skills/cronos-old'))
    const found = ruleProblems(copy).join('\n')
    assert.match(found, /7 knowledge skills/)
    assert.match(found, /cronos-domain\/more\.md: only the UI rules may be an annex/)
    assert.match(found, /\.claude\/skills\/cronos-old: no skill has this name/)
  } finally {
    rmSync(copy, { recursive: true, force: true })
  }
})
