import { execFileSync, spawn, spawnSync } from 'node:child_process'
import { createWriteStream, existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const DEFAULT_TIMEOUT_MS = 20 * 60 * 1000
const MAX_STDOUT_CHARS = 50 * 1024 * 1024
const KILL_GRACE_MS = 2500
const DEFAULT_MODEL = 'opencode-go/deepseek-v4.1-flash'
const DEFAULT_RUNS_DIR = join(ROOT, '.agents', 'ai-orchestration', 'runs')

export const LEAF_EXECUTOR_DIRECTIVE = [
  'You are a leaf executor running in an isolated worktree.',
  'Do NOT call Task or nested subagent delegation tools (they are unavailable here); edit files, run targeted checks, and commit directly.',
  'Read, list and search files with the read, glob and grep tools: Get-Content, Get-ChildItem, Select-String and Set-Content are denied.',
  'Never run npm install or npm ci; report a missing node_modules instead.',
  'Give each test command a 180-second limit. When a test hangs, do not run it again with a longer limit: look for an open transaction, lock, or child process in the test.',
  'Pass --compact to every node scripts/test.mjs test command.',
].join(' ')

const WORKER_PROFILE = join(ROOT, '.claude', 'agents', 'cronos-worker.md')

// The light agent has one profile, whichever program runs it: the text after the frontmatter.
export function workerRules(profile = readFileSync(WORKER_PROFILE, 'utf8')) {
  return profile.replace(/^---[\s\S]*?\n---\r?\n/, '').trim()
}

export function buildExecutorPrompt(briefText) {
  return `${LEAF_EXECUTOR_DIRECTIVE}\n\n${workerRules()}\n\n# Brief\n\n${briefText.trim()}`
}

// DeepSeek is unavailable when the run ends before the model answers anything:
// the program does not start, or the service refuses. A poor or late result is not that.
export function isUnavailable({ code, error, stdout }) {
  return (Boolean(error) || code !== 0) && !/"type"\s*:\s*"(step_finish|text|tool_use)"/.test(stdout)
}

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

export function committedDiffStat(worktree, beforeHead, afterHead) {
  if (isUnavailableHead(beforeHead) || isUnavailableHead(afterHead) || beforeHead === afterHead) return ''
  return runGit(worktree, ['diff', '--stat=120', beforeHead, afterHead])
}

// One line that shows where the time of a run went, without opening the log.
export function summarizeEvents(rawOutput) {
  const events = []
  for (const line of rawOutput.split(/\r?\n/)) {
    if (!line.trim().startsWith('{')) continue
    try {
      events.push(JSON.parse(line))
    } catch {
      // Ignore a malformed or truncated log line.
    }
  }
  const steps = events.filter((event) => event.type === 'step_finish')
  const times = events.map((event) => event.timestamp).filter(Number.isFinite)
  if (!steps.length || !times.length) return 'unavailable'
  const peak = Math.max(...steps.map((event) => event.part?.tokens?.total ?? 0))
  const calls = events.filter((event) => event.type === 'tool_use')
    .map((event) => event.part?.state?.time)
    .filter((time) => Number.isFinite(time?.start) && Number.isFinite(time?.end))
    .sort((a, b) => a.start - b.start)
  // Tools run in parallel: count each moment once.
  let toolMs = 0
  let coveredUntil = 0
  for (const { start, end } of calls) {
    toolMs += Math.max(0, end - Math.max(start, coveredUntil))
    coveredUntil = Math.max(coveredUntil, end)
  }
  const totalMs = times.reduce((a, b) => Math.max(a, b)) - times.reduce((a, b) => Math.min(a, b))
  const inMinutes = (ms) => (ms / 60_000).toFixed(1)
  return `${steps.length} steps, peak context ${Math.round(peak / 1000)}k, `
    + `model ${inMinutes(totalMs - toolMs)} min, tools ${inMinutes(toolMs)} min`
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
  committedStat = '',
  usage = 'unavailable',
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
    `- Usage: ${usage}`,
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
    `## Committed in this run`,
    `\`\`\`text`,
    committedStat || '(nothing committed)',
    `\`\`\``,
    ``,
    `## Uncommitted changes`,
    `\`\`\`text`,
    gitDiffStat || '(no uncommitted changes)',
    `\`\`\``,
    ``,
    `## Executor reply`,
    reply || '(empty)',
    ``,
  ].join('\n')
}

function killProcessTree(child) {
  if (!child.pid) return
  if (process.platform === 'win32') {
    spawnSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], {
      stdio: 'ignore',
      windowsHide: true,
    })
    return
  }
  try {
    child.kill('SIGTERM')
  } catch {
    // Process may have already exited.
  }
}

