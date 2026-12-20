import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import test from 'node:test'

import {
  buildOpencodeArgs,
  countNewCommits,
  extractSessionAndReply,
  formatReport,
  parseArgs,
  quoteForShell,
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
