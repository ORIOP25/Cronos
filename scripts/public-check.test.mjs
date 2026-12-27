import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import {
  attempt,
  emptyResult,
  exitCode,
  findText,
  hidePrivatePaths,
  keyKind,
  knownValues,
  main,
  missingTools,
  parseArgs,
  privateWords,
  requireLists,
  summary,
  workflowRisks,
} from './public-check.mjs'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')

test('parseArgs reads the options, repeats --env-file and rejects an unknown option', () => {
  const options = parseArgs([
    '--private-words', 'C:/words.txt',
    '--env-file', 'C:/one.env',
    '--env-file', 'C:/two.env',
    '--out', 'C:/out',
    '--max-runs', '12',
  ])
  assert.deepEqual(options, {
    privateWords: 'C:/words.txt',
    envFiles: ['C:/one.env', 'C:/two.env'],
    out: 'C:/out',
    maxRuns: 12,
  })
  assert.equal(parseArgs([]).out, join(root, '.test-artifacts', 'public-check'))
  assert.throws(() => parseArgs(['--unknown']), /desconhecida/)
})

test('knownValues keeps secret values and drops short, test and local ones', () => {
  const good = 'abc' + 'def' + '1234567'
  const quoted = 'quoted' + '1234567890'
  const digits = '123' + '456' + '789' + '012'
  const env = [
    `API_KEY=${good}`,
    `PASSWORD="${quoted}"`,
    `DB_PASSWORD='${digits}'`,
    `PUBLIC_URL=https://example.com/${'abcdefghijkl'}`,
    'DATABASE_URL=postgresql://user:pass@db:5432/app',
    'CACHE_URL=redis://redis:6379/0',
    'LOCAL_URL=http://localhost:8000/abcdefghijkl',
    'IP_URL=http://127.0.0.1:8000/abcdefghijkl',
    'CLERK_PUBLISHABLE_KEY=pk_test_abcdefghijkl',
    `TURNSTILE_SECRET_KEY=1x${'0'.repeat(31)}AA`,
    'API_SECRET=short',
    'NAME=abcdefghijklmno',
  ].join('\n')
  assert.deepEqual(knownValues(env), [
    { name: 'API_KEY', value: good }, { name: 'PASSWORD', value: quoted }, { name: 'DB_PASSWORD', value: digits },
    { name: 'PUBLIC_URL', value: `https://example.com/${'abcdefghijkl'}` },
  ])
})

test('privateWords trims, drops empty lines and removes duplicates ignoring case and accents', () => {
  const words = privateWords('  Escola Secundária  \n\nESCOLA SECUNDARIA\nescola secundária\n  Árvore Grande  \narvore grande\n')
  assert.deepEqual(words, ['Escola Secundária', 'Árvore Grande'])
})

test('findText names the setting or the line of the word, and never returns the text', () => {
  const secret = 'S3cr' + '3tValue12345'
  const found = findText(`segredo ${secret} e escola secundaria`, {
    values: [{ name: 'API_KEY', value: secret }, { name: 'OTHER', value: 'otherValue12345' }],
    words: ['Escola Secundária', 'Professor'],
  })
  assert.deepEqual(found, [
    { kind: 'known secret API_KEY' },
    { kind: 'private word', index: 0 },
  ])
  const encoded = JSON.stringify(found)
  assert.equal(encoded.includes(secret), false)
  assert.equal(encoded.toLowerCase().includes('escola'), false)
})

test('workflowRisks finds risky triggers, self-hosted runners and unguarded secrets', () => {
  const files = [
    { path: '.github/workflows/a.yml', text: 'on:\n  pull_request_target:\n' },
    { path: '.github/workflows/b.yml', text: 'on:\n  workflow_run:\n' },
    {
      path: '.github/workflows/c.yml',
      text: 'on: pull_request\njobs:\n  build:\n    runs-on: [self-hosted, linux]\n    steps:\n      - run: echo hi\n',
    },
    {
      path: '.github/workflows/d.yml',
      text: 'on: pull_request\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ secrets.DEPLOY_KEY }}\n',
    },
    {
      path: '.github/workflows/e.yml',
      text: 'on: pull_request\njobs:\n  build:\n    if: github.event.pull_request.head.repo.full_name == github.repository\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ secrets.DEPLOY_KEY }}\n',
    },
    {
      path: '.github/workflows/f.yml',
      text: 'on: push\njobs:\n  call:\n    uses: org/repo/.github/workflows/x.yml@main\n    secrets: inherit\n',
    },
    {
      path: '.github/workflows/g.yml',
      text: 'on: pull_request\njobs:\n  build:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ secrets.GITHUB_TOKEN }}\n',
    },
  ]
  assert.deepEqual(workflowRisks(files), [
    { path: '.github/workflows/a.yml', kind: 'pull_request_target' },
    { path: '.github/workflows/b.yml', kind: 'workflow_run' },
    { path: '.github/workflows/c.yml', kind: 'self-hosted' },
    { path: '.github/workflows/d.yml', kind: 'secrets' },
  ])
})

