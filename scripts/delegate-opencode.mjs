import { execFileSync, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const DEFAULT_TIMEOUT_MS = 20 * 60 * 1000
const DEFAULT_MODEL = 'opencode-go/deepseek-v4.1-flash'
const DEFAULT_RUNS_DIR = join(ROOT, '.agents', 'ai-orchestration', 'runs')

const GIT_EXECUTABLE = process.platform === 'win32'
  ? String.raw`C:\Program Files\Git\cmd\git.exe`
  : 'git'

function requireValue(argv, index, flag) {
  const value = argv[index + 1]
  if (!value || value.startsWith('--')) {
    throw new Error(`Missing value for ${flag}`)
  }
  return value
}

export function parseArgs(argv) {
  const parsed = {
    worktree: null,
    brief: null,
    out: null,
    session: null,
    model: DEFAULT_MODEL,
    timeoutMs: DEFAULT_TIMEOUT_MS,
    opencodeBin: process.env.OPENCODE_BIN || 'opencode',
    dryRun: false,
  }

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]
    if (arg === '--worktree') {
      parsed.worktree = requireValue(argv, i, arg)
      i += 1
    } else if (arg === '--brief') {
      parsed.brief = requireValue(argv, i, arg)
      i += 1
    } else if (arg === '--out') {
      parsed.out = requireValue(argv, i, arg)
      i += 1
    } else if (arg === '--session') {
      parsed.session = requireValue(argv, i, arg)
      i += 1
    } else if (arg === '--model') {
      parsed.model = requireValue(argv, i, arg)
      i += 1
    } else if (arg === '--timeout-ms') {
      const value = Number(requireValue(argv, i, arg))
      if (!Number.isFinite(value) || value <= 0) {
        throw new Error(`Invalid --timeout-ms value: ${argv[i + 1]}`)
      }
      parsed.timeoutMs = value
      i += 1
    } else if (arg === '--opencode-bin') {
      parsed.opencodeBin = requireValue(argv, i, arg)
      i += 1
    } else if (arg === '--dry-run') {
      parsed.dryRun = true
    } else {
      throw new Error(`Unknown argument: ${arg}`)
    }
  }

  if (!parsed.worktree) throw new Error('Required flag missing: --worktree <path>')
  if (!parsed.brief) throw new Error('Required flag missing: --brief <path>')
  return parsed
}

export function buildOpencodeArgs({ worktree, session = null, model = DEFAULT_MODEL } = {}) {
  const args = ['run', '--format', 'json', '--auto', '--dir', worktree]
  if (session) args.push('--session', session)
  if (model) args.push('--model', model)
  return args
}