function runOpencodeProcess({ opencodeBin, opencodeArgs, worktree, prompt, timeoutMs, logPath }) {
  return new Promise((resolveRun) => {
    const useShell = process.platform === 'win32'
    // ponytail: quoteForShell handles paths/IDs/model names; escape % or embedded quotes if arbitrary text is ever passed.
    const child = useShell
      ? spawn(quoteForShell([opencodeBin, ...opencodeArgs], true).join(' '), {
        cwd: worktree,
        shell: true,
        stdio: ['pipe', 'pipe', 'pipe'],
        windowsHide: true,
      })
      : spawn(opencodeBin, opencodeArgs, {
        cwd: worktree,
        shell: false,
        stdio: ['pipe', 'pipe', 'pipe'],
      })

    const logStream = createWriteStream(logPath, { encoding: 'utf8' })
    let stdout = ''
    let timedOut = false
    let settled = false
    let graceTimer = null

    const finish = (outcome) => {
      if (settled) return
      settled = true
      clearTimeout(timeoutTimer)
      if (graceTimer) clearTimeout(graceTimer)
      logStream.end(() => resolveRun({ ...outcome, stdout, timedOut }))
    }

    const timeoutTimer = setTimeout(() => {
      timedOut = true
      killProcessTree(child)
      graceTimer = setTimeout(() => {
        if (process.platform !== 'win32') {
          try {
            child.kill('SIGKILL')
          } catch {
            // Ignore if already dead.
          }
        }
        finish({ code: 124, error: null })
      }, KILL_GRACE_MS)
      graceTimer.unref()
    }, timeoutMs)

    child.stdout.setEncoding('utf8')
    child.stderr.setEncoding('utf8')

    child.stdout.on('data', (chunk) => {
      logStream.write(chunk)
      if (stdout.length < MAX_STDOUT_CHARS) {
        stdout += chunk.slice(0, MAX_STDOUT_CHARS - stdout.length)
      }
    })
    child.stderr.on('data', (chunk) => {
      logStream.write(chunk)
    })

    child.on('error', (error) => {
      finish({ code: 127, error })
    })
    child.on('close', (code) => {
      finish({ code: timedOut ? 124 : (code ?? 1), error: null })
    })

    child.stdin.on('error', () => {})
    child.stdin.end(prompt, 'utf8')
  })
}

async function main() {
  const args = parseArgs(process.argv.slice(2))
  const worktree = resolve(args.worktree)
  const briefPath = resolve(args.brief)
  const outDir = resolve(args.out || defaultRunDir())
  const logPath = join(outDir, 'log.txt')
  const reportPath = join(outDir, 'report.md')

  if (!existsSync(worktree)) throw new Error(`Worktree not found: ${worktree}`)
  if (!existsSync(briefPath)) throw new Error(`Brief file not found: ${briefPath}`)

  const rawBrief = readFileSync(briefPath, 'utf8').trim()
  if (!rawBrief) throw new Error(`Brief file is empty: ${briefPath}`)
  const prompt = buildExecutorPrompt(rawBrief)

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
  const attempt = () => runOpencodeProcess({
    opencodeBin: args.opencodeBin,
    opencodeArgs,
    worktree,
    prompt,
    timeoutMs: args.timeoutMs,
    logPath,
  })
  let result = await attempt()
  // OpenCode already retries inside an attempt, so one that ended by time is not repeated.
  if (isUnavailable(result) && !result.timedOut) result = await attempt()
  const durationMs = Date.now() - startedAt
  const headAfter = runGit(worktree, ['rev-parse', 'HEAD'])
  const newCommits = countNewCommits(worktree, headBefore, headAfter)

  if (result.error) {
    const message = result.error.code === 'ENOENT'
      ? `OpenCode CLI not found (${args.opencodeBin}). Install it or set OPENCODE_BIN.`
      : result.error.message
    writeFileSync(logPath, `${message}\n`, 'utf8')
    const report = formatReport({
      status: 'UNAVAILABLE',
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
    console.log(`UNAVAILABLE | exit=127 | session=${args.session || 'none'} | report=${normalizePathForReport(reportPath)}`)
    process.exitCode = 1
    return
  }

  const { sessionId, reply } = extractSessionAndReply(result.stdout)
  const exitCode = result.timedOut ? 124 : result.code
  let status = exitCode === 0 ? 'OK' : 'FAILED'
  if (result.timedOut) status = 'TIMEOUT'
  if (isUnavailable(result)) status = 'UNAVAILABLE'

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
    committedStat: committedDiffStat(worktree, headBefore, headAfter),
    usage: summarizeEvents(result.stdout),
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
  main().catch((error) => {
    console.error(error instanceof Error ? error.message : String(error))
    process.exitCode = 1
  })
}
