import { createHash, randomBytes } from 'node:crypto'
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { access, mkdir, readFile, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import net from 'node:net'
import { dirname, join, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawn } from 'node:child_process'
import { performance } from 'node:perf_hooks'
import { localChangedPaths, planFor } from './test-plan.mjs'

export const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
export const BACKEND = join(ROOT, 'backend')
export const FRONTEND = join(ROOT, 'frontend')
export const ARTIFACTS = join(ROOT, '.test-artifacts')

const COMPOSE_FILE = join(ROOT, 'docker-compose.test.yml')
const BACKEND_TEST_IMAGE = 'cronos-backend-test:local'
const DOCKER_BACKEND = process.platform === 'win32'
const SCOPES = new Set(['backend', 'frontend', 'all'])
const PROFILES = new Set(['fast', 'integration', 'e2e', 'all'])
const E2E_PROJECTS = new Set(['public', 'auth', 'app', 'isolated', 'readonly', 'provider', 'capacity'])
export const FAST_BACKEND_WORKERS = 4
export const INTEGRATION_WORKERS = 4
const WARM_PROJECT_PREFIX = 'cronos-test-warm-'
export const WARM_E2E_PROJECT_PREFIX = 'cronos-e2e-warm-'
const WARM_IDLE_MS = 3 * 60 * 60 * 1000
const WARM_E2E_SERVICES = ['db', 'redis', 'backend', 'worker', 'scheduler-supervisor', 'frontend']
const E2E_WARM_STATE_FILE = join(ARTIFACTS, 'e2e-warm-state.json')
// Total browser workers: one for the chain of the shared school and two for the
// journeys that own their school (`isolated`). A run with 4 failed on a 2-vCPU
// runner; 3 is proven on the 4-vCPU runners of a public repository.
export const E2E_WORKERS = 3
export const E2E_PORT = 5174

export function resolveE2eBaseUrl({ externalStack = false, baseUrl } = {}) {
  return baseUrl || (externalStack ? 'http://localhost:5173' : `http://127.0.0.1:${E2E_PORT}`)
}

export const HELP = `Usage: node scripts/test.mjs <command> [options]

Commands:
  setup --scope backend|frontend|all [--compact]
  doctor --profile fast|integration|e2e|all
  fast --scope backend|frontend|all [--compact] [-- runner arguments]
  critical --scope backend [--compact]
  integration [--compact] [-- runner arguments]
  e2e [--project public|auth|app|isolated|readonly|provider|capacity | --changed] [--warm | --reuse-stack] [--compact] [-- Playwright arguments]
  capacity
  capacity-smoke
  all --scope backend|frontend|all [--compact]
  benchmark --profile fast|integration|e2e|all [--scope backend|frontend|all]
  clean
`

const BOOLEAN_FLAGS = new Set(['--changed', '--compact', '--warm', '--reuse-stack'])

function parseOptions(options, parsed) {
  const provided = new Set()
  for (let index = 0; index < options.length; index += 2) {
    const option = options[index]
    if (BOOLEAN_FLAGS.has(option)) {
      if (option === '--changed') parsed.changed = true
      else if (option === '--compact') parsed.compact = true
      else parsed.warm = true
      index -= 1
      continue
    }
    if (!option.startsWith('--')) throw usageError(`Unexpected argument: ${option}`)
    const name = option.slice(2)
    const value = options[index + 1]
    if (!value || value.startsWith('--')) throw usageError(`Option --${name} requires a value.`)
    if (!['scope', 'profile', 'project'].includes(name)) throw usageError(`Unknown option: --${name}`)
    if (provided.has(name)) throw usageError(`Only one --${name} option is allowed.`)
    provided.add(name)
    parsed[name] = value
  }
  return provided
}

function validateParsedArgs(parsed, provided) {
  const { command, scope, profile, project, compact, warm } = parsed
  if (['setup', 'fast', 'critical', 'all'].includes(command) && !SCOPES.has(scope)) {
    throw usageError(`Invalid scope: ${scope}`)
  }
  if (command === 'critical' && scope !== 'backend') {
    throw usageError('The critical run only supports --scope backend.')
  }
  if (['doctor', 'benchmark'].includes(command) && !PROFILES.has(profile)) {
    throw usageError(`Invalid profile: ${profile}`)
  }
  if (command === 'e2e' && project !== undefined && !E2E_PROJECTS.has(project)) {
    throw usageError(`Invalid E2E project: ${project}`)
  }
  if (command !== 'e2e' && project !== undefined) throw usageError('--project is only valid for e2e.')
  if (command !== 'e2e' && warm) throw usageError('--warm / --reuse-stack is only valid for e2e.')
  if (compact && !['fast', 'integration', 'e2e', 'setup', 'all', 'critical'].includes(command)) {
    throw usageError(`--compact is not supported by ${command}.`)
  }
  if (command === 'benchmark' && profile !== 'fast' && provided.has('scope')) {
    throw usageError('--scope is only valid for benchmark --profile fast.')
  }
}

function validateChanged({ changed, command, project }) {
  if (changed && command !== 'e2e') throw usageError('--changed is only valid for e2e.')
  if (changed && project !== undefined) throw usageError('--changed replaces --project.')
}

export function parseArgs(argv) {
  const [command, ...rest] = argv
  if (!command) throw usageError('A command is required.')
  if (!['setup', 'doctor', 'fast', 'critical', 'integration', 'e2e', 'capacity', 'capacity-smoke', 'all', 'benchmark', 'clean'].includes(command)) {
    throw usageError(`Unknown command: ${command}`)
  }
  const separator = rest.indexOf('--')
  const options = separator === -1 ? rest : rest.slice(0, separator)
  const forwarded = separator === -1 ? [] : rest.slice(separator + 1)
  if (forwarded.length && !['fast', 'integration', 'e2e'].includes(command)) {
    throw usageError(`Arguments after -- are not supported by ${command}.`)
  }
  const parsed = {
    command,
    scope: 'all',
    profile: { integration: 'integration', e2e: 'e2e', all: 'all' }[command] ?? 'fast',
    project: undefined,
    changed: false,
    compact: false,
    warm: false,
    forwarded,
  }
  const provided = parseOptions(options, parsed)
  if (command === 'critical' && !provided.has('scope')) parsed.scope = 'backend'
  validateParsedArgs(parsed, provided)
  validateChanged(parsed)
  return parsed
}

// Usage messages echo command-line input: keep each one on a single line.
function usageError(message) {
  return Object.assign(new Error(`${message.replace(/[\r\n]+/g, ' ')}\n\n${HELP}`), { usage: true })
}

export function preservePrimaryFailure(primaryCode, cleanupCode) {
  return primaryCode !== 0 ? primaryCode : cleanupCode
}

export function isOwnedResource(resourceId, ownedResourceIds) {
  return Boolean(resourceId) && ownedResourceIds.has(resourceId)
}

/**
 * Non-secret Compose target identity that browser specs need to reach the
 * stack that owns the test data: the generated project for an owned stack, or
 * the project name an external (CI) run already exports. Nothing else is added.
 */
export function e2eStackTargetIdentity({ externalStack, composeProjectName, stackProject }) {
  const project = externalStack ? composeProjectName : stackProject
  return project ? { E2E_COMPOSE_PROJECT_NAME: project } : {}
}

export function childSpec(executable, args) {
  return { executable, args: [...args] }
}

function executable(name) {
  if (process.platform === 'win32' && (name === 'npm' || name === 'npx')) return process.execPath
  return process.platform === 'win32' ? `${name}.exe` : name
}

function nodePackageBin(name) {
  return join(dirname(process.execPath), 'node_modules', 'npm', 'bin', `${name}-cli.js`)
}

function npmSpec(args) {
  return process.platform === 'win32'
    ? childSpec(process.execPath, [nodePackageBin('npm'), ...args])
    : childSpec(executable('npm'), args)
}

function monotonicMs() {
  return performance.now()
}

export function displayArgs(args) {
  return args.map((arg, index) => {
    if (index > 0 && args[index - 1] === '-e' && /(?:PASSWORD|SECRET|TOKEN|COOKIE|STORAGE_STATE)/i.test(arg)) {
      return `${arg.split('=', 1)[0]}=[redacted]`
    }
    return arg
      .replace(/((?:PASSWORD|SECRET|TOKEN|COOKIE|STORAGE_STATE)=)[^\s]*/gi, '$1[redacted]')
      .replace(/(PASSWORD\s+['"])[^'"]+(['"])/gi, '$1[redacted]$2')
      .replace(/(postgres(?:ql)?(?:\+[^:]+)?:\/\/[^:]+:)[^@\s]+(@)/gi, '$1[redacted]$2')
  }).join(' ')
}

function npxSpec(args) {
  return process.platform === 'win32'
    ? childSpec(process.execPath, [nodePackageBin('npx'), ...args])
    : childSpec(executable('npx'), args)
}

function localPython() {
  const suffix = process.platform === 'win32' ? join('Scripts', 'python.exe') : join('bin', 'python')
  return join(BACKEND, '.venv', suffix)
}

function toContainerPath(value, context, stack) {
  const artifactMount = stack?.release ? context.artifactDir : '/artifacts'
  return value
    .replaceAll(context.artifactDir, artifactMount)
    .replaceAll(ROOT, '/workspace')
    .replaceAll('\\', '/')
}

export function containerEnvironment(env, context, stack) {
  const containerEnv = {
    ENVIRONMENT: env.ENVIRONMENT,
    DATABASE_URL: env.DATABASE_URL,
    MIGRATION_DATABASE_URL: env.MIGRATION_DATABASE_URL,
    TEST_DATABASE_URL: env.TEST_DATABASE_URL,
    REDIS_URL: env.REDIS_URL,
    CELERY_BROKER_URL: env.CELERY_BROKER_URL,
    DATABASE_POOLING_ENABLED: env.DATABASE_POOLING_ENABLED,
    RATELIMIT_ENABLED: env.RATELIMIT_ENABLED,
    PYTHONPATH: '/workspace/backend',
  }
  if (env.COVERAGE_FILE) containerEnv.COVERAGE_FILE = toContainerPath(env.COVERAGE_FILE, context, stack)
  if (stack) {
    for (const key of ['DATABASE_URL', 'MIGRATION_DATABASE_URL', 'TEST_DATABASE_URL']) {
      containerEnv[key] = containerEnv[key].replace(`127.0.0.1:${stack.dbPort}`, 'db:5432')
    }
    for (const key of ['REDIS_URL', 'CELERY_BROKER_URL']) {
      containerEnv[key] = containerEnv[key].replace(`127.0.0.1:${stack.redisPort}`, 'redis:6379')
    }
  }
  return containerEnv
}

function backendPythonSpec(args, env, context, stack = null) {
  if (!DOCKER_BACKEND) return childSpec(localPython(), args)
  const containerEnvArgs = Object.entries(containerEnvironment(env, context, stack))
    .flatMap(([key, value]) => ['-e', `${key}=${value}`])
  const pythonArgs = ['python', ...args.map((value) => toContainerPath(value, context, stack))]
  if (stack?.release) {
    return childSpec(executable('docker'), ['exec', ...containerEnvArgs, warmContainer(stack, 'tests'), ...pythonArgs])
  }
  return childSpec(executable('docker'), [
    'run', '--rm',
    ...(stack ? ['--network', `${stack.project}_default`] : []),
    '--mount', `type=bind,source=${ROOT},target=/workspace`,
    '--mount', `type=bind,source=${context.artifactDir},target=/artifacts`,
    '-w', '/workspace/backend',
    ...containerEnvArgs,
    BACKEND_TEST_IMAGE, ...pythonArgs,
  ])
}

function baseTestEnvironment(overrides = {}) {
  return {
    ...process.env,
    ENVIRONMENT: 'local',
    DATABASE_URL: 'postgresql+asyncpg://cronos_app:test@127.0.0.1:5432/cronos_test_db',
    MIGRATION_DATABASE_URL: 'postgresql+psycopg2://cronos_migrator:test@127.0.0.1:5432/cronos_test_db',
    TEST_DATABASE_URL: 'postgresql+asyncpg://cronos_app:test@127.0.0.1:5432/cronos_test_db',
    REDIS_URL: 'redis://127.0.0.1:9/0',
    CELERY_BROKER_URL: 'redis://127.0.0.1:9/0',
    DATABASE_POOLING_ENABLED: 'false',
    RATELIMIT_ENABLED: 'false',
    PYTHONPATH: BACKEND,
    ...overrides,
  }
}

export function formatCompactOutput({ code, output = '', logPath = null, maxFailureLines = 40 }) {
  const lines = output.split(/\r?\n/)
  while (lines.length && lines.at(-1) === '') lines.pop()
  if (code === 0) {
    const summary = [...lines].reverse().find((line) => line.trim().length > 0) || '(no output)'
    return logPath ? `${summary}\n[test] full log: ${logPath}` : summary
  }
  const tail = lines.slice(-maxFailureLines).join('\n') || '(no output)'
  return logPath ? `${tail}\n[test] full log: ${logPath}` : tail
}

export function compactRunOptions(context, slug) {
  return context?.compact && context?.artifactDir
    ? { compact: true, logPath: join(context.artifactDir, `${slug}.log`) }
    : {}
}

export async function spawnProcess(spec, { cwd = ROOT, env = process.env, capture = false, compact = false, logPath = null, label } = {}) {
  const startedAt = monotonicMs()
  if (label) console.log(`[test] ${label}: ${spec.executable} ${displayArgs(spec.args)}`)
  const pipeOutput = capture || compact
  const child = spawn(spec.executable, spec.args, {
    cwd,
    env,
    shell: false,
    stdio: pipeOutput ? ['ignore', 'pipe', 'pipe'] : 'inherit',
    windowsHide: true,
  })
  let stdout = ''
  let stderr = ''
  let combined = ''
  if (pipeOutput) {
    child.stdout.on('data', (chunk) => { stdout += chunk; combined += chunk })
    child.stderr.on('data', (chunk) => { stderr += chunk; combined += chunk })
  }
  const result = await new Promise((resolveResult, reject) => {
    child.once('error', reject)
    child.once('close', (code, signal) => resolveResult({ code: code ?? 1, signal, stdout, stderr }))
  })
  if (compact) {
    if (logPath) await writeFile(logPath, combined)
    const rendered = formatCompactOutput({ code: result.code, output: combined, logPath })
    if (result.code === 0) console.log(rendered)
    else console.error(rendered)
  }
  const durationMs = Math.round(monotonicMs() - startedAt)
  if (label) console.log(`[test] ${label}: exit ${result.code} in ${durationMs}ms`)
  return { ...result, durationMs }
}

async function runChecked(spec, options = {}) {
  const result = await spawnProcess(spec, options)
  if (result.code !== 0) {
    const error = new Error(`${options.label || spec.executable} failed with exit code ${result.code}`)
    error.exitCode = result.code
    error.runnerCode = options.environmentFailure ? 3 : 1
    error.result = result
    throw error
  }
  return result
}

async function runCapture(spec, options = {}) {
  const result = await spawnProcess(spec, { ...options, capture: true })
  if (result.code !== 0) {
    const error = new Error(`${options.label || spec.executable} failed with exit code ${result.code}`)
    error.exitCode = result.code
    error.runnerCode = 3
    error.result = result
    throw error
  }
  return result.stdout.trim()
}

function emptyCounts() {
  return {
    collected: null,
    passed: null,
    failed: null,
    skipped: null,
    errors: null,
  }
}

export function summarizeJunit(xml) {
  const cases = [...xml.matchAll(/<testcase\b[\s\S]*?(?:<\/testcase>|\/>)/g)].map(
    ([match]) => match,
  )
  if (!cases.length) return emptyCounts()
  const failed = cases.filter((testCase) => /<(?:failure|error)\b/.test(testCase)).length
  const skipped = cases.filter((testCase) => /<skipped\b/.test(testCase)).length
  const errors = cases.filter((testCase) => /<error\b/.test(testCase)).length
  return {
    collected: cases.length,
    passed: cases.length - failed - skipped,
    failed,
    skipped,
    errors,
  }
}

async function readJunitSummary(reportPath) {
  if (!reportPath || !(await access(reportPath).then(() => true).catch(() => false))) {
    return emptyCounts()
  }
  return summarizeJunit(await readFile(reportPath, 'utf8'))
}

// The long runtime proof must be a real, complete native run: every required
// case present and passed, none skipped, and at least the expected count. A
// green pytest exit with skipped cases must never satisfy the gate.
export function runtimeProofFailures(xml, { minCollected = 10, required = [] } = {}) {
  const failures = []
  const cases = [...xml.matchAll(/<testcase\b([^>]*?)(?:\/>|>([\s\S]*?)<\/testcase>)/g)]
    .map((match) => ({ attrs: match[1] ?? '', body: match[2] ?? '' }))
  const nameOf = (attrs) => attrs.match(/\bname="([^"]*)"/)?.[1] ?? ''
  if (!cases.length) failures.push('no test cases')
  const names = new Set(cases.map((testCase) => nameOf(testCase.attrs)))
  for (const requiredName of required) {
    if (!names.has(requiredName)) failures.push(`missing case ${requiredName}`)
  }
  const skipped = cases.filter((testCase) => /<skipped\b/.test(testCase.body)).length
  if (skipped) failures.push(`${skipped} skipped case(s)`)
  const notPassed = cases.filter((testCase) => /<(?:failure|error)\b/.test(testCase.body)).length
  if (notPassed) failures.push(`${notPassed} failed case(s)`)
  if (cases.length < minCollected) failures.push(`collected ${cases.length} < ${minCollected}`)
  return failures
}