const SHELL_SPECIAL = /[\s&^|<>"]/

export function quoteForShell(args, shell = process.platform === 'win32') {
  if (!shell) return [...args]
  return args.map((arg) => (SHELL_SPECIAL.test(arg) ? `"${arg}"` : arg))
}

export function extractSessionAndReply(rawOutput) {
  let sessionId = null
  let lastText = ''
  let lastError = ''
  let sawJsonEvent = false

  for (const line of rawOutput.split(/\r?\n/)) {
    const trimmed = line.trim()
    if (!trimmed.startsWith('{')) continue
    try {
      const event = JSON.parse(trimmed)
      sawJsonEvent = true
      if (!sessionId && typeof event.sessionID === 'string') {
        sessionId = event.sessionID
      } else if (!sessionId && typeof event.session_id === 'string') {
        sessionId = event.session_id
      }
      if (event.type === 'text' && typeof event.part?.text === 'string' && event.part.text.trim()) {
        lastText = event.part.text.trim()
      } else if (typeof event.text === 'string' && event.text.trim()) {
        lastText = event.text.trim()
      } else if (event.type === 'error' && event.error) {
        const name = typeof event.error.name === 'string' ? event.error.name : 'Error'
        const message = event.error.data?.message || event.error.message || JSON.stringify(event.error)
        lastError = `${name}: ${message}`
      }
    } catch {
      // Ignore non-JSON log lines.
    }
  }

  if (lastText) return { sessionId, reply: lastText }
  if (lastError) return { sessionId, reply: lastError }
  if (sawJsonEvent) return { sessionId, reply: '(no text reply emitted — inspect log)' }
  return { sessionId, reply: rawOutput.trim() }
}

function runGit(worktree, args) {
  try {
    return execFileSync(GIT_EXECUTABLE, args, {
      cwd: worktree,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
    }).trim()
  } catch {
    return '(unavailable)'
  }
}

function isUnavailableHead(head) {
  return !head || head === '(unavailable)'
}

function shortHead(head) {
  return isUnavailableHead(head) ? 'unknown' : head.slice(0, 7)
}

export function countNewCommits(worktree, beforeHead, afterHead) {
  if (isUnavailableHead(beforeHead) || isUnavailableHead(afterHead)) return 'unknown'
  if (beforeHead === afterHead) return 0
  const raw = runGit(worktree, ['rev-list', '--count', `${beforeHead}..${afterHead}`])
  const count = Number.parseInt(raw, 10)
  return Number.isFinite(count) ? count : 'unknown'
}

function defaultRunDir() {
  const stamp = new Date().toISOString().replaceAll(':', '-').replace(/\..+$/, '')
  return join(DEFAULT_RUNS_DIR, stamp)
}

function normalizePathForReport(filePath) {
  return filePath.replaceAll('\\', '/')
}

export function formatReport({
  status,
  exitCode,
  durationMs,
  sessionId,
  worktree,
  briefPath,
  logPath,
  gitStatus,
  gitLog,
  gitDiffStat,
  newCommits = 0,
  beforeHead = '',
  afterHead = '',
  reply,
}) {
  const durationSec = (durationMs / 1000).toFixed(1)
  return [
    `# OpenCode Executor Report`,
    ``,
    `- Status: ${status} (exit ${exitCode})`,
    `- Session ID: \`${sessionId || 'none'}\``,
    `- Duration: ${durationSec}s`,
    `- Worktree: \`${normalizePathForReport(worktree)}\``,
    `- Brief: \`${normalizePathForReport(briefPath)}\``,
    `- Log bruto: \`${normalizePathForReport(logPath)}\``,
    `- New commits in worktree: ${newCommits} (${shortHead(beforeHead)}..${shortHead(afterHead)})`,
    ``,
    `## Git status`,
    `\`\`\`text`,
    gitStatus || '(clean)',
    `\`\`\``,
    ``,
    `## Recent commits`,
    `\`\`\`text`,
    gitLog || '(none)',
    `\`\`\``,
    ``,
    `## Diff stat`,
    `\`\`\`text`,
    gitDiffStat || '(no uncommitted changes)',
    `\`\`\``,
    ``,
    `## Executor reply`,
    reply || '(empty)',
    ``,
  ].join('\n')
}

function main() {
  const args = parseArgs(process.argv.slice(2))
  const worktree = resolve(args.worktree)
  const briefPath = resolve(args.brief)
  const outDir = resolve(args.out || defaultRunDir())
  const logPath = join(outDir, 'log.txt')
  const reportPath = join(outDir, 'report.md')

  if (!existsSync(worktree)) throw new Error(`Worktree not found: ${worktree}`)
  if (!existsSync(briefPath)) throw new Error(`Brief file not found: ${briefPath}`)

  const prompt = readFileSync(briefPath, 'utf8').trim()
  if (!prompt) throw new Error(`Brief file is empty: ${briefPath}`)

  mkdirSync(outDir, { recursive: true })
  const opencodeArgs = buildOpencodeArgs({
    worktree,
    session: args.session,
    model: args.model,
  })
  const headBefore = runGit(worktree, ['rev-parse', 'HEAD'])

  if (args.dryRun) {
    const commandPreview = [args.opencodeBin, ...opencodeArgs].join(' ')
    writeFileSync(logPath, `DRY_RUN command: ${commandPreview} < <brief>\n`, 'utf8')
    const report = formatReport({
      status: 'DRY_RUN',
      exitCode: 0,
      durationMs: 0,
      sessionId: args.session,
      worktree,
      briefPath,
      logPath,
      gitStatus: runGit(worktree, ['status', '--short']),
      gitLog: runGit(worktree, ['log', '--oneline', '-n', '5']),
      gitDiffStat: runGit(worktree, ['diff', '--stat']),
      newCommits: 0,
      beforeHead: headBefore,
      afterHead: headBefore,
      reply: `Command preview: \`${commandPreview} < <brief>\``,
    })
    writeFileSync(reportPath, report, 'utf8')
    console.log(`DRY_RUN | session=${args.session || 'none'} | report=${normalizePathForReport(reportPath)}`)
    return
  }

  const startedAt = Date.now()
  const useShell = process.platform === 'win32'
  const result = spawnSync(args.opencodeBin, quoteForShell(opencodeArgs, useShell), {
    cwd: worktree,
    input: prompt,
    encoding: 'utf8',
    shell: useShell,
    timeout: args.timeoutMs,
    maxBuffer: 50 * 1024 * 1024,
  })
  const durationMs = Date.now() - startedAt
  const headAfter = runGit(worktree, ['rev-parse', 'HEAD'])
  const newCommits = countNewCommits(worktree, headBefore, headAfter)

  if (result.error) {
    const message = result.error.code === 'ENOENT'
      ? `OpenCode CLI not found (${args.opencodeBin}). Install it or set OPENCODE_BIN.`
      : result.error.message
    writeFileSync(logPath, `${message}\n`, 'utf8')
    const report = formatReport({
      status: 'ERROR',
      exitCode: 127,
      durationMs,
      sessionId: args.session,
      worktree,
      briefPath,
      logPath,
      gitStatus: runGit(worktree, ['status', '--short']),
      gitLog: runGit(worktree, ['log', '--oneline', '-n', '5']),
      gitDiffStat: runGit(worktree, ['diff', '--stat']),
      newCommits,
      beforeHead: headBefore,
      afterHead: headAfter,
      reply: message,
    })
    writeFileSync(reportPath, report, 'utf8')
    console.log(`ERROR | exit=127 | session=${args.session || 'none'} | report=${normalizePathForReport(reportPath)}`)
    process.exitCode = 1
    return
  }

  const stdout = result.stdout || ''
  const stderr = result.stderr || ''
  writeFileSync(logPath, `${stdout}${stderr ? `\n--- STDERR ---\n${stderr}` : ''}`, 'utf8')

  const { sessionId, reply } = extractSessionAndReply(stdout)
  const exitCode = result.status ?? (result.signal ? 124 : 1)
  const status = result.signal === 'SIGTERM'
    ? 'TIMEOUT'
    : exitCode === 0
      ? 'OK'
      : 'FAILED'

  const report = formatReport({
    status,
    exitCode,
    durationMs,
    sessionId: sessionId || args.session,
    worktree,
    briefPath,
    logPath,
    gitStatus: runGit(worktree, ['status', '--short']),
    gitLog: runGit(worktree, ['log', '--oneline', '-n', '5']),
    gitDiffStat: runGit(worktree, ['diff', '--stat']),
    newCommits,
    beforeHead: headBefore,
    afterHead: headAfter,
    reply,
  })
  writeFileSync(reportPath, report, 'utf8')

  console.log(
    `${status} | exit=${exitCode} | session=${sessionId || args.session || 'none'} | report=${normalizePathForReport(reportPath)} | log=${normalizePathForReport(logPath)}`,
  )
  if (status !== 'OK') process.exitCode = exitCode || 1
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    main()
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error))
    process.exitCode = 1
  }
}