test('summary gives OK or the number of findings and always the two warnings', () => {
  const empty = {
    sections: {
      history: { findings: [] },
      ciLogs: { findings: [] },
      ciArtifacts: { findings: [] },
      pullRequests: { findings: [] },
      workflows: { findings: [] },
    },
  }
  assert.equal(exitCode(empty), 0)
  const result = {
    sections: {
      ...empty.sections,
      history: {
        findings: [{ section: 'history', commit: 'abc123', file: 'a.txt', kind: 'known secret', index: 0 }],
      },
    },
  }
  const lines = summary(result).split('\n')
  assert.equal(lines[0], 'Ficheiros e histórico: 1')
  assert.equal(lines[1], 'Registos do CI: OK')
  assert.equal(lines[2], 'Ficheiros guardados pelo CI: OK')
  assert.equal(lines[3], 'Pull requests e comentários: OK')
  assert.equal(lines[4], 'Testes de pessoas de fora: OK')
  assert.match(lines[5], /a\.txt/)
  assert.match(lines[5], /abc123/)
  assert.match(lines[5], /known secret/)
  assert.equal(lines.at(-2), 'Depois de tornar público, exigir aprovação para todos os testes de pessoas de fora (Settings > Actions > General).')
  assert.equal(lines.at(-1), 'Qualquer pessoa passa a ver o código, o histórico e o email dos commits. Uma cópia feita nesse período não se apaga.')
  assert.equal(exitCode(result), 1)
})

test('a check without its tool, or that fails, is never OK', async () => {
  const missing = missingTools({ run: () => ({ status: 1 }) })
  const result = emptyResult()
  let ran = 0
  await attempt(result, ['history'], missing.docker, () => { ran += 1 })
  await attempt(result, ['ciLogs', 'ciArtifacts'], missing.gh, () => { ran += 1 })
  assert.equal(ran, 0)
  await attempt(result, ['pullRequests'], null, () => { throw new Error('gh falhou') })
  const text = summary(result)
  assert.match(text, /^Ficheiros e histórico: não verificado: Docker indisponível$/m)
  assert.match(text, /^Registos do CI: não verificado: gh indisponível$/m)
  assert.match(text, /^Pull requests e comentários: não verificado: gh falhou$/m)
  assert.equal(exitCode(result), 2)
})

test('a check with its tool runs, and counts as verified', async () => {
  const missing = missingTools({ run: () => ({ status: 0 }) })
  const result = emptyResult()
  await attempt(result, ['history'], missing.docker, () => result.sections.history.findings.push({ kind: 'x' }))
  assert.equal(result.sections.history.findings.length, 1)
  assert.equal(exitCode(result), 1)
})

test('a finding names its setting, and many equal findings become one line', () => {
  assert.equal(keyKind({ RuleID: 'generic-api-key', Match: 'CI_APP_PASSWORD: REDACTED' }), 'generic-api-key CI_APP_PASSWORD')
  assert.equal(keyKind({ RuleID: 'jwt', Match: 'REDACTED' }), 'jwt')
  const result = emptyResult()
  result.sections.ciLogs.findings = Array.from({ length: 11 }, (_, index) => ({ run: index + 1, file: 'a.txt', kind: 'jwt' }))
  result.sections.ciArtifacts.findings = [{ artifact: 1, file: 'b', kind: 'jwt' }, { artifact: 2, file: 'b', kind: 'jwt' }]
  const lines = summary(result).split('\n').filter((line) => line.startsWith('- '))
  assert.deepEqual(lines, [
    '- Registos do CI: run 1, a.txt jwt (11 vezes, esta é a primeira)',
    '- Ficheiros guardados pelo CI: artefacto 1, b jwt',
    '- Ficheiros guardados pelo CI: artefacto 2, b jwt',
  ])
})