function addPhaseTime(context, phase, durationMs) {
  if (!context || durationMs == null) return
  context.timings[phase] = (context.timings[phase] ?? 0) + durationMs
}

async function runRecorded(spec, options, context, metadata = {}) {
  const startedAt = monotonicMs()
  let result
  try {
    result = await runChecked(spec, options)
    return result
  } catch (error) {
    result = error.result
    throw error
  } finally {
    const durationMs = result?.durationMs ?? Math.round(monotonicMs() - startedAt)
    addPhaseTime(context, metadata.phase || 'tests_ms', durationMs)
    if (context?.suites && metadata.name) {
      const counts = await readJunitSummary(metadata.reportPath)
      context.suites.push({
        name: metadata.name,
        kind: metadata.kind || 'tests',
        report: metadata.reportPath ? metadata.reportPath.slice(ROOT.length + 1) : null,
        duration_ms: durationMs,
        workers: metadata.workers ?? null,
        ...counts,
      })
    }
  }
}

async function sha256(path) {
  return createHash('sha256').update(await readFile(path)).digest('hex')
}

async function setupBackend(context) {
  if (DOCKER_BACKEND) {
    await runChecked(childSpec(executable('docker'), [
      'build', '--target', 'ci', '-t', BACKEND_TEST_IMAGE, BACKEND,
    ]), { ...compactRunOptions(context, 'setup-backend-image'), label: 'build locked backend test image', environmentFailure: true })
    context.prepared.backend = true
    return
  }
  const python = executable('python')
  if (!(await access(localPython()).then(() => true).catch(() => false))) {
    await runChecked(childSpec(python, ['-m', 'venv', join(BACKEND, '.venv')]), {
      ...compactRunOptions(context, 'setup-backend-venv'),
      label: 'create backend virtualenv', environmentFailure: true,
    })
  }
  const venvPython = localPython()
  await runChecked(childSpec(venvPython, ['-m', 'pip', 'install', '--require-hashes', '-r', 'requirements-dev.txt']), {
    ...compactRunOptions(context, 'setup-backend-pip'),
    cwd: BACKEND, label: 'install backend locked dependencies', environmentFailure: true,
  })
  context.prepared.backend = true
}

export function frontendSetupNpmArgs() {
  return ['ci', '--ignore-scripts', '--prefer-offline', '--no-audit', '--no-fund']
}

