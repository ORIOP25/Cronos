import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import test from 'node:test'

import {
  buildExecutorPrompt,
  buildOpencodeArgs,
  committedDiffStat,
  countNewCommits,
  extractSessionAndReply,
  formatReport,
  LEAF_EXECUTOR_DIRECTIVE,
  parseArgs,
  quoteForShell,
  summarizeEvents,
} from './delegate-opencode.mjs'

const SCRIPT_PATH = new URL('./delegate-opencode.mjs', import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1')

test('parseArgs parses required and optional flags', () => {
  const args = parseArgs([
    '--worktree', 'C:/repo/wt',
    '--brief', 'C:/repo/brief.md',
    '--out', 'C:/repo/out',
    '--session', 'sess_123',
    '--model', 'opencode-go/deepseek-v4.1-flash',
    '--timeout-ms', '60000',
    '--dry-run',
  ])
  assert.equal(args.worktree, 'C:/repo/wt')
  assert.equal(args.brief, 'C:/repo/brief.md')
  assert.equal(args.out, 'C:/repo/out')
  assert.equal(args.session, 'sess_123')
  assert.equal(args.model, 'opencode-go/deepseek-v4.1-flash')
  assert.equal(args.timeoutMs, 60000)
  assert.equal(args.dryRun, true)
})

test('parseArgs throws on missing required flags', () => {
  assert.throws(() => parseArgs(['--worktree', 'C:/repo/wt']), /--brief/)
  assert.throws(() => parseArgs(['--brief', 'C:/repo/brief.md']), /--worktree/)
})

test('buildOpencodeArgs builds headless run args with worktree dir, default model, and optional session', () => {
  assert.deepEqual(buildOpencodeArgs({ worktree: 'C:/repo/wt' }), [
    'run',
    '--format', 'json',
    '--auto',
    '--dir', 'C:/repo/wt',
    '--model', 'opencode-go/deepseek-v4.1-flash',
  ])
  assert.deepEqual(buildOpencodeArgs({
    worktree: 'C:/repo/wt',
    session: 'sess_abc',
    model: 'opencode-go/deepseek-v4.1-flash',
  }), [
    'run',
    '--format', 'json',
    '--auto',
    '--dir', 'C:/repo/wt',
    '--session', 'sess_abc',
    '--model', 'opencode-go/deepseek-v4.1-flash',
  ])
})

test('quoteForShell quotes args with spaces or shell metacharacters when shell is true', () => {
  assert.deepEqual(
    quoteForShell(['run', '--dir', 'C:/repo/my worktree'], true),
    ['run', '--dir', '"C:/repo/my worktree"'],
  )
  assert.deepEqual(
    quoteForShell(['run', '--dir', 'C:/repo/a&b'], true),
    ['run', '--dir', '"C:/repo/a&b"'],
  )
  assert.deepEqual(
    quoteForShell(['run', '--dir', 'C:/repo/wt'], true),
    ['run', '--dir', 'C:/repo/wt'],
  )
  assert.deepEqual(
    quoteForShell(['run', '--dir', 'C:/repo/my worktree'], false),
    ['run', '--dir', 'C:/repo/my worktree'],
  )
})

test('countNewCommits reports unknown when HEAD is unavailable before or after', () => {
  const head = '1234567890abcdef1234567890abcdef12345678'
  assert.equal(countNewCommits('C:/repo/wt', '(unavailable)', head), 'unknown')
  assert.equal(countNewCommits('C:/repo/wt', head, '(unavailable)'), 'unknown')
  assert.equal(countNewCommits('C:/repo/wt', head, head), 0)
})

test('committedDiffStat shows what the executor committed, with a clean working tree', () => {
  const repo = mkdtempSync(join(tmpdir(), 'delegate-stat-'))
  const git = (...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@example.com', ...args], { cwd: repo, encoding: 'utf8' }).trim()
  try {
    git('init', '-q')
    git('commit', '-q', '--allow-empty', '-m', 'base')
    const before = git('rev-parse', 'HEAD')
    writeFileSync(join(repo, 'new-file.txt'), 'one\n')
    git('add', '.')
    git('commit', '-q', '-m', 'change')
    const after = git('rev-parse', 'HEAD')
    assert.match(committedDiffStat(repo, before, after), /new-file\.txt\s+\|\s+1 \+/)
    assert.equal(committedDiffStat(repo, after, after), '')
    assert.equal(committedDiffStat(repo, '(unavailable)', after), '')
  } finally {
    rmSync(repo, { recursive: true, force: true })
  }
})

test('summarizeEvents counts steps and peak context, and splits tool time from model time', () => {
  const events = [
    { type: 'step_start', timestamp: 0 },
    // Two parallel tools count once: 10 s to 40 s.
    { type: 'tool_use', timestamp: 40_000, part: { state: { time: { start: 10_000, end: 30_000 } } } },
    { type: 'tool_use', timestamp: 40_000, part: { state: { time: { start: 20_000, end: 40_000 } } } },
    { type: 'step_finish', timestamp: 60_000, part: { tokens: { total: 90_000 } } },
    { type: 'step_finish', timestamp: 90_000, part: { tokens: { total: 70_000 } } },
  ]
  const raw = ['not json', '{broken', ...events.map((event) => JSON.stringify(event))].join('\n')
  assert.equal(summarizeEvents(raw), '2 steps, peak context 90k, model 1.0 min, tools 0.5 min')
  assert.equal(summarizeEvents('plain text'), 'unavailable')
})

test('extractSessionAndReply parses JSONL events and preserves last text reply', () => {
  const raw = [
    JSON.stringify({ type: 'step_start', sessionID: 'ses_42' }),
    JSON.stringify({ type: 'text', sessionID: 'ses_42', part: { text: 'Working...' } }),
    JSON.stringify({ type: 'text', sessionID: 'ses_42', part: { text: 'DONE: slice S1 committed.' } }),
    'not-json-line',
  ].join('\n')

  const parsed = extractSessionAndReply(raw)
  assert.equal(parsed.sessionId, 'ses_42')
  assert.equal(parsed.reply, 'DONE: slice S1 committed.')
})

test('extractSessionAndReply surfaces JSON error events clearly', () => {
  const raw = JSON.stringify({
    type: 'error',
    sessionID: 'ses_err',
    error: { name: 'APIError', data: { message: 'This API key has expired.' } },
  })
  const parsed = extractSessionAndReply(raw)
  assert.equal(parsed.sessionId, 'ses_err')
  assert.match(parsed.reply, /APIError: This API key has expired\./)
})

test('extractSessionAndReply falls back to trimmed plain text when no JSON events exist', () => {
  const parsed = extractSessionAndReply('  plain executor output  \n')
  assert.equal(parsed.sessionId, null)
  assert.equal(parsed.reply, 'plain executor output')
})

test('formatReport writes compact markdown with session and log pointer', () => {
  const md = formatReport({
    status: 'OK',
    exitCode: 0,
    durationMs: 12300,
    sessionId: 'ses_99',
    worktree: 'C:/repo/wt',
    briefPath: 'C:/repo/brief.md',
    logPath: 'C:/repo/out/log.txt',
    gitStatus: 'M backend/app/foo.py',
    gitLog: 'abc1234 feat(foo): add bar (S1)',
    gitDiffStat: 'backend/app/foo.py | 12 ++++++++++++',
    reply: 'Status: DONE',
  })

  assert.match(md, /Status: OK \(exit 0\)/)
  assert.match(md, /Session ID: `ses_99`/)
  assert.match(md, /abc1234 feat\(foo\): add bar \(S1\)/)
  assert.match(md, /Log bruto: `C:\/repo\/out\/log\.txt`/)
  assert.match(md, /Status: DONE/)
})

test('formatReport reports new commits in worktree with short SHAs', () => {
  const md = formatReport({
    status: 'OK',
    exitCode: 0,
    durationMs: 1000,
    sessionId: 'ses_99',
    worktree: 'C:/repo/wt',
    briefPath: 'C:/repo/brief.md',
    logPath: 'C:/repo/out/log.txt',
    gitStatus: '',
    gitLog: '',
    gitDiffStat: '',
    newCommits: 2,
    beforeHead: '1234567890abcdef1234567890abcdef12345678',
    afterHead: 'abcdef1234567890abcdef1234567890abcdef12',
    reply: 'Status: DONE',
  })

  assert.match(md, /New commits in worktree: 2 \(1234567\.\.abcdef1\)/)
})

test('CLI --dry-run writes report.md without invoking opencode', () => {
  const temp = mkdtempSync(join(tmpdir(), 'cronos-delegate-'))
  try {
    const briefPath = join(temp, 'brief.md')
    const outDir = join(temp, 'out')
    writeFileSync(briefPath, '# Slice S1\nImplement test.\n', 'utf8')

    const stdout = execFileSync(process.execPath, [
      SCRIPT_PATH,
      '--worktree', temp,
      '--brief', briefPath,
      '--out', outDir,
      '--session', 'ses_dry',
      '--dry-run',
    ], { encoding: 'utf8' })

    const reportPath = join(outDir, 'report.md')
    assert.equal(existsSync(reportPath), true)
    assert.match(stdout, /DRY_RUN/)
    const preview = readFileSync(join(outDir, 'log.txt'), 'utf8')
    assert.ok(preview.includes(`--dir ${resolve(temp)}`))
    const report = readFileSync(reportPath, 'utf8')
    assert.ok(report.includes(`--dir ${resolve(temp)}`))
    assert.match(report, /Status: DRY_RUN/)
    assert.match(report, /ses_dry/)
    assert.match(report, /New commits in worktree:/)
  } finally {
    rmSync(temp, { recursive: true, force: true })
  }
})

function writeFakeOpencode(tempDir, jsBody) {
  const scriptFile = join(tempDir, 'fake-opencode.mjs')
  writeFileSync(scriptFile, jsBody, 'utf8')
  if (process.platform === 'win32') {
    const cmdFile = join(tempDir, 'fake-opencode.cmd')
    writeFileSync(cmdFile, `@echo off\r\n"${process.execPath}" "${scriptFile}" %*\r\n`, 'utf8')
    return cmdFile
  }
  const shFile = join(tempDir, 'fake-opencode.sh')
  writeFileSync(shFile, `#!/bin/sh\nexec "${process.execPath}" "${scriptFile}" "$@"\n`, 'utf8')
  chmodSync(shFile, 0o755)
  return shFile
}

test('the leaf directive names the denied cmdlets, forbids installs and stops hung reruns', () => {
  assert.match(LEAF_EXECUTOR_DIRECTIVE, /Get-Content/)
  assert.match(LEAF_EXECUTOR_DIRECTIVE, /npm install/)
  assert.match(LEAF_EXECUTOR_DIRECTIVE, /hangs/)
  assert.match(LEAF_EXECUTOR_DIRECTIVE, /Pass --compact to every node scripts\/test\.mjs/)
})

test('buildExecutorPrompt prepends leaf-executor directive without dropping brief content', () => {
  const prompt = buildExecutorPrompt('# Slice S5\nImplement W01.')
  assert.ok(prompt.startsWith(LEAF_EXECUTOR_DIRECTIVE))
  assert.match(LEAF_EXECUTOR_DIRECTIVE, /leaf executor/i)
  assert.match(LEAF_EXECUTOR_DIRECTIVE, /do not/i)
  assert.match(prompt, /You do one closed brief[\s\S]*BLOCKED:/)
  assert.doesNotMatch(prompt, /^tools:/m)
  assert.ok(prompt.endsWith('# Slice S5\nImplement W01.'))
})

test('CLI streams JSONL, prepends leaf directive on stdin, and emits no DEP0190 warning', () => {
  const temp = mkdtempSync(join(tmpdir(), 'cronos-delegate-ok-'))
  try {
    const briefPath = join(temp, 'brief.md')
    const outDir = join(temp, 'out')
    writeFileSync(briefPath, 'Implementar férias e almoço.\n', 'utf8')
    const fakeBin = writeFakeOpencode(temp, `
      import { readFileSync } from 'node:fs'
      const input = readFileSync(0, 'utf8')
      process.stdout.write(JSON.stringify({ type: 'step_start', sessionID: 'ses_live_1' }) + '\\n')
      process.stdout.write(JSON.stringify({ type: 'text', sessionID: 'ses_live_1', part: { text: input.includes('leaf executor') ? 'OK: férias e almoço' : 'MISSING_DIRECTIVE' } }) + '\\n')
    `)

    const res = spawnSync(process.execPath, [
      SCRIPT_PATH,
      '--worktree', temp,
      '--brief', briefPath,
      '--out', outDir,
      '--opencode-bin', fakeBin,
    ], { encoding: 'utf8' })

    assert.equal(res.status, 0, res.stderr)
    assert.doesNotMatch(res.stderr, /DEP0190/)
    assert.match(res.stdout, /^OK \| exit=0 \| session=ses_live_1/)
    const report = readFileSync(join(outDir, 'report.md'), 'utf8')
    assert.match(report, /Status: OK \(exit 0\)/)
    assert.match(report, /Session ID: `ses_live_1`/)
    assert.match(report, /OK: férias e almoço/)
    const log = readFileSync(join(outDir, 'log.txt'), 'utf8')
    assert.match(log, /ses_live_1/)
  } finally {
    rmSync(temp, { recursive: true, force: true })
  }
})

test('CLI timeout preserves streamed log, session ID, and partial reply in report.md', () => {
  const temp = mkdtempSync(join(tmpdir(), 'cronos-delegate-to-'))
  try {
    const briefPath = join(temp, 'brief.md')
    const outDir = join(temp, 'out')
    writeFileSync(briefPath, '# Slice S2\n', 'utf8')
    const fakeBin = writeFakeOpencode(temp, `
      process.stdout.write(JSON.stringify({ type: 'step_start', sessionID: 'ses_partial_9' }) + '\\n')
      process.stdout.write(JSON.stringify({ type: 'text', sessionID: 'ses_partial_9', part: { text: 'Edits done, running tests...' } }) + '\\n')
      setTimeout(() => {}, 30000)
    `)

    const res = spawnSync(process.execPath, [
      SCRIPT_PATH,
      '--worktree', temp,
      '--brief', briefPath,
      '--out', outDir,
      '--opencode-bin', fakeBin,
      '--timeout-ms', '400',
    ], { encoding: 'utf8', timeout: 15000 })

    assert.equal(res.status, 124)
    assert.match(res.stdout, /^TIMEOUT \| exit=124 \| session=ses_partial_9/)
    const report = readFileSync(join(outDir, 'report.md'), 'utf8')
    assert.match(report, /Status: TIMEOUT \(exit 124\)/)
    assert.match(report, /Session ID: `ses_partial_9`/)
    assert.match(report, /Edits done, running tests\.\.\./)
    const log = readFileSync(join(outDir, 'log.txt'), 'utf8')
    assert.match(log, /ses_partial_9/)
  } finally {
    rmSync(temp, { recursive: true, force: true })
  }
})

test('CLI reports UNAVAILABLE only after a second attempt without any answer of the model', () => {
  const temp = mkdtempSync(join(tmpdir(), 'cronos-delegate-off-'))
  try {
    const briefPath = join(temp, 'brief.md')
    const attempts = join(temp, 'attempts')
    writeFileSync(briefPath, '# Slice S2\n', 'utf8')
    const refusal = `process.stdout.write(JSON.stringify({ type: 'error', error: { name: 'APIError', data: { message: 'overloaded' } } }) + '\\n'); process.exit(1)`
    const count = `import { appendFileSync, readFileSync } from 'node:fs'\nappendFileSync(${JSON.stringify(attempts)}, 'x')\n`
    const run = (body, ...options) => {
      writeFileSync(attempts, '')
      const fakeBin = writeFakeOpencode(temp, count + body)
      return spawnSync(process.execPath, [SCRIPT_PATH, '--worktree', temp, '--brief', briefPath, '--out', join(temp, 'out'), '--opencode-bin', fakeBin, ...options], { encoding: 'utf8' })
    }
    const down = run(refusal)
    assert.match(down.stdout, /^UNAVAILABLE \| exit=1 /)
    assert.notEqual(down.status, 0)
    assert.equal(readFileSync(attempts, 'utf8'), 'xx')
    const back = run(`if (readFileSync(${JSON.stringify(attempts)}, 'utf8') === 'x') { ${refusal} }\nprocess.stdout.write(JSON.stringify({ type: 'text', part: { text: 'DONE' } }) + '\\n')`)
    assert.match(back.stdout, /^OK \|/)
    const poor = run(`process.stdout.write(JSON.stringify({ type: 'text', part: { text: 'I could not do it' } }) + '\\n'); process.exitCode = 1`)
    assert.match(poor.stdout, /^FAILED \|/)
    assert.equal(readFileSync(attempts, 'utf8'), 'x')
    // An attempt that ends by time is not repeated.
    run('setInterval(() => {}, 1000)', '--timeout-ms', '1500')
    assert.equal(readFileSync(attempts, 'utf8'), 'x')
  } finally {
    rmSync(temp, { recursive: true, force: true })
  }
})