test('a short private word counts only alone, and a comment is not part of a secret', () => {
  assert.equal(findText('A escola AEX abre.', { words: ['AEX'] }).length, 1)
  assert.equal(findText('caexa', { words: ['AEX'] }).length, 0)
  assert.throws(() => privateWords('AE'), /menos de 3 letras/)
  assert.deepEqual(knownValues('API_KEY=abcdefghijklmno # prod\nB_KEY="abcdefghijkl#1" # x'), [
    { name: 'API_KEY', value: 'abcdefghijklmno' },
    { name: 'B_KEY', value: 'abcdefghijkl#1' },
  ])
})

test('a missing list is never OK, and the name of a file does not show a private word', () => {
  const result = emptyResult()
  requireLists(result, { values: [{ name: 'A_KEY', value: 'abcdefghijkl' }], words: [] })
  assert.equal(exitCode(result), 2)
  assert.match(summary(result), /Pull requests e comentários: não verificado: falta a lista de palavras privadas/)
  result.sections.history.findings.push({ commit: 'abc', file: 'dados/Segredo.csv', kind: 'private word', index: 0 })
  hidePrivatePaths(result, { values: [], words: ['segredo'] })
  assert.doesNotMatch(summary(result), /segredo/i)
})

test('a secret at the level of the workflow is a risk', () => {
  const text = 'on: pull_request\nenv:\n  A: ${{ secrets.A }}\njobs:\n  a:\n    runs-on: x\n'
  assert.deepEqual(workflowRisks([{ path: 'x.yml', text }]), [{ path: 'x.yml', kind: 'secrets' }])
})