const CHROMIUM_EXECUTABLES = {
  win32: [join('chrome-win', 'chrome.exe'), join('chrome-win64', 'chrome.exe')],
  darwin: [
    join('chrome-mac', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    join('chrome-mac-arm64', 'Chromium.app', 'Contents', 'MacOS', 'Chromium'),
    join('chrome-mac-x64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
    join('chrome-mac-arm64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
    join('chrome-mac', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
  ],
  linux: [join('chrome-linux', 'chrome'), join('chrome-linux64', 'chrome'), join('chrome-linux-arm64', 'chrome')],
}

const CHROMIUM_HEADLESS_EXECUTABLES = {
  win32: [
    join('chrome-headless-shell-win64', 'chrome-headless-shell.exe'),
    join('chrome-headless-shell-win32', 'chrome-headless-shell.exe'),
  ],
  darwin: [
    join('chrome-headless-shell-mac-x64', 'chrome-headless-shell'),
    join('chrome-headless-shell-mac-arm64', 'chrome-headless-shell'),
  ],
  linux: [
    join('chrome-headless-shell-linux64', 'chrome-headless-shell'),
    join('chrome-headless-shell-linux-arm64', 'chrome-headless-shell'),
    join('chrome-headless-shell-linux', 'chrome-headless-shell'),
  ],
}

export function findInstalledChromium({
  env = process.env,
  frontendDir = FRONTEND,
  platform = process.platform,
  homedir = os.homedir(),
  existsSync: checkExists = existsSync,
  readFileSync: readText = readFileSync,
} = {}) {
  let browsersDir
  if (env.PLAYWRIGHT_BROWSERS_PATH && env.PLAYWRIGHT_BROWSERS_PATH !== '0') {
    browsersDir = env.PLAYWRIGHT_BROWSERS_PATH
  } else if (platform === 'win32') {
    browsersDir = join(env.LOCALAPPDATA || join(homedir, 'AppData', 'Local'), 'ms-playwright')
  } else if (platform === 'darwin') {
    browsersDir = join(homedir, 'Library', 'Caches', 'ms-playwright')
  } else {
    browsersDir = join(homedir, '.cache', 'ms-playwright')
  }
  if (!checkExists(browsersDir)) return null

  const findInDir = (dir, table) => {
    const candidates = table[platform] ?? table.linux
    for (const rel of candidates) {
      const candidate = join(dir, rel)
      if (checkExists(candidate)) return candidate
    }
    return null
  }

  let chromiumRevision = null
  let headlessShellRevision = null
  try {
    const manifest = JSON.parse(readText(join(frontendDir, 'node_modules', 'playwright-core', 'browsers.json'), 'utf8'))
    const entries = Array.isArray(manifest?.browsers) ? manifest.browsers : []
    const chromium = entries.find((entry) => entry?.name === 'chromium')
    const headlessShell = entries.find((entry) => entry?.name === 'chromium-headless-shell')
    if (chromium?.revision) chromiumRevision = String(chromium.revision)
    if (headlessShell?.revision) headlessShellRevision = String(headlessShell.revision)
  } catch {
    return null
  }
  if (!chromiumRevision) return null

  const chromiumExec = findInDir(join(browsersDir, `chromium-${chromiumRevision}`), CHROMIUM_EXECUTABLES)
  if (!chromiumExec) return null

  if (headlessShellRevision) {
    const headlessDir = join(browsersDir, `chromium_headless_shell-${headlessShellRevision}`)
    const headlessReady = checkExists(join(headlessDir, 'INSTALLATION_COMPLETE'))
      || Boolean(findInDir(headlessDir, CHROMIUM_HEADLESS_EXECUTABLES))
    if (!headlessReady) return null
  }

  return chromiumExec
}

async function setupFrontend(context) {
  await runChecked(npmSpec(frontendSetupNpmArgs()), {
    ...compactRunOptions(context, 'setup-frontend-npm'),
    cwd: FRONTEND, label: 'install frontend locked dependencies', environmentFailure: true,
  })
  const installedChromium = findInstalledChromium()
  if (installedChromium) {
    console.log(`[test] Playwright Chromium already installed at ${installedChromium}; skipping install`)
  } else {
    await runChecked(npxSpec(['--no-install', 'playwright', 'install', 'chromium']), {
      ...compactRunOptions(context, 'setup-frontend-playwright'),
      cwd: FRONTEND, label: 'install Playwright Chromium', environmentFailure: true,
    })
  }
  context.prepared.frontend = true
}

async function runSetup(scope, context) {
  const startedAt = monotonicMs()
  if (scope === 'backend' || scope === 'all') await setupBackend(context)
  if (scope === 'frontend' || scope === 'all') await setupFrontend(context)
  addPhaseTime(context, 'preparation_ms', Math.round(monotonicMs() - startedAt))
  await writeSetupState(context)
}

async function writeSetupState(context) {
  const state = {
    revision: context.revision,
    preparedAt: new Date().toISOString(),
    lockfiles: {
      backend: await sha256(join(BACKEND, 'requirements-dev.txt')),
      frontend: await sha256(join(FRONTEND, 'package-lock.json')),
    },
  }
  await writeFile(join(context.artifactDir, 'setup-state.json'), `${JSON.stringify(state, null, 2)}\n`)
}

async function checkVersion(spec, expected, label) {
  try {
    const output = await runCapture(spec, { label })
    const match = output.match(/(\d+)(?:\.(\d+))?(?:\.(\d+))?/)
    const actual = match ? match.slice(1, 4).filter(Boolean).join('.') : 'unknown'
    if (!match || !expected.test(actual)) return `${label}: found ${actual}; expected ${expected.source}.`
  } catch (error) {
    return `${label}: executable unavailable; ${error.message}`
  }
  return null
}

async function runDoctor(profile, context) {
  const errors = []
  if (profile === 'fast' || profile === 'all') {
    errors.push(await checkVersion(childSpec(process.execPath, ['--version']), /^24\./, 'Node.js'))
    errors.push(await checkVersion(DOCKER_BACKEND
      ? childSpec(executable('docker'), ['run', '--rm', BACKEND_TEST_IMAGE, 'python', '--version'])
      : childSpec(executable('python'), ['--version']), /^3\.14\./, 'Python'))
    errors.push(await checkVersion(npmSpec(['--version']), /^11\./, 'npm'))
    if (!DOCKER_BACKEND && !(await access(localPython()).then(() => true).catch(() => false))) {
      errors.push('Backend virtualenv is missing; run node scripts/test.mjs setup --scope backend.')
    }
    if (!(await access(join(FRONTEND, 'node_modules')).then(() => true).catch(() => false))) {
      errors.push('Frontend dependencies are missing; run node scripts/test.mjs setup --scope frontend.')
    }
  }
  if (profile === 'integration' || profile === 'e2e' || profile === 'all') {
    errors.push(await checkVersion(childSpec(executable('docker'), ['--version']), /^29\./, 'Docker'))
    errors.push(await checkVersion(childSpec(executable('docker'), ['compose', 'version']), /^5\./, 'Docker Compose'))
  }
  if (profile === 'e2e' || profile === 'all') {
    try {
      validateE2eEnvironment()
    } catch (error) {
      errors.push(error.message)
    }
  }
  const meaningfulErrors = errors.filter(Boolean)
  if (meaningfulErrors.length) {
    meaningfulErrors.forEach((error) => console.error(`[doctor] ${error}`))
    const failure = new Error('Doctor found invalid environment.')
    failure.runnerCode = 3
    throw failure
  }
  context.doctor = profile
  console.log(`[doctor] ${profile}: ok`)
}

function backendCommand(args, overrides, context) {
  const env = baseTestEnvironment(overrides)
  return {
    spec: backendPythonSpec(['-m', 'pytest', '-c', join(BACKEND, 'pyproject.toml'), ...args], env, context, context.stack),
    options: { cwd: BACKEND, env },
  }
}

export function backendWorkerCount(args, fallback = 1) {
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index]
    let raw = null
    if (arg === '-n' || arg === '--numprocesses') raw = args[index + 1]
    else if (arg.startsWith('--numprocesses=')) raw = arg.slice('--numprocesses='.length)
    else if (/^-n.+$/.test(arg)) raw = arg.slice(2)
    if (raw == null) continue
    if (raw === 'auto') return os.cpus().length || fallback
    const parsed = Number.parseInt(raw, 10)
    if (Number.isFinite(parsed) && parsed >= 0) return Math.max(1, parsed)
  }
  return fallback
}

async function runBackendTests(paths, forwarded = [], overrides = {}, context, name = 'backend-unit') {
  const reportPath = join(context.artifactDir, `${name}.xml`)
  const pytestArgs = [...paths, ...forwarded, `--junitxml=${reportPath}`]
  const { spec, options } = backendCommand(pytestArgs, overrides, context)
  return runRecorded(spec, { ...options, ...compactRunOptions(context, name), label: `pytest ${paths.join(' ')}` }, context, {
    name,
    kind: 'pytest',
    reportPath,
    workers: name === 'backend-integration' ? INTEGRATION_WORKERS : backendWorkerCount(pytestArgs, 1),
  })
}

// The fast frontend run must cover every Vitest project. `dom-network` owns
// the critical data hooks, so omitting it silently drops those regressions.
// The TDD loop skips the 48-class CP-SAT proof (900-second budget). CI runs it
// by node id in `e2e-runtime`. A caller `-m` selection replaces the default.
// A path as the first argument replaces the whole suite: pytest loads only it.
export function backendTestPaths(suite, forwarded = []) {
  return forwarded[0]?.startsWith('tests/') ? [] : [join(BACKEND, 'tests', suite)]
}

function hasExplicitWorkers(forwarded) {
  return forwarded.some((arg) => (
    arg === '-n'
    || /^-n.+$/.test(arg)
    || arg === '--numprocesses'
    || arg.startsWith('--numprocesses=')
  ))
}

function isSingleTestTarget(forwarded) {
  return Boolean(forwarded[0]?.startsWith('tests/')) && !forwarded.slice(1).some((arg) => arg.startsWith('tests/'))
}

export function compactPytestArgs(forwarded = []) {
  const args = [...forwarded]
  const hasVerbosity = args.some((arg) => arg === '-q' || arg === '--quiet' || /^-v+$/.test(arg) || arg === '--verbose')
  const hasTb = args.some((arg) => arg === '--tb' || arg.startsWith('--tb='))
  const hasNoHeader = args.includes('--no-header')
  if (!hasVerbosity) args.push('-q')
  if (!hasTb) args.push('--tb=short')
  if (!hasNoHeader) args.push('--no-header')
  return args
}

export function backendFastArgs(forwarded = []) {
  const hasMarker = forwarded.some((arg) => arg === '-m' || (/^-m./.test(arg) && !arg.startsWith('--')))
  const args = hasMarker ? [...forwarded] : ['-m', 'not slow_solver', ...forwarded]
  if (!hasExplicitWorkers(forwarded)) {
    if (isSingleTestTarget(forwarded)) {
      args.push('-n', '0')
    } else {
      args.push('-n', String(FAST_BACKEND_WORKERS), '--dist=worksteal')
    }
  }
  return args
}

export function frontendFastArgs(forwarded = []) {
  return [
    'test', '--',
    '--project=node', '--project=dom', '--project=dom-network',
    ...forwarded,
  ]
}

// Each runner writes its own JUnit report. The caller report path is the same
// path `runRecorded` reads, so the run report carries the real suite counts
// instead of zero. Vitest and Playwright use different environment keys.
export function frontendJunitEnv(kind, reportPath) {
  if (!reportPath) return {}
  return kind === 'playwright'
    ? { PLAYWRIGHT_JUNIT_OUTPUT_FILE: reportPath }
    : { VITEST_JUNIT_OUTPUT_FILE: reportPath }
}

// These per-file gates are protected by policy: the critical manifest must
// declare them exactly, so a selection change can never silently drop them.
const CRITICAL_PROTECTED_GATES = Object.freeze([
  Object.freeze({ path: 'app/scheduler/domain/room_eligibility.py', fail_under: 100 }),
  Object.freeze({ path: 'app/scheduler/domain/candidate_validation.py', fail_under: 90 }),
])

// The critical CI selection is a single source of truth owned by the backend
// policy. The root runner reads it and turns explicit test paths into native
// pytest arguments, so the fast job never collects the full corpus and never
// duplicates the list in the workflow.
export function parseCriticalManifest(value) {
  const fail = (message) => {
    throw Object.assign(new Error(`Invalid critical manifest: ${message}`), { runnerCode: 3 })
  }
  if (!value || typeof value !== 'object') fail('expected an object')
  if (!Array.isArray(value.groups) || value.groups.length === 0) fail('expected at least one group')
  const names = new Set()
  const seenPaths = new Set()
  const groups = value.groups.map((group) => {
    const name = typeof group?.name === 'string' ? group.name : ''
    if (!/^[a-z][a-z0-9-]*$/.test(name)) fail(`invalid group name: ${JSON.stringify(group?.name)}`)
    if (names.has(name)) fail(`group names must be unique: ${name}`)
    names.add(name)
    if (!Array.isArray(group?.paths) || group.paths.length === 0) fail(`group ${name} needs at least one path`)
    const paths = group.paths.map((path) => {
      const value = typeof path === 'string' ? path : ''
      // A trusted path or pytest node id (`file.py::test_name`). Passed as a
      // native argument, never evaluated by a shell.
      if (!/^tests\/[A-Za-z0-9_\-/]+\.py(?:::test_\w+)?$/.test(value)) {
        fail(`path is outside tests/: ${JSON.stringify(path)}`)
      }
      if (seenPaths.has(value)) fail(`path is duplicated: ${value}`)
      seenPaths.add(value)
      return value
    })
    const args = Array.isArray(group.args) ? group.args.map(String) : []
    const workers = group.workers === undefined ? 1 : group.workers
    if (!Number.isInteger(workers) || workers < 1) fail(`group ${name} has an invalid worker count`)
    return { name, paths, args, workers }
  })
  const coverage = value.coverage ?? {}
  if (!Array.isArray(coverage.sources) || coverage.sources.length === 0) fail('expected coverage.sources')
  const seenSources = new Set()
  const sources = coverage.sources.map((source) => {
    const value = typeof source === 'string' ? source : ''
    if (!/^app\/[A-Za-z0-9_\-/]+\.py$/.test(value)) fail(`coverage source is outside app/: ${JSON.stringify(source)}`)
    if (seenSources.has(value)) fail(`coverage source is duplicated: ${value}`)
    seenSources.add(value)
    return value
  })
  const failUnder = coverage.fail_under === undefined ? 80 : coverage.fail_under
  if (!Number.isFinite(failUnder) || failUnder < 0 || failUnder > 100) fail('invalid coverage fail_under')
  const includes = (Array.isArray(coverage.includes) ? coverage.includes : []).map((entry) => {
    const path = typeof entry?.path === 'string' ? entry.path : ''
    const threshold = entry?.fail_under
    if (!/^app\/[A-Za-z0-9_\-/]+\.py$/.test(path)) fail(`invalid coverage include path: ${JSON.stringify(entry?.path)}`)
    if (!Number.isFinite(threshold) || threshold < 0 || threshold > 100) fail(`invalid coverage threshold for ${path}`)
    return { path, fail_under: threshold }
  })
  for (const gate of CRITICAL_PROTECTED_GATES) {
    const match = includes.find((entry) => entry.path === gate.path)
    if (!match || match.fail_under !== gate.fail_under) {
      fail(`protected coverage gate is required: ${gate.path} at ${gate.fail_under}`)
    }
  }
  return { groups, coverage: { sources, fail_under: failUnder, includes } }
}

export function criticalPytestArgs(group, reportPath) {
  return [...group.paths, ...group.args, `--junitxml=${reportPath}`]
}

async function runFrontendTests(
  args,
  label,
  env = {},
  context,
  name = label.toLowerCase().replaceAll(' ', '-'),
  phase = 'tests_ms',
  kind = 'vitest',
) {
  const reportPath = context ? join(context.artifactDir, `${name}.xml`) : null
  const testEnv = {
    ...process.env,
    VITE_API_BASE_URL: '/api/v1',
    ...frontendJunitEnv(kind, reportPath),
    ...env,
  }
  return runRecorded(npmSpec(args), {
    cwd: FRONTEND,
    env: testEnv,
    ...compactRunOptions(context, name),
    label,
  }, context, context ? {
    name,
    kind,
    reportPath,
    phase,
  } : {})
}

async function runFast(scope, forwarded, context) {
  if (scope === 'backend' || scope === 'all') {
    await reuseWarmStack(forwarded, context)
    const pytestForwarded = context.compact ? compactPytestArgs(forwarded) : forwarded
    await runBackendTests([
      ...backendTestPaths('unit', forwarded),
      '--disable-socket',
      '--allow-hosts=127.0.0.1,localhost',
    ], backendFastArgs(pytestForwarded), { RATELIMIT_ENABLED: 'false' }, context, 'backend-unit')
  }
  if (scope === 'frontend' || scope === 'all') {
    await runFrontendTests(
      frontendFastArgs(forwarded),
      'Vitest fast',
      {},
      context,
      'frontend-fast',
    )
  }
}

function composeSpec(args) {
  return childSpec(executable('docker'), ['compose', '-f', COMPOSE_FILE, '-p', args.project, ...args.rest])
}

function ensureTestEmail(value, name) {
  if (!value || !value.endsWith('+clerk_test@example.com')) {
    throw Object.assign(new Error(`${name} must be a reserved Clerk test email.`), { runnerCode: 3 })
  }
  return value
}

function parseDatabaseUrl(value) {
  return new URL(value.replace(/^postgresql\+[^:]+:/, 'postgresql:'))
}

export function validateDatabaseTargets({ runtimeUrl, migrationUrl, host, port, database }) {
  let runtime
  let migration
  try {
    runtime = parseDatabaseUrl(runtimeUrl)
    migration = parseDatabaseUrl(migrationUrl)
  } catch {
    throw Object.assign(new Error('Database URLs must be valid PostgreSQL URLs.'), { runnerCode: 3 })
  }
  const expected = { hostname: host, port: String(port), pathname: `/${database}` }
  for (const [name, url] of [['runtime', runtime], ['migration', migration]]) {
    if (url.hostname !== expected.hostname || url.port !== expected.port || url.pathname !== expected.pathname) {
      throw Object.assign(new Error(`The ${name} database URL is outside the owned test database.`), { runnerCode: 3 })
    }
  }
  if (runtime.hostname !== migration.hostname || runtime.port !== migration.port || runtime.pathname !== migration.pathname) {
    throw Object.assign(new Error('Runtime and migration database URLs must target the same database.'), { runnerCode: 3 })
  }
}

// Worktrees do not share the gitignored .env, so the Clerk test inputs live in
// one per-user file. Values already in the shell win; only Clerk inputs load.
export const E2E_ENV_FILE = join(os.homedir(), '.cronos', 'e2e.env')
const E2E_ENV_KEY = /^(CLERK_SECRET_KEY|VITE_CLERK_PUBLISHABLE_KEY|E2E_CLERK_[A-Z_]+)$/

export function loadE2eEnvFile(path = process.env.CRONOS_E2E_ENV_FILE || E2E_ENV_FILE, env = process.env) {
  let text
  try {
    text = readFileSync(path, 'utf8')
  } catch (error) {
    if (error.code === 'ENOENT') return false
    throw error
  }
  for (const line of text.split(/\r?\n/)) {
    const match = /^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/.exec(line)
    if (!match || !E2E_ENV_KEY.test(match[1]) || env[match[1]]) continue
    env[match[1]] = match[2].replace(/^(["'])(.*)\1$/, '$2')
  }
  return true
}

function validateE2eEnvironment() {
  loadE2eEnvFile()
  const publishableKey = process.env.VITE_CLERK_PUBLISHABLE_KEY || ''
  const secretKey = process.env.CLERK_SECRET_KEY || ''
  if (!publishableKey.startsWith('pk_test_')) {
    throw Object.assign(new Error('VITE_CLERK_PUBLISHABLE_KEY must be a pk_test_ key.'), { runnerCode: 3 })
  }
  if (!secretKey.startsWith('sk_test_')) {
    throw Object.assign(new Error('CLERK_SECRET_KEY must be an sk_test_ key.'), { runnerCode: 3 })
  }
  const adminEmail = ensureTestEmail(process.env.E2E_CLERK_ADMIN_EMAIL, 'E2E_CLERK_ADMIN_EMAIL')
  const teacherEmail = ensureTestEmail(process.env.E2E_CLERK_TEACHER_EMAIL, 'E2E_CLERK_TEACHER_EMAIL')
  const runKey = `${Date.now()}-${process.pid}`
  return {
    publishableKey,
    secretKey,
    adminEmail,
    teacherEmail,
    inviteCreateEmail: ensureTestEmail(
      process.env.E2E_CLERK_INVITE_CREATE_EMAIL || `e2e-create-${runKey}+clerk_test@example.com`,
      'E2E_CLERK_INVITE_CREATE_EMAIL',
    ),
    inviteConvertEmail: ensureTestEmail(
      process.env.E2E_CLERK_INVITE_CONVERT_EMAIL || `e2e-convert-${runKey}+clerk_test@example.com`,
      'E2E_CLERK_INVITE_CONVERT_EMAIL',
    ),
  }
}

async function ensurePortAvailable(port) {
  await new Promise((resolvePromise, rejectPromise) => {
    const server = net.createServer()
    server.once('error', () => rejectPromise(new Error(`E2E port ${port} is already in use.`)))
    server.listen(port, '127.0.0.1', () => server.close(resolvePromise))
  })
}

// Idempotent, so a warm stack that lost its tmpfs databases can run it again.
async function provisionTestDatabases({ project, composeEnv, compose }, context = null) {
  await runChecked(compose(['--profile', 'maintenance', 'run', '--rm', 'provision-db']), {
    ...compactRunOptions(context, 'provision-db'),
    env: composeEnv, label: 'provision test database roles', environmentFailure: true,
  })
  const statements = Array.from({ length: INTEGRATION_WORKERS }, (_, worker) => `cronos_test_gw${worker}`)
    .flatMap((database) => [
      `DROP DATABASE IF EXISTS ${database}`,
      `CREATE DATABASE ${database} OWNER cronos_migrator`,
      `GRANT CONNECT ON DATABASE ${database} TO cronos_app`,
    ])
  await runChecked(composeSpec({
    project,
    rest: [
      'exec', '-T', '-e', `PGPASSWORD=${composeEnv.POSTGRES_PASSWORD}`, 'db',
      'psql', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', '-d', 'postgres',
      ...statements.flatMap((statement) => ['-c', statement]),
    ],
  }), {
    ...compactRunOptions(context, 'create-worker-dbs'),
    env: composeEnv, label: 'create worker databases', environmentFailure: true,
  })
}

// A filtered run is a TDD step: it reuses one stack per worktree. The
// unfiltered run and other platforms keep a disposable stack.
export function usesWarmStack(forwarded, artifactDir, dockerBackend = DOCKER_BACKEND) {
  return dockerBackend && forwarded.length > 0 && artifactDir.startsWith(ARTIFACTS + sep)
}

// The credentials protect nothing but disposable data on a loopback port, so
// they derive from the worktree path and the runner keeps no state file.
export function warmStackIdentity(root = ROOT, prefix = WARM_PROJECT_PREFIX) {
  const derive = (name) => createHash('sha256').update(`${root}:${name}`).digest('hex')
  return {
    project: `${prefix}${derive('project').slice(0, 12)}`,
    postgresPassword: derive('postgres'),
    migratorPassword: derive('migrator'),
    appPassword: derive('app'),
  }
}

export function isWarmTestProject(name) {
  return typeof name === 'string' && /^cronos-(?:test|e2e)-warm-[0-9a-f]{12}$/.test(name)
}

export function orphanWarmNetworks(networks, activeWarmProjects = new Set()) {
  const active = activeWarmProjects instanceof Set ? activeWarmProjects : new Set(activeWarmProjects)
  return networks.filter((name) => {
    if (!name.endsWith('_default')) return false
    const project = name.slice(0, -'_default'.length)
    return isWarmTestProject(project) && !active.has(project)
  })
}

export function usesWarmE2eStack({ warm, ci, externalStack }) {
  return Boolean(warm && !ci && !externalStack)
}

export function hasAllRequiredServices(runningServices, required = WARM_E2E_SERVICES) {
  const running = new Set(runningServices)
  return required.every((service) => running.has(service))
}

const BACKEND_HASH_SKIP_DIRS = new Set(['tests', '__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache', '.venv', 'node_modules'])
const FRONTEND_SRC_HASH_SKIP_DIRS = new Set(['test', '__pycache__'])
const APP_HASH_CONFIG_FILES = [
  'backend/Dockerfile',
  'backend/requirements.txt',
  'backend/requirements-dev.txt',
  'frontend/Dockerfile',
  'frontend/package.json',
  'frontend/package-lock.json',
  'frontend/vite.config.js',
  'frontend/index.html',
  'frontend/nginx.conf',
  'frontend/nginx.ci.conf',
  'frontend/scripts/build-marketing-pages.mjs',
  'frontend/scripts/write-build-revision.mjs',
  'docker-compose.test.yml',
]

function collectHashedTree(root, relDir, skipDirs, skipFile, collected) {
  const absDir = join(root, relDir)
  if (!existsSync(absDir)) return
  for (const entry of readdirSync(absDir, { withFileTypes: true })) {
    const relPath = `${relDir}/${entry.name}`
    if (entry.isDirectory()) {
      if (!skipDirs.has(entry.name)) collectHashedTree(root, relPath, skipDirs, skipFile, collected)
    } else if (entry.isFile() && !skipFile(entry.name)) {
      collected.add(relPath)
    }
  }
}

export function computeAppSourceHash(root = ROOT, { buildArgs = {} } = {}) {
  const collected = new Set()
  collectHashedTree(
    root,
    'backend',
    BACKEND_HASH_SKIP_DIRS,
    (name) => name === '.env' || name.startsWith('.coverage'),
    collected,
  )
  collectHashedTree(root, 'frontend/src', FRONTEND_SRC_HASH_SKIP_DIRS, () => false, collected)
  collectHashedTree(root, 'frontend/public', new Set(), () => false, collected)
  for (const relPath of APP_HASH_CONFIG_FILES) {
    if (existsSync(join(root, relPath))) collected.add(relPath)
  }
  const sorted = [...collected].sort((left, right) => (left < right ? -1 : left > right ? 1 : 0))
  const hash = createHash('sha256')
  for (const relPath of sorted) {
    hash.update(`${relPath}\0`)
    hash.update(readFileSync(join(root, relPath)))
  }
  for (const [key, value] of Object.entries(buildArgs).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) {
    hash.update(`arg:${key}\0${value ?? ''}\0`)
  }
  return hash.digest('hex')
}

// The operating system frees the pipe when the runner dies, so a lock never
// goes stale. Resolves to the release function, or to null while a run holds it.
export async function acquireWarmStack(project) {
  const server = net.createServer()
  const path = process.platform === 'win32' ? `\\\\.\\pipe\\${project}` : `\0${project}`
  const acquired = await new Promise((resolveResult) => {
    server.once('error', () => resolveResult(false))
    server.listen(path, () => resolveResult(true))
  })
  return acquired ? () => new Promise((resolveResult) => server.close(() => resolveResult())) : null
}

export function staleWarmProjects(stacks, { current, now, lastRunAt }) {
  return stacks
    .filter(({ project }) => (
      (project.startsWith(WARM_PROJECT_PREFIX) || project.startsWith(WARM_E2E_PROJECT_PREFIX))
      && project !== current
    ))
    .filter(({ root }) => now - (lastRunAt(root) ?? 0) > WARM_IDLE_MS)
    .map(({ project }) => project)
}

function warmContainer(stack, service) {
  return `${stack.project}-${service}-1`
}

// Compose puts its project label on the images it builds, and `docker run`
// inherits it. Only the containers of a real stack have a working_dir.
export function composeContainerListArgs(format, project = null) {
  return [
    'ps', '--all', '--filter', 'label=com.docker.compose.project.working_dir',
    ...(project ? ['--filter', `label=com.docker.compose.project=${project}`] : []),
    '--format', format,
  ]
}

async function listWarmContainersByProject() {
  const listed = await runCapture(childSpec(executable('docker'), composeContainerListArgs(
    '{{.ID}}\t{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.project.working_dir"}}\t{{.State}}',
  )))
  const byProject = new Map()
  for (const line of listed.split(/\r?\n/)) {
    if (!line) continue
    const [id, project, root = '', state = ''] = line.split('\t')
    if (!isWarmTestProject(project)) continue
    let entry = byProject.get(project)
    if (!entry) {
      entry = { project, root, containerIds: [], hasRunning: false }
      byProject.set(project, entry)
    }
    if (id) entry.containerIds.push(id)
    if (!entry.root && root) entry.root = root
    if (state === 'running') entry.hasRunning = true
  }
  return byProject
}

export function composeDownEnv(env = process.env) {
  return {
    POSTGRES_PASSWORD: 'clean',
    CRONOS_MIGRATOR_PASSWORD: 'clean',
    CRONOS_APP_PASSWORD: 'clean',
    ...env,
  }
}

async function removeComposeProjectAndOrphans(project, containerIds = [], { env = process.env, label = 'remove warm test stack' } = {}) {
  await spawnProcess(composeSpec({ project, rest: ['down', '--volumes', '--remove-orphans'] }), {
    env: composeDownEnv(env), label,
  })
  const remaining = await runCapture(
    childSpec(executable('docker'), composeContainerListArgs('{{.ID}}', project)),
  ).catch(() => '')
  const leftoverIds = [...new Set([...containerIds, ...remaining.split(/\r?\n/).filter(Boolean)])]
    .filter((id) => remaining.split(/\r?\n/).includes(id))
  if (leftoverIds.length > 0) {
    await spawnProcess(childSpec(executable('docker'), ['rm', '-f', ...leftoverIds]), {
      label: `remove leftover containers for ${project}`,
    })
  }
}

async function removeOrphanWarmNetworks(activeWarmProjects) {
  const networksRaw = await runCapture(childSpec(executable('docker'), [
    'network', 'ls', '--format', '{{.Name}}',
  ])).catch(() => '')
  const networks = networksRaw.split(/\r?\n/).filter(Boolean)
  for (const network of orphanWarmNetworks(networks, activeWarmProjects)) {
    await spawnProcess(childSpec(executable('docker'), ['network', 'rm', network]), {
      label: `remove orphan warm network ${network}`,
    })
  }
}

async function removeStaleWarmStacks({ project: current, composeEnv }) {
  const byProject = await listWarmContainersByProject()
  const stacks = [...byProject.values()]
  // Every run creates its artifact directory, so the parent records the last run.
  const lastRunAt = (root) => (root
    ? (statSync(join(root, '.test-artifacts'), { throwIfNoEntry: false })?.mtimeMs ?? null)
    : null)
  const stale = staleWarmProjects(stacks, { current, now: Date.now(), lastRunAt })
  const removed = new Set()
  for (const project of stale) {
    const release = await acquireWarmStack(project)
    if (!release) continue
    try {
      await removeComposeProjectAndOrphans(project, byProject.get(project)?.containerIds ?? [], {
        env: composeEnv, label: 'remove idle warm test stack',
      })
      removed.add(project)
    } finally {
      await release()
    }
  }
  const activeWarmProjects = new Set(
    stacks
      .filter((entry) => !removed.has(entry.project) && (entry.hasRunning || entry.project === current))
      .map((entry) => entry.project),
  )
  await removeOrphanWarmNetworks(activeWarmProjects)
}

async function runClean() {
  const byProject = await listWarmContainersByProject()
  const activeWarmProjects = new Set()
  let removedStacks = 0
  for (const entry of byProject.values()) {
    const release = await acquireWarmStack(entry.project)
    if (!release) {
      console.log(`[test] skipping active warm stack: ${entry.project}`)
      activeWarmProjects.add(entry.project)
      continue
    }
    try {
      await removeComposeProjectAndOrphans(entry.project, entry.containerIds, {
        label: `remove warm stack ${entry.project}`,
      })
      removedStacks += 1
    } finally {
      await release()
    }
  }
  const localWarmE2eProject = warmStackIdentity(ROOT, WARM_E2E_PROJECT_PREFIX).project
  if (!activeWarmProjects.has(localWarmE2eProject)) {
    await rm(E2E_WARM_STATE_FILE, { force: true })
  }
  await removeOrphanWarmNetworks(activeWarmProjects)
  console.log(`[test] clean finished: removed ${removedStacks} warm stack(s)`)
}

async function copyBackendIntoWarmStack(stack, context = null) {
  await runChecked(childSpec(executable('tar'), [
    '-cf', '.test-artifacts/warm-backend.tar',
    '--exclude=.venv', '--exclude=.env', '--exclude=.pytest_cache', '--exclude=__pycache__', 'backend',
  ]), { ...compactRunOptions(context, 'warm-pack-backend'), label: 'pack backend', environmentFailure: true })
  // A killed runner leaves its pytest alive in the container: stop it first.
  await runChecked(childSpec(executable('docker'), [
    'exec', warmContainer(stack, 'tests'), 'sh', '-c',
    'kill -9 -1 2>/dev/null; find . -mindepth 1 -delete && tar --strip-components=1 -xf /workspace/.test-artifacts/warm-backend.tar',
  ]), { ...compactRunOptions(context, 'warm-copy-backend'), label: 'copy backend into the warm stack', environmentFailure: true })
}

async function startWarmStack(context, release) {
  const { project, postgresPassword, migratorPassword, appPassword } = warmStackIdentity()
  const composeEnv = {
    ...process.env,
    POSTGRES_PASSWORD: postgresPassword,
    CRONOS_MIGRATOR_PASSWORD: migratorPassword,
    CRONOS_APP_PASSWORD: appPassword,
  }
  const runtimeDatabaseUrl = `postgresql+asyncpg://cronos_app:${appPassword}@db:5432/cronos_test_db`
  const stack = {
    project,
    composeEnv,
    release,
    started: true,
    ownedResourceIds: new Set([project]),
    compose: (rest) => composeSpec({ project, rest }),
    env: baseTestEnvironment({
      DATABASE_URL: runtimeDatabaseUrl,
      MIGRATION_DATABASE_URL: `postgresql+psycopg2://cronos_migrator:${migratorPassword}@db:5432/cronos_test_db`,
      TEST_DATABASE_URL: runtimeDatabaseUrl,
      REDIS_URL: 'redis://redis:6379/0',
      CELERY_BROKER_URL: 'redis://redis:6379/0',
    }),
  }
  context.stack = stack
  await runChecked(stack.compose(['up', '-d', '--wait', 'db', 'redis', 'tests']), {
    ...compactRunOptions(context, 'warm-stack-up'),
    env: composeEnv, label: 'start or reuse the warm test stack', environmentFailure: true,
  })
  const databases = await runCapture(childSpec(executable('docker'), [
    'exec', warmContainer(stack, 'db'), 'psql', '-U', 'postgres', '-Atc',
    "SELECT count(*) FROM pg_database WHERE datname LIKE 'cronos_test_gw%'",
  ]))
  if (Number(databases) !== INTEGRATION_WORKERS) await provisionTestDatabases(stack, context)
  await Promise.all([
    copyBackendIntoWarmStack(stack, context),
    runCapture(childSpec(executable('docker'), ['exec', warmContainer(stack, 'redis'), 'redis-cli', 'flushall'])),
    removeStaleWarmStacks(stack),
  ])
  return stack
}

// Resolves to null when the run needs a disposable environment.
async function reuseWarmStack(forwarded, context) {
  if (!usesWarmStack(forwarded, context.artifactDir)) return null
  const release = await acquireWarmStack(warmStackIdentity().project)
  if (release) return startWarmStack(context, release)
  console.log('[test] another run holds the warm test stack: using a disposable environment')
  return null
}

function buildComposeEnv({ project, postgresPassword, migratorPassword, appPassword, e2eEnvironment = null }) {
  return {
    ...process.env,
    COMPOSE_PROJECT_NAME: project,
    POSTGRES_DB: 'cronos_test_db',
    POSTGRES_PASSWORD: postgresPassword,
    CRONOS_MIGRATOR_PASSWORD: migratorPassword,
    CRONOS_APP_PASSWORD: appPassword,
    ...(e2eEnvironment ? {
      CLERK_SECRET_KEY: e2eEnvironment.secretKey,
      E2E_CLERK_ADMIN_EMAIL: e2eEnvironment.adminEmail,
      E2E_CLERK_TEACHER_EMAIL: e2eEnvironment.teacherEmail,
      E2E_CLERK_INVITE_CREATE_EMAIL: e2eEnvironment.inviteCreateEmail,
      E2E_CLERK_INVITE_CONVERT_EMAIL: e2eEnvironment.inviteConvertEmail,
      E2E_CLERK_ORG_ID: '',
      E2E_CLERK_CREATE_ORGANIZATION: 'true',
    } : {}),
  }
}

async function readStackPortsAndEnv({ compose, composeEnv, appPassword, migratorPassword, full = false, e2eEnvironment = null }) {
  const dbPortOutput = await runCapture(compose(['port', 'db', '5432']), {
    env: composeEnv, label: 'read test PostgreSQL port',
  })
  const redisPortOutput = await runCapture(compose(['port', 'redis', '6379']), {
    env: composeEnv, label: 'read test Redis port',
  })
  const dbPort = Number(dbPortOutput.match(/:(\d+)\s*$/)?.[1])
  const redisPort = Number(redisPortOutput.match(/:(\d+)\s*$/)?.[1])
  if (!dbPort || !redisPort) throw Object.assign(new Error('Test stack did not publish loopback ports.'), { runnerCode: 3 })
  const runtimeDatabaseUrl = `postgresql+asyncpg://cronos_app:${appPassword}@127.0.0.1:${dbPort}/cronos_test_db`
  const migrationDatabaseUrl = `postgresql+psycopg2://cronos_migrator:${migratorPassword}@127.0.0.1:${dbPort}/cronos_test_db`
  validateDatabaseTargets({
    runtimeUrl: runtimeDatabaseUrl,
    migrationUrl: migrationDatabaseUrl,
    host: '127.0.0.1',
    port: dbPort,
    database: 'cronos_test_db',
  })
  return {
    dbPort,
    redisPort,
    frontendPort: full ? E2E_PORT : null,
    env: baseTestEnvironment({
      DATABASE_URL: runtimeDatabaseUrl,
      MIGRATION_DATABASE_URL: migrationDatabaseUrl,
      TEST_DATABASE_URL: runtimeDatabaseUrl,
      REDIS_URL: `redis://127.0.0.1:${redisPort}/0`,
      CELERY_BROKER_URL: `redis://127.0.0.1:${redisPort}/0`,
      ...(full && e2eEnvironment ? {
        BASE_URL: resolveE2eBaseUrl(),
        FRONTEND_URL: resolveE2eBaseUrl(),
        CLERK_AUTHORIZED_PARTIES: resolveE2eBaseUrl(),
        CLERK_SECRET_KEY: e2eEnvironment.secretKey,
        VITE_CLERK_PUBLISHABLE_KEY: e2eEnvironment.publishableKey,
        E2E_CLERK_ADMIN_EMAIL: e2eEnvironment.adminEmail,
        E2E_CLERK_TEACHER_EMAIL: e2eEnvironment.teacherEmail,
        E2E_CLERK_INVITE_CREATE_EMAIL: e2eEnvironment.inviteCreateEmail,
        E2E_CLERK_INVITE_CONVERT_EMAIL: e2eEnvironment.inviteConvertEmail,
        E2E_CLERK_AUTO_PROVISION: process.env.E2E_CLERK_AUTO_PROVISION || 'true',
        PLAYWRIGHT_SKIP_WEB_SERVER: '1',
        PLAYWRIGHT_WORKERS: String(E2E_WORKERS),
      } : {}),
    }),
  }
}

async function bringUpStackServices(stack, { full = false, appPassword, migratorPassword, e2eEnvironment = null, context = null }) {
  const { compose, composeEnv } = stack
  if (full) {
    await runChecked(compose(['build', 'backend', 'frontend']), {
      ...compactRunOptions(context, 'stack-build'),
      env: composeEnv, label: 'build test application stack', environmentFailure: true,
    })
  }
  await runChecked(compose(['up', '-d', '--wait', 'db', 'redis']), {
    ...compactRunOptions(context, 'stack-up-deps'),
    env: composeEnv, label: 'start test PostgreSQL and Redis', environmentFailure: true,
  })
  const portsAndEnv = await readStackPortsAndEnv({
    compose, composeEnv, appPassword, migratorPassword, full, e2eEnvironment,
  })
  await provisionTestDatabases(stack, context)
  if (full) {
    await runChecked(compose(['--profile', 'maintenance', 'run', '--rm', 'db-maintenance']), {
      ...compactRunOptions(context, 'stack-migrate'),
      env: composeEnv, label: 'apply test application migrations', environmentFailure: true,
    })
    await runChecked(compose(['up', '-d', '--wait', 'backend', 'worker', 'scheduler-supervisor', 'frontend']), {
      ...compactRunOptions(context, 'stack-up-app'),
      env: composeEnv, label: 'start test application stack', environmentFailure: true,
    })
  }
  Object.assign(stack, portsAndEnv)
  if (full) stack.e2eEnvironment = e2eEnvironment
}

async function startTestStack(context, { full = false } = {}) {
  const e2eEnvironment = full ? validateE2eEnvironment() : null
  if (full) await ensurePortAvailable(E2E_PORT)
  const token = `${Date.now()}-${process.pid}-${randomBytes(4).toString('hex')}`
  const project = `cronos-test-${token}`
  const postgresPassword = randomBytes(24).toString('hex')
  const migratorPassword = randomBytes(24).toString('hex')
  const appPassword = randomBytes(24).toString('hex')
  const composeEnv = buildComposeEnv({ project, postgresPassword, migratorPassword, appPassword, e2eEnvironment })
  const compose = (rest) => composeSpec({ project, rest })
  const stack = {
    project,
    composeEnv,
    migratorPassword,
    started: true,
    full,
    ownedResourceIds: new Set([project]),
    compose,
  }
  context.stack = stack
  await bringUpStackServices(stack, { full, appPassword, migratorPassword, e2eEnvironment, context })
  await writeFile(join(context.artifactDir, 'stack.json'), `${JSON.stringify({
    runId: context.runId,
    project,
    dbPort: stack.dbPort,
    redisPort: stack.redisPort,
    databases: [
      'cronos_test_db',
      ...Array.from({ length: INTEGRATION_WORKERS }, (_, worker) => `cronos_test_gw${worker}`),
    ],
  }, null, 2)}\n`)
  context.stack = stack
  return stack
}

async function readWarmE2eState() {
  try {
    return JSON.parse(await readFile(E2E_WARM_STATE_FILE, 'utf8'))
  } catch {
    return null
  }
}

async function runningComposeServices(project) {
  const output = await runCapture(childSpec(executable('docker'), [
    'ps', '--filter', `label=com.docker.compose.project=${project}`,
    '--filter', 'status=running',
    '--format', '{{.Label "com.docker.compose.service"}}',
  ])).catch(() => '')
  return output.split(/\r?\n/).filter(Boolean)
}

export function warmE2eDbResetStatements() {
  return [
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'cronos_test_db' AND pid <> pg_backend_pid()",
    'DROP DATABASE IF EXISTS cronos_test_db',
    'CREATE DATABASE cronos_test_db OWNER cronos_migrator',
    'GRANT CONNECT ON DATABASE cronos_test_db TO cronos_app',
  ]
}

export function e2eClerkExecEnvArgs(stack) {
  const e2e = stack?.e2eEnvironment
  if (!e2e) return []
  const pairs = [
    ['CLERK_SECRET_KEY', e2e.secretKey],
    ['E2E_CLERK_ADMIN_EMAIL', e2e.adminEmail],
    ['E2E_CLERK_TEACHER_EMAIL', e2e.teacherEmail],
    ['E2E_CLERK_INVITE_CREATE_EMAIL', e2e.inviteCreateEmail],
    ['E2E_CLERK_INVITE_CONVERT_EMAIL', e2e.inviteConvertEmail],
    ['E2E_CLERK_ORG_ID', stack?.composeEnv?.E2E_CLERK_ORG_ID ?? ''],
    ['E2E_CLERK_CREATE_ORGANIZATION', stack?.composeEnv?.E2E_CLERK_CREATE_ORGANIZATION ?? 'true'],
  ]
  return pairs.flatMap(([key, value]) => ['-e', `${key}=${value ?? ''}`])
}

async function startWarmE2eStack(context) {
  const e2eEnvironment = validateE2eEnvironment()
  const { project, postgresPassword, migratorPassword, appPassword } = warmStackIdentity(ROOT, WARM_E2E_PROJECT_PREFIX)
  const release = await acquireWarmStack(project)
  if (!release) {
    console.log('[test] another run holds the warm E2E stack: using a disposable environment')
    return startTestStack(context, { full: true })
  }
  const composeEnv = buildComposeEnv({ project, postgresPassword, migratorPassword, appPassword, e2eEnvironment })
  const compose = (rest) => composeSpec({ project, rest })
  const stack = {
    project,
    composeEnv,
    migratorPassword,
    release,
    started: true,
    full: true,
    e2eEnvironment,
    ownedResourceIds: new Set([project]),
    compose,
  }
  context.stack = stack

  const currentAppHash = computeAppSourceHash(ROOT, {
    buildArgs: {
      VITE_CLERK_PUBLISHABLE_KEY: e2eEnvironment.publishableKey,
      VITE_TURNSTILE_SITE_KEY: composeEnv.VITE_TURNSTILE_SITE_KEY || '1x00000000000000000000AA',
    },
  })
  const savedState = await readWarmE2eState()
  const runningServices = savedState?.project === project && savedState?.appHash === currentAppHash
    ? await runningComposeServices(project)
    : []

  if (savedState?.project === project && savedState?.appHash === currentAppHash && hasAllRequiredServices(runningServices)) {
    console.log(`[test] reusing warm E2E stack ${project} (${currentAppHash.slice(0, 12)})`)
    await runChecked(composeSpec({
      project,
      rest: [
        'exec', '-T', '-e', `PGPASSWORD=${postgresPassword}`, 'db',
        'psql', '-v', 'ON_ERROR_STOP=1', '-U', 'postgres', '-d', 'postgres',
        ...warmE2eDbResetStatements().flatMap((statement) => ['-c', statement]),
      ],
    }), {
      ...compactRunOptions(context, 'warm-e2e-reset-db'),
      env: composeEnv,
      label: 'reset warm E2E database',
      environmentFailure: true,
    })
    await Promise.all([
      runChecked(compose(['--profile', 'maintenance', 'run', '--rm', 'db-maintenance']), {
        ...compactRunOptions(context, 'warm-e2e-migrate'),
        env: composeEnv,
        label: 'apply warm E2E migrations',
        environmentFailure: true,
      }),
      runCapture(childSpec(executable('docker'), ['exec', warmContainer(stack, 'redis'), 'redis-cli', 'flushall'])),
    ])
    const portsAndEnv = await readStackPortsAndEnv({
      compose, composeEnv, appPassword, migratorPassword, full: true, e2eEnvironment,
    })
    Object.assign(stack, portsAndEnv)
  } else {
    console.log(`[test] rebuilding warm E2E stack ${project} (${currentAppHash.slice(0, 12)})`)
    await removeComposeProjectAndOrphans(project, [], { env: composeEnv, label: 'reset stale warm E2E stack' })
    await rm(E2E_WARM_STATE_FILE, { force: true })
    await ensurePortAvailable(E2E_PORT)
    await bringUpStackServices(stack, { full: true, appPassword, migratorPassword, e2eEnvironment, context })
    await mkdir(ARTIFACTS, { recursive: true })
    await writeFile(E2E_WARM_STATE_FILE, `${JSON.stringify({
      project,
      appHash: currentAppHash,
      updatedAt: new Date().toISOString(),
    }, null, 2)}\n`)
    await removeStaleWarmStacks(stack)
  }
  return stack
}

async function prepareE2eClerkState(context) {
  const stack = context.stack
  if (!stack?.full) return
  const output = await runCapture(stack.compose([
    'exec', '-T',
    '-e', `DATABASE_URL=postgresql+asyncpg://cronos_migrator:${stack.migratorPassword}@db:5432/cronos_test_db`,
    ...e2eClerkExecEnvArgs(stack),
    'backend', 'python', 'scripts/prepare_e2e_clerk_state.py',
  ]), {
    env: stack.composeEnv,
    label: 'prepare isolated E2E Clerk state',
  })
  let result
  try {
    result = JSON.parse(output)
  } catch {
    throw Object.assign(new Error('E2E Clerk preparation returned invalid JSON.'), { runnerCode: 3 })
  }
  if (!result.clerk_org_id) {
    throw Object.assign(new Error('E2E Clerk preparation returned no organization ID.'), { runnerCode: 3 })
  }
  stack.e2ePrepared = true
  stack.env = {
    ...stack.env,
    E2E_CLERK_ORG_ID: result.clerk_org_id,
  }
  context.e2eOrganizationId = result.clerk_org_id
}

async function cleanupE2eClerkState(context) {
  const stack = context.stack
  if (!stack?.full || !stack.e2ePrepared) return 0
  const result = await spawnProcess(
    stack.compose([
      'exec', '-T',
      '-e', `DATABASE_URL=postgresql+asyncpg://cronos_migrator:${stack.migratorPassword}@db:5432/cronos_test_db`,
      ...e2eClerkExecEnvArgs(stack),
      '-e', 'E2E_CLERK_DELETE_ORG=true',
      'backend', 'python', 'scripts/cleanup_e2e_clerk_invitations.py',
    ]),
    { env: stack.composeEnv, label: 'cleanup owned E2E Clerk invitations' },
  )
  return result.code
}

async function stopTestStack(context) {
  const stack = context.stack
  if (!stack?.started || !isOwnedResource(stack.project, stack.ownedResourceIds)) return 0
  if (stack.release) {
    await stack.release()
    stack.started = false
    return 0
  }
  const result = await spawnProcess(composeSpec({
    project: stack.project,
    rest: ['down', '--volumes', '--remove-orphans'],
  }), { env: stack.composeEnv, label: 'cleanup owned test stack' })
  stack.started = false
  return result.code
}

// The owned cleanup steps are independent. A failure in one must not stop the
// other, so an owned test stack always stops even when Clerk cleanup fails.
const OWNED_CLEANUP_STEPS = Object.freeze([
  ['clerk', cleanupE2eClerkState],
  ['stack', stopTestStack],
])

export async function cleanupOwnedResources(context, steps = OWNED_CLEANUP_STEPS) {
  let code = 0
  const failures = []
  for (const [label, cleanup] of steps) {
    try {
      const result = await cleanup(context)
      if (result) {
        code = code || result
        failures.push(`${label}: failed (${result})`)
      }
    } catch {
      code = code || 3
      failures.push(`${label}: failed (3)`)
    }
  }
  return { code, failures }
}

// A filtered run is a TDD step. The unfiltered run and CI keep the contracts.
export function integrationRunsContracts(forwarded = []) {
  return forwarded.length === 0
}

// The browser specs that the test plan selects for local changes: `null` when
// the plan needs no browser journey, `[]` for every project.
export function changedE2eArgs(changedPaths) {
  const plan = planFor({ changedPaths })
  if (!plan.browser) return null
  return plan.browserSpecs === 'all' ? [] : plan.browserSpecs
}

export function e2eRunArgs(project, forwarded = []) {
  return ['run', 'test:e2e', '--', ...(project ? ['--project', project] : []), ...forwarded]
}

async function runIntegration(forwarded = [], context, { coverage = false } = {}) {
  const preparationStartedAt = monotonicMs()
  const stack = await reuseWarmStack(forwarded, context) ?? await startTestStack(context)
  addPhaseTime(context, 'preparation_ms', Math.round(monotonicMs() - preparationStartedAt))
  try {
    const prefix = coverage
      ? ['-m', 'pytest', '--cov=app', '--cov-branch', '--cov-report=', '--cov-fail-under=0', '--cov-append']
      : ['-m', 'pytest']
    const integrationReport = join(context.artifactDir, 'backend-integration.xml')
    const integrationArgs = [
      ...prefix,
      '-c',
      join(BACKEND, 'pyproject.toml'),
      ...backendTestPaths('integration', forwarded),
      '-n',
      String(INTEGRATION_WORKERS),
      '--dist=loadscope',
      `--junitxml=${integrationReport}`,
      ...(context.compact ? compactPytestArgs(forwarded) : forwarded),
    ]
    await runRecorded(backendPythonSpec(integrationArgs, stack.env, context, stack), {
      cwd: BACKEND, env: stack.env, ...compactRunOptions(context, 'backend-integration'), label: 'backend integration tests',
    }, context, {
      name: 'backend-integration',
      kind: 'pytest',
      reportPath: integrationReport,
      workers: INTEGRATION_WORKERS,
    })
    if (!integrationRunsContracts(forwarded)) {
      console.log('[test] filtered run: infrastructure contracts skipped')
      return
    }
    const contractPrefix = coverage
      ? ['-m', 'pytest', '--cov=app', '--cov-branch', '--cov-report=', '--cov-fail-under=0', '--cov-append']
      : ['-m', 'pytest']
    const contractReport = join(context.artifactDir, 'backend-contracts.xml')
    await runRecorded(backendPythonSpec([
      ...contractPrefix,
      '-c',
      join(BACKEND, 'pyproject.toml'),
      join(BACKEND, 'tests', 'contracts'),
      ...(context.compact ? compactPytestArgs([]) : []),
      `--junitxml=${contractReport}`,
    ], stack.env, context, stack), {
      cwd: BACKEND, env: stack.env, ...compactRunOptions(context, 'backend-contracts'), label: 'backend infrastructure contracts',
    }, context, {
      name: 'backend-contracts',
      kind: 'pytest',
      reportPath: contractReport,
      workers: 1,
    })
  } finally {
    context.stack = stack
  }
}

async function runE2e(project, context, extraEnv = {}, forwarded = [], { warm = false } = {}) {
  const externalStack = process.env.E2E_EXTERNAL_STACK === '1'
  // The bounded capacity gate keeps its own explicit concurrency.
  const e2eWorkers = project === 'capacity' ? 2 : E2E_WORKERS
  const preparationStartedAt = monotonicMs()
  if (externalStack) {
    validateE2eEnvironment()
  } else if (usesWarmE2eStack({ warm, ci: Boolean(process.env.CI), externalStack })) {
    await startWarmE2eStack(context)
    await prepareE2eClerkState(context)
  } else {
    await startTestStack(context, { full: true })
    await prepareE2eClerkState(context)
  }
  context.e2eWorkers = e2eWorkers
  addPhaseTime(context, 'preparation_ms', Math.round(monotonicMs() - preparationStartedAt))
  const args = e2eRunArgs(project, forwarded)
  const capacityEnv = project === 'capacity'
    ? {
        CAPACITY_ENABLED: '1',
        CAPACITY_PROFILE: 'full',
        CAPACITY_DURATION_SECONDS: '600',
        CAPACITY_REPORT_PATH: join(context.artifactDir, 'capacity.json'),
      }
    : {}
  const stackIdentity = e2eStackTargetIdentity({
    externalStack,
    composeProjectName: process.env.COMPOSE_PROJECT_NAME,
    stackProject: context.stack?.project,
  })
  const e2eEnv = externalStack
    ? {
        ...process.env,
        E2E_COMPOSE_FILE: join(ROOT, 'docker-compose.ci.yml'),
        ...stackIdentity,
        BASE_URL: resolveE2eBaseUrl({ externalStack: true, baseUrl: process.env.BASE_URL }),
        PLAYWRIGHT_SKIP_WEB_SERVER: '1',
        PLAYWRIGHT_WORKERS: String(e2eWorkers),
        ...capacityEnv,
        ...extraEnv,
      }
    : {
        ...context.stack.env,
        E2E_COMPOSE_FILE: COMPOSE_FILE,
        ...stackIdentity,
        PLAYWRIGHT_WORKERS: String(e2eWorkers),
        ...capacityEnv,
        ...extraEnv,
      }
  // The Playwright runner writes its JUnit to the same `e2e-<project>.xml`
  // report the run report reads, so suite counts are the real case counts.
  await runFrontendTests(
    args,
    `Playwright ${project || 'all'}`,
    e2eEnv,
    context,
    `e2e-${project || 'all'}`,
    undefined,
    'playwright',
  )
  context.e2e = project || 'all'
}

// The long CP-SAT proofs (`slow_solver`) have their own weekly CI job, so the
// full corpus leaves them out, like `fast`.
export function fullUnitPytestArgs(unitReport) {
  return [
    '-m', 'pytest', '--cov=app', '--cov-branch', '--cov-report=', '--cov-fail-under=0',
    '-c', join(BACKEND, 'pyproject.toml'), join(BACKEND, 'tests', 'unit'),
    ...backendFastArgs(),
    '--disable-socket', '--allow-hosts=127.0.0.1,localhost', `--junitxml=${unitReport}`,
  ]
}

async function runE2eCommand({ changed, project, warm, forwarded }, context) {
  const selected = changed ? changedE2eArgs(localChangedPaths()) : []
  if (selected === null) {
    console.log('[test] e2e --changed: the local changes need no browser journey')
    return
  }
  if (changed) console.log(`[test] e2e --changed: ${selected.length ? selected.join(' ') : 'every project'}`)
  await runE2e(project, context, {}, [...selected, ...forwarded], { warm })
}

async function runAllBackend(context) {
  await runChecked(backendPythonSpec(['-m', 'ruff', 'format', '--check', BACKEND], baseTestEnvironment(), context), {
    cwd: ROOT, env: baseTestEnvironment(), ...compactRunOptions(context, 'ruff-format'), label: 'Ruff format check',
  })
  await runChecked(backendPythonSpec(['-m', 'ruff', 'check', BACKEND], baseTestEnvironment(), context), {
    cwd: ROOT, env: baseTestEnvironment(), ...compactRunOptions(context, 'ruff-check'), label: 'Ruff lint',
  })
  const unitReport = join(context.artifactDir, 'backend-unit.xml')
  const unitArgs = fullUnitPytestArgs(unitReport)
  await runRecorded(backendPythonSpec(unitArgs, baseTestEnvironment(), context), {
    cwd: BACKEND, env: baseTestEnvironment(), ...compactRunOptions(context, 'backend-unit'), label: 'backend unit tests with coverage',
  }, context, {
    name: 'backend-unit',
    kind: 'pytest',
    reportPath: unitReport,
    workers: backendWorkerCount(unitArgs, 1),
  })
  await runIntegration([], context, { coverage: true })
  const coverageStartedAt = monotonicMs()
  await runChecked(backendPythonSpec(['-m', 'coverage', 'report', '--fail-under=70'], baseTestEnvironment(), context), {
    cwd: BACKEND, env: baseTestEnvironment(), ...compactRunOptions(context, 'backend-coverage'), label: 'backend coverage gate',
  })
  await runChecked(backendPythonSpec([
    '-m', 'coverage', 'report',
    '--include=app/scheduler/domain/room_eligibility.py',
    '--fail-under=100',
  ], baseTestEnvironment(), context), {
    cwd: BACKEND, env: baseTestEnvironment(), ...compactRunOptions(context, 'scheduler-coverage'), label: 'scheduler coverage gate',
  })
  addPhaseTime(context, 'coverage_ms', Math.round(monotonicMs() - coverageStartedAt))
}

const CRITICAL_MANIFEST = join(BACKEND, 'tests', 'critical_manifest.json')

async function loadCriticalManifest(path = CRITICAL_MANIFEST) {
  let raw
  try {
    raw = JSON.parse(await readFile(path, 'utf8'))
  } catch (error) {
    throw Object.assign(new Error(`Critical manifest unavailable at ${path}: ${error.message}`), { runnerCode: 3 })
  }
  return parseCriticalManifest(raw)
}

// CI brings its own migrated services. A local Docker run has none, so it uses
// the warm stack of the worktree, as a filtered integration run does.
export function criticalNeedsStack(env = process.env, dockerBackend = DOCKER_BACKEND) {
  return dockerBackend && !env.DATABASE_URL && !env.TEST_DATABASE_URL && !env.MIGRATION_DATABASE_URL
}

// The critical run reuses the CI environment (services, migrations, ephemeral
// credentials) when present, and falls back to the local test defaults.
export function criticalEnvironment(overrides = {}, stack = null) {
  if (stack) return { ...stack.env, ...overrides }
  const fromProcess = {}
  for (const key of ['DATABASE_URL', 'MIGRATION_DATABASE_URL', 'TEST_DATABASE_URL', 'REDIS_URL', 'CELERY_BROKER_URL']) {
    if (process.env[key]) fromProcess[key] = process.env[key]
  }
  return { ...baseTestEnvironment({ ...fromProcess, ...overrides }) }
}

async function criticalPythonSpec(args, env, context) {
  if (DOCKER_BACKEND) return backendPythonSpec(args, env, context, context.stack)
  if (await access(localPython()).then(() => true).catch(() => false)) return childSpec(localPython(), args)
  return childSpec(executable('python'), args)
}

// Runs the critical backend selection in parallel groups, each with its own
// coverage data file, then combines them. A failure in any group or gate fails
// the run. The manifest is the one source of truth for the selected paths.
async function runCriticalBackend(context) {
  const manifest = await loadCriticalManifest()
  // `main` releases the stack after the run, because the coverage files live in it.
  if (criticalNeedsStack()) await reuseWarmStack(['critical'], context) ?? await startTestStack(context)
  const coverageStartedAt = monotonicMs()
  const parallelStartedAt = monotonicMs()
  const settled = await Promise.allSettled(manifest.groups.map(async (group) => {
    const reportPath = join(context.artifactDir, `critical-${group.name}.xml`)
    const coverageFile = join(BACKEND, `.coverage.${group.name}`)
    const env = criticalEnvironment({ COVERAGE_FILE: coverageFile, RATELIMIT_ENABLED: 'false' }, context.stack)
    const args = [
      '-m', 'pytest', '-q', '-c', join(BACKEND, 'pyproject.toml'),
      ...criticalPytestArgs(group, reportPath),
      '--cov=app', '--cov-branch', '--cov-report=', '--cov-fail-under=0',
    ]
    if (group.workers > 1) args.push('-n', String(group.workers), '--dist=loadscope')
    const spec = await criticalPythonSpec(args, env, context)
    return runRecorded(spec, {
      cwd: BACKEND, env, ...compactRunOptions(context, `critical-${group.name}`), label: `pytest critical ${group.name}`,
    }, context, {
      name: `critical-${group.name}`,
      kind: 'pytest',
      reportPath,
      // The groups run in parallel, so record the wall clock under `tests_ms`
      // instead of summing each group duration.
      phase: 'critical_groups_ms',
      workers: group.workers,
    })
  }))
  addPhaseTime(context, 'tests_ms', Math.round(monotonicMs() - parallelStartedAt))
  const failed = settled.find((result) => result.status === 'rejected')
  if (failed) throw failed.reason
  // A group that collected no test must fail: a missing JUnit is not green.
  let skipped = 0
  for (const group of manifest.groups) {
    const summary = await readJunitSummary(join(context.artifactDir, `critical-${group.name}.xml`))
    if (!Number.isInteger(summary.collected) || summary.collected < 1) {
      throw Object.assign(new Error(`Critical group ${group.name} produced no test results`), { runnerCode: 1 })
    }
    skipped += summary.skipped ?? 0
  }
  const env = criticalEnvironment({ COVERAGE_FILE: join(BACKEND, '.coverage') }, context.stack)
  await runChecked(await criticalPythonSpec([
    // Only the files of this run: an older local run may have left others behind.
    '-m', 'coverage', 'combine', ...manifest.groups.map((group) => join(BACKEND, `.coverage.${group.name}`)),
  ], env, context), {
    cwd: BACKEND, env, ...compactRunOptions(context, 'critical-coverage-combine'), label: 'combine critical coverage',
  })
  await runChecked(await criticalPythonSpec([
    '-m', 'coverage', 'report',
    `--include=${manifest.coverage.sources.join(',')}`,
    `--fail-under=${manifest.coverage.fail_under}`,
  ], env, context), { cwd: BACKEND, env, ...compactRunOptions(context, 'critical-coverage-gate'), label: 'critical coverage gate' })
  for (const [index, include] of manifest.coverage.includes.entries()) {
    await runChecked(await criticalPythonSpec([
      '-m', 'coverage', 'report', `--include=${include.path}`, `--fail-under=${include.fail_under}`,
    ], env, context), {
      cwd: BACKEND,
      env,
      ...compactRunOptions(context, `critical-coverage-gate-${index + 1}`),
      label: `critical coverage gate ${include.path}`,
    })
  }
  addPhaseTime(context, 'coverage_ms', Math.round(monotonicMs() - coverageStartedAt))
  if (skipped) throw Object.assign(new Error(`${skipped} skipped critical tests are not allowed`), { runnerCode: 1 })
}

async function runAllFrontend(context) {
  await runFrontendTests(['run', 'lint'], 'ESLint', {}, context, 'eslint')
  await runFrontendTests(['run', 'lint:dead-code'], 'Knip', {}, context, 'knip')
  await runFrontendTests(['run', 'lint:dead-code:production'], 'Knip production', {}, context, 'knip-production')
  await runFrontendTests(['run', 'test:marketing-build'], 'Node script tests', {}, context, 'marketing-build')
  await runFrontendTests(['run', 'test:marketing-assets'], 'Asset audit', {}, context, 'marketing-assets')
  await runFrontendTests(['run', 'test:coverage'], 'Vitest coverage', {}, context, 'frontend-coverage', 'coverage_ms')
  await runFrontendTests(['run', 'build'], 'Frontend build', {}, context, 'frontend-build')
  await runFrontendTests(['run', 'audit:production'], 'Production dependency audit', {}, context, 'frontend-audit')
}

async function runAll(scope, context) {
  if (scope === 'backend' || scope === 'all') await runAllBackend(context)
  if (scope === 'frontend' || scope === 'all') await runAllFrontend(context)
}

function aggregateCounts(suites) {
  const fields = ['collected', 'passed', 'failed', 'skipped', 'errors']
  return Object.fromEntries(fields.map((field) => {
    const values = suites.map((suite) => suite[field])
    return [field, values.every((value) => Number.isInteger(value))
      ? values.reduce((sum, value) => sum + value, 0)
      : null]
  }))
}

async function environmentSnapshot() {
  const version = async (spec) => {
    try {
      return (await runCapture(spec)).split(/\r?\n/, 1)[0].trim()
    } catch {
      return null
    }
  }
  return {
    operating_system: `${os.platform()} ${os.release()}`,
    architecture: os.arch(),
    cpu: os.cpus()[0]?.model || null,
    logical_cpus: os.cpus().length,
    memory_bytes: os.totalmem(),
    node: process.version,
    npm: await version(npmSpec(['--version'])),
    python: await version(childSpec(executable('python'), ['--version'])),
    docker: await version(childSpec(executable('docker'), ['--version'])),
    compose: await version(childSpec(executable('docker'), ['compose', 'version'])),
  }
}

async function gitSnapshot() {
  let clean = null
  let tree = null
  try {
    const status = await runCapture(childSpec(executable('git'), [
      'status', '--porcelain=v1', '--untracked-files=all',
    ]))
    clean = status.length === 0
    const head = await runCapture(childSpec(executable('git'), ['rev-parse', 'HEAD']))
    const diff = await runCapture(childSpec(executable('git'), ['diff', '--binary']))
    const staged = await runCapture(childSpec(executable('git'), ['diff', '--cached', '--binary']))
    const untracked = status
      .split(/\r?\n/)
      .filter((line) => line.startsWith('?? '))
      .map((line) => line.slice(3).trim())
    const digests = []
    for (const relative of untracked) {
      const content = await readFile(join(ROOT, relative)).catch(() => null)
      if (content) digests.push(createHash('sha256').update(content).digest('hex'))
    }
    tree = createHash('sha256')
      .update([head, status, diff, staged, ...digests].join('\n'))
      .digest('hex')
  } catch {
    // The revision remains useful when Git status is unavailable.
  }
  return { clean, tree }
}

async function writeRunReport(context, parsed, exitCode, cleanupCode) {
  const totalMs = Math.round(monotonicMs() - context.startedAt)
  const report = {
    revision: context.revision,
    git: context.git,
    environment: context.environment,
    command: parsed.command,
    scope: parsed.scope,
    profile: parsed.profile,
    project: parsed.project ?? null,
    workers: {
      integration: INTEGRATION_WORKERS,
      e2e: context.e2eWorkers ?? null,
    },
    timings: {
      preparation_ms: context.timings.preparation_ms,
      tests_ms: context.timings.tests_ms,
      coverage_ms: context.timings.coverage_ms,
      cleanup_ms: context.timings.cleanup_ms,
      total_ms: totalMs,
    },
    totals: aggregateCounts(context.suites),
    suites: context.suites,
    exit_code: exitCode,
    cleanup_exit_code: cleanupCode,
  }
  await writeFile(join(context.artifactDir, 'run.json'), `${JSON.stringify(report, null, 2)}\n`)
  return report
}

function benchmarkCommand(profile, scope) {
  if (profile === 'fast') return ['fast', '--scope', scope]
  if (profile === 'all') return ['all', '--scope', 'all']
  return [profile]
}

function median(values) {
  const sorted = [...values].sort((left, right) => left - right)
  return sorted[Math.floor(sorted.length / 2)]
}

async function runBenchmark(profile, scope, context) {
  const benchmarkDir = join(context.artifactDir, `benchmark-${profile}-${scope}`)
  await mkdir(benchmarkDir, { recursive: true })
  const samples = []
  let invalid = false

  for (let sample = 0; sample <= 5; sample += 1) {
    const warmup = sample === 0
    const sampleName = warmup ? 'warmup' : `sample-${sample}`
    const sampleDir = join(benchmarkDir, sampleName)
    await mkdir(sampleDir, { recursive: true })
    if (warmup) {
      await rm(join(FRONTEND, 'node_modules', '.vite'), { recursive: true, force: true })
      await rm(join(FRONTEND, 'node_modules', '.vitest'), { recursive: true, force: true })
    }
    const startedAt = monotonicMs()
    const child = await spawnProcess(
      childSpec(process.execPath, [fileURLToPath(import.meta.url), ...benchmarkCommand(profile, scope)]),
      {
        cwd: ROOT,
        env: {
          ...process.env,
          TEST_ARTIFACT_DIR: sampleDir,
          TEST_BENCHMARK_SAMPLE: sampleName,
          TEST_BENCHMARK_PARENT: context.runId,
        },
        label: `benchmark ${profile}/${scope} ${sampleName}`,
      },
    )
    const reportPath = join(sampleDir, 'run.json')
    const report = await access(reportPath).then(() => readFile(reportPath, 'utf8'))
      .then((value) => JSON.parse(value))
      .catch(() => null)
    const durationMs = report?.timings?.total_ms ?? Math.round(monotonicMs() - startedAt)
    const sampleReport = {
      sample: sampleName,
      warmup,
      cache_state: warmup ? 'cold' : 'warm',
      duration_ms: durationMs,
      exit_code: child.code,
      report: report ? `${sampleName}/run.json` : null,
      totals: report?.totals ?? null,
      timings: report?.timings ?? null,
    }
    samples.push(sampleReport)
    if (child.code !== 0) {
      invalid = true
      break
    }
  }

  const validSamples = samples.filter((sample) => !sample.warmup && sample.exit_code === 0)
  const summary = {
    revision: context.revision,
    profile,
    scope,
    warmup: samples.find((sample) => sample.warmup) ?? null,
    samples: validSamples,
    invalid,
    median_ms: !invalid && validSamples.length === 5 ? median(validSamples.map((sample) => sample.duration_ms)) : null,
    minimum_ms: !invalid && validSamples.length === 5 ? Math.min(...validSamples.map((sample) => sample.duration_ms)) : null,
    maximum_ms: !invalid && validSamples.length === 5 ? Math.max(...validSamples.map((sample) => sample.duration_ms)) : null,
  }
  await writeFile(join(context.artifactDir, `benchmark-${profile}-${scope}.json`), `${JSON.stringify(summary, null, 2)}\n`)
  if (invalid || validSamples.length !== 5) {
    throw Object.assign(new Error(`Benchmark ${profile}/${scope} is invalid.`), { runnerCode: 1 })
  }
}

async function currentRevision() {
  try {
    return (await runCapture(childSpec(executable('git'), ['rev-parse', 'HEAD']), { label: 'read revision' })) || 'unknown'
  } catch {
    return 'unknown'
  }
}

export async function main(argv = process.argv.slice(2)) {
  let parsed
  try {
    parsed = parseArgs(argv)
  } catch (error) {
    console.error(error.message)
    return error.usage ? 2 : 1
  }
  const runId = process.env.E2E_RUN_ID || `${Date.now()}-${process.pid}`
  const artifactDir = process.env.TEST_ARTIFACT_DIR
    ? resolve(process.env.TEST_ARTIFACT_DIR)
    : join(ARTIFACTS, runId)
  await mkdir(artifactDir, { recursive: true })
  const context = {
    runId,
    artifactDir,
    compact: parsed.compact,
    revision: await currentRevision(),
    git: await gitSnapshot(),
    environment: await environmentSnapshot(),
    prepared: {},
    suites: [],
    startedAt: monotonicMs(),
    timings: {
      preparation_ms: null,
      tests_ms: null,
      coverage_ms: null,
      cleanup_ms: null,
    },
  }
  let primaryCode = 0
  try {
    switch (parsed.command) {
      case 'setup': await runSetup(parsed.scope, context); break
      case 'doctor': await runDoctor(parsed.profile, context); break
      case 'fast': await runFast(parsed.scope, parsed.forwarded, context); break
      case 'critical': await runCriticalBackend(context); break
      case 'integration': await runIntegration(parsed.forwarded, context); break
      case 'e2e': await runE2eCommand(parsed, context); break
      case 'capacity': await runE2e('capacity', context); break
      case 'capacity-smoke':
        await runE2e('capacity', context, {
          CAPACITY_ENABLED: '1',
          CAPACITY_PROFILE: 'smoke',
          CAPACITY_DURATION_SECONDS: '30',
          CAPACITY_REPORT_PATH: join(context.artifactDir, 'capacity-smoke.json'),
        })
        break
      case 'all': await runAll(parsed.scope, context); break
      case 'benchmark': await runBenchmark(parsed.profile, parsed.scope, context); break
      case 'clean': await runClean(); break
    }
  } catch (error) {
    primaryCode = error.runnerCode || 1
    console.error(`[test] ${error.message}`)
    if (!parsed.compact && error.result?.stderr) console.error(error.result.stderr)
  }
  let cleanupCode = 0
  const cleanupStartedAt = monotonicMs()
  const cleanup = await cleanupOwnedResources(context)
  cleanupCode = cleanup.code
  for (const failure of cleanup.failures) console.error(`[test] cleanup failed: ${failure}`)
  context.timings.cleanup_ms = Math.round(monotonicMs() - cleanupStartedAt)
  const exitCode = preservePrimaryFailure(primaryCode, cleanupCode ? 3 : 0)
  await writeRunReport(context, parsed, exitCode, cleanupCode)
  return exitCode
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = await main()
  } catch (error) {
    console.error(error)
    process.exitCode = 3
  }
}