// A small real repository in the place of GitHub, and a false `gh`, `docker` and `tar`.
function publicCheck(t, { runs, args = [], lists = true, morePushes = false }) {
  const folder = mkdtempSync(join(tmpdir(), 'cronos-public-check-'))
  t.after(() => rmSync(folder, { recursive: true, force: true }))
  t.mock.method(console, 'log', () => {})
  const origin = join(folder, 'origin')
  mkdirSync(origin)
  const git = (...rest) => spawnSync('git', ['-c', 'user.name=a', '-c', 'user.email=a@b.c', '-c', 'core.autocrlf=false', ...rest], { cwd: origin, encoding: 'utf8' }).stdout.trim()
  const commit = (message, files) => {
    for (const [name, text] of Object.entries(files)) writeFileSync(join(origin, name), text)
    git('add', '-A')
    git('commit', '-q', '--allow-empty', '-m', message)
    return git('rev-parse', '--short=40', 'HEAD')
  }
  git('init', '-q', '-b', 'main')
  git('config', 'uploadpack.allowAnySHA1InWant', 'true')
  const names = {}
  const note = (label, id) => { names[id] = label }
  commit('start', { a: 'one\n', b: 'x\n' })
  note('message', commit('fix: segredo', {}))
  note('line', commit('text', { c: 'nothing\ncut\rsegredo\n' }))
  git('mv', 'b', 'segredo rename.txt')
  note('rename', commit('move', {}))
  note('picture', commit('picture', { 'segredo-logo.png': Buffer.from([0, 1]) }))
  note('binary', commit('sheet', { 'd.xlsx': Buffer.from([0, 1]), 'ok.png': Buffer.from([0, 1]) }))
  git('checkout', '-q', '-b', 'side')
  commit('side', { a: 'side\n' })
  git('checkout', '-q', 'main')
  commit('main', { a: 'main\n' })
  git('merge', '-q', 'side')
  note('merge', commit('merge', { a: 'segredo\n' }))
  // A commit of a pull request without a branch, and one that a forced push replaced.
  git('checkout', '-q', '--detach')
  const pull = commit('pull', { e: 'segredo\n' })
  note('pull request', pull)
  git('update-ref', 'refs/pull/1/head', pull)
  git('checkout', '-q', 'main')
  git('checkout', '-q', '--detach')
  const old = commit('old', { f: 'segredo\n' })
  note('forced push', old)
  git('checkout', '-q', 'main')

  const pulls = (fields) => [{ data: { repository: { pullRequests: { nodes: [{ number: 1, ...fields }] } } } }]
  const gh = (rest) => {
    const call = rest.join(' ')
    if (call.includes('HEAD_REF_FORCE_PUSHED_EVENT')) return pulls({ timelineItems: { totalCount: 250, pageInfo: { hasNextPage: morePushes }, nodes: [{ beforeCommit: { oid: old } }] } })
    if (call.includes('reviews(')) return pulls({ reviews: { pageInfo: { hasNextPage: false }, nodes: [{ body: 'Segredo' }] } })
    if (call.includes('actions/runs')) return [{ workflow_runs: runs }]
    return []
  }
  const run = (command, rest, options) => {
    const ok = (stdout = '') => ({ status: 0, stdout })
    if (command === 'git' && rest[0] === 'remote') return ok(origin)
    if (command === 'git') return spawnSync(command, rest, { encoding: 'utf8', ...options })
    if (command === 'gh') return ok(JSON.stringify(gh(rest)))
    if (command === 'docker') {
      if (rest[0] === 'run') writeFileSync(join(out, rest[rest.indexOf('--report-path') + 1].replace('/out/', '')), '[]')
      return ok()
    }
    // tar or unzip: every log has one text file and one binary file.
    const target = rest.find((part) => part.includes('extracted'))
    writeFileSync(join(target, 'job.txt'), 'segredo')
    writeFileSync(join(target, 'data.db'), Buffer.from([0, 1]))
    return ok()
  }
  const asked = []
  const download = async ({ path }) => {
    asked.push(path.replace(/^.*actions\/runs\//, ''))
    return path.includes('/9/') ? { ok: false, expired: true } : { ok: true }
  }
  const out = join(folder, 'out')
  writeFileSync(join(folder, 'words'), 'Segredo')
  writeFileSync(join(folder, 'env'), 'A_KEY=abcdefghijklmnop')
  const given = lists ? ['--private-words', join(folder, 'words'), '--env-file', join(folder, 'env')] : []
  return main(['--out', out, ...given, ...args], { run, download }).then((code) => {
    const text = readFileSync(join(out, 'resultado.txt'), 'utf8')
    return { code, text, asked, seen: Object.entries(names).filter(([id]) => text.includes(id)).map(([, label]) => label).sort() }
  })
}

test('the check reads everything that GitHub keeps, and never shows the private word', async (t) => {
  const done = { status: 'completed' }
  const { code, text, asked, seen } = await publicCheck(t, { runs: [{ id: 7, run_attempt: 2, ...done }, { id: 9, ...done }] })
  assert.deepEqual(seen, ['binary', 'forced push', 'line', 'merge', 'message', 'picture', 'pull request', 'rename'])
  assert.deepEqual(asked, ['7/attempts/1/logs', '7/attempts/2/logs', '9/attempts/1/logs'])
  assert.match(text, /run 7-2, job\.txt private word/)
  assert.match(text, /run 7-1, data\.db ficheiro binário por ver à mão/)
  assert.match(text, /PR #1 revisão private word/)
  assert.match(text, /^Registos que o GitHub já apagou: 1$/m)
  assert.match(text, /\[nome escondido\]/)
  assert.doesNotMatch(text, /segredo|ok\.png/i)
  assert.equal(code, 1)
})

test('a run in progress, a cut list of runs or a missing list is not verified', async (t) => {
  const running = await publicCheck(t, { runs: [{ id: 7, status: 'in_progress' }] })
  assert.match(running.text, /^Registos do CI: não verificado: há execuções por acabar$/m)
  const cut = await publicCheck(t, { runs: [{ id: 7, status: 'completed' }], args: ['--max-runs', '0'] })
  assert.match(cut.text, /^Registos do CI: não verificado: só 0 de 1 execuções$/m)
  const long = await publicCheck(t, { runs: [], morePushes: true })
  assert.match(long.text, /^Ficheiros e histórico: não verificado: um pull request tem mais de 100 entradas$/m)
  const without = await publicCheck(t, { runs: [], lists: false })
  assert.match(without.text, /^Ficheiros e histórico: não verificado: falta a lista de palavras privadas/m)
  assert.deepEqual([running.code, cut.code, long.code, without.code], [2, 2, 2, 2])
})
