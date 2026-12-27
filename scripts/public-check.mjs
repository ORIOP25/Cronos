import { spawn, spawnSync } from 'node:child_process'
import {
  createWriteStream,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { pipeline } from 'node:stream/promises'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const DEFAULT_OUT = join(ROOT, '.test-artifacts', 'public-check')
const GITLEAKS_IMAGE = 'zricethezav/gitleaks:v8.28.0'
const PARALLEL_DOWNLOADS = 8
// The same kind of finding repeats in each CI log: more places than this become one line.
const MAX_PLACES = 10
// The list of every run of the repository is larger than the 1 MiB that Node accepts.
const MAX_OUTPUT = 512 * 1024 * 1024
// Windows has a tar that reads zip files. The tar of Git Bash does not.
const WINDOWS_TAR = join(process.env.SystemRoot ?? 'C:/Windows', 'System32', 'tar.exe')
export const DOCKER_UNAVAILABLE = 'Docker indisponível'
export const GH_UNAVAILABLE = 'gh indisponível'

const SECTION_LABELS = [
  ['history', 'Ficheiros e histórico'],
  ['ciLogs', 'Registos do CI'],
  ['ciArtifacts', 'Ficheiros guardados pelo CI'],
  ['pullRequests', 'Pull requests e comentários'],
  ['workflows', 'Testes de pessoas de fora'],
]

export function parseArgs(argv) {
  const options = { privateWords: null, envFiles: [], out: DEFAULT_OUT, maxRuns: null }
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index]
    const value = () => {
      if (index + 1 >= argv.length) throw new Error(`falta o valor de ${arg}`)
      index += 1
      return argv[index]
    }
    if (arg === '--private-words') options.privateWords = value()
    else if (arg === '--env-file') options.envFiles.push(value())
    else if (arg === '--out') options.out = value()
    else if (arg === '--max-runs') {
      const raw = value()
      if (!/^\d+$/.test(raw)) throw new Error('--max-runs precisa de um número inteiro')
      options.maxRuns = Number(raw)
    } else throw new Error(`opção desconhecida: ${arg}`)
  }
  return options
}

const UNREAD_BINARY = 'ficheiro binário por ver à mão'
const HARMLESS_BINARY = /\.(png|jpe?g|gif|webp|avif|ico|woff2?|ttf|otf|webm|mp4)$/i

// Cloudflare publishes these keys for tests.
const TURNSTILE_TEST_KEY = /^[123]x0{10}/
const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', 'db', 'redis', 'postgres'])

function isLocalUrl(value) {
  if (!value.includes('://')) return false
  try {
    const url = new URL(value)
    return LOCAL_HOSTS.has(url.hostname.toLowerCase())
  } catch {
    return false
  }
}

export function knownValues(envText) {
  const values = []
  for (const rawLine of envText.split(/\r?\n/)) {
    const line = rawLine.trim()
    if (!line || line.startsWith('#')) continue
    const separator = line.indexOf('=')
    if (separator <= 0) continue
    const name = line.slice(0, separator).trim()
    if (!/(KEY|SECRET|TOKEN|PASSWORD|DSN|URL)/i.test(name)) continue
    const raw = line.slice(separator + 1).trim()
    const quoted = /^(["'])(.*?)\1/.exec(raw)
    const value = quoted ? quoted[2] : raw.replace(/\s+#.*$/, '')
    if (value.length < 12) continue
    if (value.startsWith('pk_test_') || TURNSTILE_TEST_KEY.test(value)) continue
    if (isLocalUrl(value)) continue
    values.push({ name, value })
  }
  return values
}

function normalize(text) {
  return text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()
}

const normalizedWords = new Map()
// The history has millions of lines: each word is normalized once.
function normalizedWord(word) {
  if (!normalizedWords.has(word)) normalizedWords.set(word, normalize(word))
  return normalizedWords.get(word)
}

// A short word also appears inside other words: it counts only when it stands alone.
function hasWord(text, word) {
  if (word.length >= 5) return text.includes(word)
  const letter = /[\p{L}\p{N}]/u
  for (let at = text.indexOf(word); at >= 0; at = text.indexOf(word, at + 1)) {
    if (!letter.test(text[at - 1] ?? '') && !letter.test(text[at + word.length] ?? '')) return true
  }
  return false
}

export function privateWords(text) {
  const seen = new Set()
  const words = []
  for (const line of text.split(/\r?\n/)) {
    const word = line.trim()
    if (!word) continue
    if (word.length < 3) throw new Error('uma palavra privada tem menos de 3 letras')
    const key = normalize(word)
    if (seen.has(key)) continue
    seen.add(key)
    words.push(word)
  }
  return words
}

export function findText(text, { values = [], words = [] } = {}) {
  const findings = []
  for (const { name, value } of values) {
    if (text.includes(value)) findings.push({ kind: `known secret ${name}` })
  }
  const normalizedText = words.length ? normalize(text) : ''
  words.forEach((word, index) => {
    if (hasWord(normalizedText, normalizedWord(word))) findings.push({ kind: 'private word', index })
  })
  return findings
}

function withoutComment(line) {
  return line.replace(/(^|\s)#.*$/, '')
}

function linesOf(text) {
  return text.split(/\r?\n/)
}

function triggerSection(text) {
  const lines = linesOf(text)
  for (let index = 0; index < lines.length; index += 1) {
    const match = /^on\s*:\s*(.*)$/.exec(lines[index])
    if (!match) continue
    if (match[1].trim()) return withoutComment(match[1])
    const block = []
    for (let next = index + 1; next < lines.length; next += 1) {
      const line = lines[next]
      if (!line.trim()) continue
      if (/^\S/.test(line)) break
      block.push(withoutComment(line))
    }
    return block.join('\n')
  }
  return ''
}

function jobBlocks(text) {
  const lines = linesOf(text)
  const start = lines.findIndex((line) => /^jobs\s*:/.test(line))
  if (start < 0) return []
  let jobIndent = null
  let current = null
  const jobs = []
  for (let index = start + 1; index < lines.length; index += 1) {
    const line = lines[index]
    const trimmed = line.trim()
    if (!trimmed) {
      if (current) current.lines.push(line)
      continue
    }
    if (/^\S/.test(line)) break
    const indent = line.match(/^ */)[0].length
    if (trimmed.startsWith('#')) {
      if (current) current.lines.push(line)
      continue
    }
    if (jobIndent === null) jobIndent = indent
    if (indent === jobIndent && /^[^\s:][^:]*:\s*/.test(trimmed)) {
      if (current) jobs.push(current)
      current = { name: trimmed.split(':')[0], lines: [line] }
    } else if (current) {
      current.lines.push(line)
    }
  }
  if (current) jobs.push(current)
  return jobs
}

function jobCondition(job) {
  const lines = job.lines
  const base = lines[0].match(/^ */)[0].length
  for (let index = 1; index < lines.length; index += 1) {
    const line = lines[index]
    const indent = line.match(/^ */)[0].length
    if (indent !== base + 2) continue
    const match = /^if\s*:\s*(.*)$/.exec(line.trim())
    if (!match) continue
    const value = [match[1]]
    if (!match[1].trim() || /^[>|][-+]?$/.test(match[1].trim())) {
      for (let next = index + 1; next < lines.length; next += 1) {
        const nextLine = lines[next]
        if (!nextLine.trim()) continue
        if (nextLine.match(/^ */)[0].length <= indent) break
        value.push(nextLine.trim())
      }
    }
    return value.join(' ')
  }
  return ''
}

function hasSelfHosted(job) {
  const lines = job.lines
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index]
    if (line.trim().startsWith('#')) continue
    const match = /^(\s*)runs-on\s*:\s*(.*)$/.exec(line)
    if (!match) continue
    const indent = match[1].length
    const value = withoutComment(match[2])
    if (/\bself-hosted\b/.test(value)) return true
    if (!value.trim() || /^[>|][-+]?$/.test(value.trim())) {
      for (let next = index + 1; next < lines.length; next += 1) {
        const nextLine = lines[next]
        if (!nextLine.trim()) continue
        if (nextLine.match(/^ */)[0].length <= indent) break
        if (/\bself-hosted\b/.test(withoutComment(nextLine))) return true
      }
    }
  }
  return false
}

function usesSecrets(job) {
  for (const rawLine of job.lines) {
    if (rawLine.trim().startsWith('#')) continue
    const line = withoutComment(rawLine)
    if (/^secrets\s*:\s*inherit\b/.test(line.trim())) return true
    for (const match of line.matchAll(/\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)/g)) {
      if (match[1] !== 'GITHUB_TOKEN') return true
    }
  }
  return false
}

export function workflowRisks(files) {
  const risks = []
  for (const { path, text } of files) {
    const trigger = triggerSection(text)
    if (/\bpull_request_target\b/.test(trigger)) risks.push({ path, kind: 'pull_request_target' })
    if (/\bworkflow_run\b/.test(trigger)) risks.push({ path, kind: 'workflow_run' })
    const jobs = jobBlocks(text)
    if (jobs.some(hasSelfHosted)) risks.push({ path, kind: 'self-hosted' })
    const guarded = (job) => jobCondition(job).includes('head.repo.full_name == github.repository')
    const beforeJobs = { lines: linesOf(text.split(/^jobs\s*:/m)[0]) }
    if (/\bpull_request\b/.test(trigger)
      && (usesSecrets(beforeJobs) || jobs.some((job) => usesSecrets(job) && !guarded(job)))) {
      risks.push({ path, kind: 'secrets' })
    }
  }
  return risks
}

// The rule and the name of the setting. gitleaks already hid the value.
export function keyKind({ RuleID, Match }) {
  const name = /([A-Za-z_][\w.-]{2,39})["']?\s*[:=]/.exec(Match ?? '')
  return [RuleID || 'known secret', name?.[1]].filter(Boolean).join(' ')
}

function indexLabel(finding) {
  return finding.index === undefined ? '' : ` #${finding.index}`
}

function placeOf(section, finding) {
  const line = finding.line ? `:${finding.line}` : ''
  if (section === 'history') {
    return `${finding.file ?? ''}${line} (${finding.commit ?? ''}) ${finding.kind}${indexLabel(finding)}`
  }
  if (section === 'ciLogs') {
    return `run ${finding.run ?? '?'}, ${finding.file ?? ''}${line} ${finding.kind}${indexLabel(finding)}`
  }
  if (section === 'ciArtifacts') {
    return `artefacto ${finding.artifact ?? '?'}, ${finding.file ?? ''}${line} ${finding.kind}${indexLabel(finding)}`
  }
  if (section === 'pullRequests') {
    return `${finding.where ?? 'GitHub'} ${finding.kind}${indexLabel(finding)}`
  }
  return `${finding.file ?? ''} ${finding.kind}`
}

export function summary(result) {
  const lines = []
  for (const [key, label] of SECTION_LABELS) {
    const section = result.sections?.[key] ?? { findings: [] }
    if (section.error) lines.push(`${label}: não verificado: ${section.error}`)
    else lines.push(`${label}: ${section.findings?.length ? section.findings.length : 'OK'}`)
  }
  for (const [key, label] of SECTION_LABELS) {
    const groups = Map.groupBy(result.sections?.[key]?.findings ?? [], (finding) => `${finding.kind}${indexLabel(finding)}`)
    for (const findings of groups.values()) {
      const shown = findings.length > MAX_PLACES ? findings.slice(0, 1) : findings
      const total = shown.length < findings.length ? ` (${findings.length} vezes, esta é a primeira)` : ''
      for (const finding of shown) lines.push(`- ${label}: ${placeOf(key, finding)}${total}`)
    }
  }
  if (result.expired) lines.push(`Registos que o GitHub já apagou: ${result.expired}`)
  lines.push('Depois de tornar público, exigir aprovação para todos os testes de pessoas de fora (Settings > Actions > General).')
  lines.push('Qualquer pessoa passa a ver o código, o histórico e o email dos commits. Uma cópia feita nesse período não se apaga.')
  return lines.join('\n')
}

export function exitCode(result) {
  const sections = Object.values(result.sections ?? {})
  if (sections.some((section) => section.error)) return 2
  if (sections.some((section) => (section.findings?.length ?? 0) > 0)) return 1
  return 0
}

function runSync(command, args, options = {}) {
  return spawnSync(command, args, { encoding: 'utf8', maxBuffer: MAX_OUTPUT, ...options })
}

function succeeded(result) {
  return Boolean(result) && !result.error && result.status === 0
}

// The reason why each tool cannot run, or null.
export function missingTools({ run = runSync } = {}) {
  const ok = (command, args) => {
    try {
      return succeeded(run(command, args, {}))
    } catch {
      return false
    }
  }
  return {
    docker: ok('docker', ['info']) ? null : DOCKER_UNAVAILABLE,
    gh: ok('gh', ['auth', 'status']) ? null : GH_UNAVAILABLE,
  }
}

export function emptyResult() {
  return {
    sections: Object.fromEntries(SECTION_LABELS.map(([key]) => [key, { findings: [] }])),
    expired: 0,
  }
}

// A check without its tool, or that fails, leaves its sections as not verified.
export async function attempt(result, sections, missingTool, work) {
  const fail = (reason) => sections.forEach((key) => setError(result, key, reason))
  if (missingTool) return fail(missingTool)
  try {
    await work()
  } catch (error) {
    fail(error.message)
  }
}

function setError(result, key, reason) {
  const section = result.sections[key]
  if (!section.error) section.error = reason
}

// Reads `git log -p -c`: messages, file names, added lines, and the lines that a merge wrote.
export function historyReader({ values, words, add }) {
  let commit = null
  let file = null
  let prefix = 0
  let inMessage = false
  const look = (text, place) => {
    for (const found of findText(text, { values, words })) add({ commit, file: place, ...found })
  }
  return (line) => {
    if (/^commit:[0-9a-f]{40}$/.test(line)) {
      commit = line.slice('commit:'.length)
      file = null
      prefix = 0
      inMessage = true
    } else if (/^diff --(git|combined|cc) /.test(line)) {
      // The names are here also for a rename, an empty file and a binary file, that have no `+++` line.
      const names = line.replace(/^diff --\w+ /, '')
      file = names.replace(/^.* "?b\//, '').replace(/"$/, '')
      prefix = 0
      inMessage = false
      look(names, file)
    } else if (inMessage) {
      look(line, 'mensagem')
    } else if (/^Binary files .*differ$/.test(line)) {
      if (!HARMLESS_BINARY.test(file)) add({ commit, file, kind: UNREAD_BINARY })
    } else if (!prefix && /^(---|\+\+\+) /.test(line)) {
      // The names of the file, already read above.
    } else if (/^@@+ /.test(line)) {
      prefix = line.match(/^@+/)[0].length - 1
    } else if (prefix && file && line.slice(0, prefix).includes('+')) {
      look(line.slice(prefix), file)
    }
  }
}

export function streamGitHistory({ mirror, values, words, result }) {
  return new Promise((resolvePromise, reject) => {
    const child = spawn('git', ['-C', mirror, '-c', 'core.quotepath=off', 'log', '-p', '-c', '--all', '--no-color', '--format=commit:%H%n%B'])
    const seen = new Set()
    const read = historyReader({
      values,
      words,
      add: (finding) => {
        const key = `${finding.commit}|${finding.file}|${finding.kind}|${finding.index}`
        if (seen.has(key)) return
        seen.add(key)
        result.sections.history.findings.push(finding)
      },
    })
    child.stderr.resume()
    child.on('error', () => reject(new Error('git log falhou')))
    // Only `\n` ends a line of Git: `readline` also cuts inside the text of a file.
    let rest = ''
    child.stdout.setEncoding('utf8')
    child.stdout.on('data', (chunk) => {
      const lines = (rest + chunk).split('\n')
      rest = lines.pop()
      lines.forEach((line) => read(line.replace(/\r$/, '')))
    })
    child.on('close', (code) => {
      if (rest) read(rest)
      if (code === 0) resolvePromise()
      else reject(new Error('git log falhou'))
    })
  })
}

// GitHub also keeps the commits of every pull request: the local clone does not have them.
export function mirrorOf({ root, out, run }) {
  const mirror = join(out, 'github.git')
  const origin = run('git', ['remote', 'get-url', 'origin'], { cwd: root })
  if (!succeeded(origin)) throw new Error('repositório GitHub desconhecido')
  const copied = existsSync(mirror)
    ? run('git', ['-C', mirror, 'fetch', '--prune', '--quiet', 'origin'], {})
    : run('git', ['clone', '--mirror', '--quiet', origin.stdout.trim(), mirror], {})
  if (!succeeded(copied)) throw new Error('a cópia do GitHub falhou')
  for (const commit of replacedCommits({ root, run })) {
    const old = run('git', ['-C', mirror, 'fetch', '--quiet', 'origin', `${commit}:refs/old/${commit}`], {})
    if (!succeeded(old)) throw new Error('um commit substituído não veio do GitHub')
  }
  return mirror
}

// GitHub still serves the commits that a forced push took out of a pull request.
function replacedCommits({ root, run }) {
  return pullRequestNodes({ root, run, query: FORCED_PUSHES_QUERY })
    .flatMap(({ timelineItems }) => complete(timelineItems).map(({ beforeCommit }) => beforeCommit?.oid))
    .filter(Boolean)
}

function gitleaksRun({ mode, source, out, reportName, run }) {
  const args = [
    'run', '--rm',
    '-v', `${source}:/data:ro`,
    '-v', `${out}:/out`,
    GITLEAKS_IMAGE,
    mode, '/data',
    '--redact',
    '--report-format', 'json',
    '--report-path', `/out/${reportName}`,
    '--exit-code', '0',
  ]
  const result = run('docker', args, {})
  if (!succeeded(result)) throw new Error('gitleaks falhou')
  const reportPath = join(out, reportName)
  if (!existsSync(reportPath)) throw new Error('gitleaks falhou')
  const text = readFileSync(reportPath, 'utf8').trim()
  if (!text) return []
  try {
    const report = JSON.parse(text)
    return Array.isArray(report) ? report : []
  } catch {
    throw new Error('gitleaks falhou')
  }
}

function scanHistoryKeys({ mirror, out, result, run }) {
  const report = gitleaksRun({ mode: 'git', source: mirror, out, reportName: 'gitleaks-history.json', run })
  const seen = new Set()
  for (const item of report) {
    const kind = keyKind(item)
    const key = `${item.Commit}|${item.File}|${kind}|${item.StartLine}`
    if (seen.has(key)) continue
    seen.add(key)
    result.sections.history.findings.push({
      section: 'history',
      commit: item.Commit,
      file: item.File,
      line: item.StartLine,
      kind,
    })
  }
}

function scanSavedFilesKeys({ out, result, run }) {
  const extracted = join(out, 'extracted')
  mkdirSync(extracted, { recursive: true })
  const report = gitleaksRun({ mode: 'dir', source: extracted, out, reportName: 'gitleaks-artifacts.json', run })
  const seen = new Set()
  for (const item of report) {
    const file = String(item.File ?? '').replaceAll('\\', '/').replace(/^\/?data\//, '')
    const kind = keyKind(item)
    const key = `${file}|${kind}|${item.StartLine}`
    if (seen.has(key)) continue
    seen.add(key)
    const place = savedFilePlace(file)
    result.sections[place.section].findings.push({ ...place, line: item.StartLine, kind })
  }
}

const pullRequestsQuery = (fields) => `query($owner: String!, $name: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: 100, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes { number ${fields} }
    }
  }
}`
const REVIEWS_QUERY = pullRequestsQuery('reviews(first: 100) { pageInfo { hasNextPage } nodes { body } }')
const FORCED_PUSHES_QUERY = pullRequestsQuery(
  'timelineItems(first: 100, itemTypes: HEAD_REF_FORCE_PUSHED_EVENT) { pageInfo { hasNextPage } nodes { ... on HeadRefForcePushedEvent { beforeCommit { oid } } } }',
)

function pullRequestNodes({ root, run, query }) {
  const [owner, name] = repository(root, run).split('/')
  const answer = run('gh', ['api', 'graphql', '--paginate', '--slurp', '-f', `query=${query}`, '-f', `owner=${owner}`, '-f', `name=${name}`], {})
  if (!succeeded(answer)) throw new Error('gh falhou')
  return JSON.parse(answer.stdout).flatMap((page) => page.data.repository.pullRequests.nodes)
}

// `totalCount` of a filtered timeline counts every event, so it says nothing here.
function complete({ pageInfo, nodes }) {
  if (pageInfo.hasNextPage) throw new Error('um pull request tem mais de 100 entradas')
  return nodes
}

function ghPages({ path, run }) {
  const result = run('gh', ['api', '--paginate', '--slurp', path], {})
  if (!succeeded(result)) throw new Error('gh falhou')
  try {
    const data = JSON.parse(result.stdout)
    return Array.isArray(data) ? data : []
  } catch {
    throw new Error('gh falhou')
  }
}

function repository(root, run) {
  if (process.env.GITHUB_REPOSITORY) return process.env.GITHUB_REPOSITORY
  const result = run('git', ['remote', 'get-url', 'origin'], { cwd: root })
  if (!succeeded(result)) throw new Error('repositório GitHub desconhecido')
  return result.stdout.trim().replace(/^.*github\.com[:/]/, '').replace(/\.git$/, '')
}

async function downloadZip({ path, file }) {
  mkdirSync(dirname(file), { recursive: true })
  const child = spawn('gh', ['api', path], { stdio: ['ignore', 'pipe', 'pipe'] })
  let stderr = ''
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', (chunk) => { stderr += chunk })
  const exit = new Promise((resolveExit) => {
    child.on('error', () => resolveExit(null))
    child.on('close', (code) => resolveExit(code))
  })
  const write = pipeline(child.stdout, createWriteStream(file)).catch(() => {})
  const [code] = await Promise.all([exit, write])
  if (code === 0) return { ok: true }
  rmSync(file, { force: true })
  return { ok: false, expired: /HTTP (404|410)\b/.test(stderr) }
}

function extractZip({ zip, folder, run }) {
  if (existsSync(folder)) return
  mkdirSync(folder, { recursive: true })
  const windows = process.platform === 'win32'
  const result = windows
    ? run(WINDOWS_TAR, ['-xf', zip, '-C', folder], {})
    : run('unzip', ['-q', zip, '-d', folder], {})
  if (!succeeded(result)) {
    rmSync(folder, { recursive: true, force: true })
    throw new Error('extracção falhou')
  }
}

async function pool(items, limit, worker) {
  let next = 0
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (next < items.length) {
      const index = next
      next += 1
      await worker(items[index], index)
    }
  })
  await Promise.all(runners)
}

function filesUnder(folder) {
  if (!existsSync(folder)) return []
  const files = []
  for (const entry of readdirSync(folder, { withFileTypes: true })) {
    const full = join(folder, entry.name)
    if (entry.isDirectory()) files.push(...filesUnder(full))
    else if (entry.isFile()) files.push(full)
  }
  return files
}

function savedFilePlace(path) {
  const [folder, id, ...inner] = path.split('/')
  if (folder === 'logs') return { section: 'ciLogs', run: id, file: inner.join('/') }
  return { section: 'ciArtifacts', artifact: id, file: inner.join('/') }
}

function scanExtracted({ out, values, words, result }) {
  const extracted = join(out, 'extracted')
  for (const file of filesUnder(extracted)) {
    const place = savedFilePlace(relative(extracted, file).replaceAll('\\', '/'))
    const buffer = readFileSync(file)
    const binary = buffer.indexOf(0) !== -1
    const founds = findText(binary ? place.file : `${place.file}\n${buffer.toString('utf8')}`, { values, words })
    if (binary && !HARMLESS_BINARY.test(file)) founds.push({ kind: UNREAD_BINARY })
    for (const found of founds) result.sections[place.section].findings.push({ ...place, ...found })
  }
}

// A repeated run keeps the log of each attempt.
export function runLogs(runs) {
  return runs.flatMap(({ id, run_attempt: attempts = 1 }) => (
    Array.from({ length: attempts }, (_, index) => ({ id: `${id}-${index + 1}`, path: `${id}/attempts/${index + 1}/logs` }))
  ))
}

async function collectCi({ root, out, options, values, words, result, run, download }) {
  const repo = repository(root, run)
  const runs = []
  try {
    const pages = ghPages({ path: `repos/${repo}/actions/runs?per_page=100`, run })
    for (const page of pages) runs.push(...(page.workflow_runs ?? []))
  } catch {
    setError(result, 'ciLogs', 'gh falhou')
  }
  if (options.maxRuns !== null && options.maxRuns < runs.length) {
    setError(result, 'ciLogs', `só ${options.maxRuns} de ${runs.length} execuções`)
  }
  if (runs.some(({ status }) => status !== 'completed')) setError(result, 'ciLogs', 'há execuções por acabar')
  const selected = runLogs(options.maxRuns === null ? runs : runs.slice(0, options.maxRuns))
  const runResults = new Array(selected.length)
  await pool(selected, PARALLEL_DOWNLOADS, async (item, index) => {
    const zip = join(out, 'logs', `${item.id}.zip`)
    const folder = join(out, 'extracted', 'logs', String(item.id))
    let expired = false
    try {
      if (!existsSync(zip)) {
        const answer = await download({ path: `repos/${repo}/actions/runs/${item.path}`, file: zip })
        if (!answer.ok) {
          if (answer.expired) expired = true
          else throw new Error('gh falhou')
        }
      }
      if (!expired) extractZip({ zip, folder, run })
      runResults[index] = { expired }
    } catch (error) {
      runResults[index] = { error: error.message }
    }
  })
  for (const item of runResults) {
    if (item?.expired) result.expired += 1
    if (item?.error) setError(result, 'ciLogs', item.error)
  }

  const artifacts = []
  try {
    const pages = ghPages({ path: `repos/${repo}/actions/artifacts?per_page=100`, run })
    for (const page of pages) artifacts.push(...(page.artifacts ?? []))
  } catch {
    setError(result, 'ciArtifacts', 'gh falhou')
  }
  const active = artifacts.filter((item) => !item.expired)
  const artifactResults = new Array(active.length)
  await pool(active, PARALLEL_DOWNLOADS, async (item, index) => {
    const zip = join(out, 'artifacts', `${item.id}.zip`)
    const folder = join(out, 'extracted', 'artifacts', String(item.id))
    try {
      if (!existsSync(zip)) {
        const answer = await download({ path: `repos/${repo}/actions/artifacts/${item.id}/zip`, file: zip })
        if (!answer.ok) throw new Error('gh falhou')
      }
      extractZip({ zip, folder, run })
      artifactResults[index] = {}
    } catch (error) {
      artifactResults[index] = { error: error.message }
    }
  })
  for (const item of artifactResults) {
    if (item?.error) setError(result, 'ciArtifacts', item.error)
  }
  scanExtracted({ out, values, words, result })
}

function collectGitHubText({ root, values, words, result, run }) {
  const repo = repository(root, run)
  const seen = new Set()
  const add = (where, text) => {
    if (!text) return
    for (const found of findText(String(text), { values, words })) {
      const key = `${where}|${found.kind}|${found.index}`
      if (seen.has(key)) continue
      seen.add(key)
      result.sections.pullRequests.findings.push({
        section: 'pullRequests',
        where,
        kind: found.kind,
        index: found.index,
      })
    }
  }
  const issues = ghPages({ path: `repos/${repo}/issues?state=all&per_page=100`, run })
  for (const page of issues) {
    for (const issue of Array.isArray(page) ? page : []) {
      add(`#${issue.number}`, issue.title)
      add(`#${issue.number}`, issue.body)
    }
  }
  const issueComments = ghPages({ path: `repos/${repo}/issues/comments?per_page=100`, run })
  for (const page of issueComments) {
    for (const comment of Array.isArray(page) ? page : []) {
      const number = String(comment.issue_url ?? '').split('/').pop()
      add(number ? `#${number} comentário ${comment.id}` : `comentário ${comment.id}`, comment.body)
    }
  }
  const reviewComments = ghPages({ path: `repos/${repo}/pulls/comments?per_page=100`, run })
  for (const page of reviewComments) {
    for (const comment of Array.isArray(page) ? page : []) {
      const match = /\/pulls\/(\d+)$/.exec(String(comment.pull_request_url ?? ''))
      const where = match ? `PR #${match[1]} comentário ${comment.id}` : `comentário ${comment.id}`
      add(where, comment.body)
    }
  }
  for (const { number, reviews } of pullRequestNodes({ root, run, query: REVIEWS_QUERY })) {
    for (const { body } of complete(reviews)) add(`PR #${number} revisão`, body)
  }
}

// The name of a file can hold the private word itself.
export function hidePrivatePaths(result, { values, words }) {
  for (const { findings } of Object.values(result.sections)) {
    for (const finding of findings) {
      if (finding.file && findText(finding.file, { values, words }).length) finding.file = '[nome escondido]'
    }
  }
}

// Without these lists, nobody looked for the school data or for the secrets in use.
export function requireLists(result, { values, words }) {
  for (const key of ['history', 'ciLogs', 'ciArtifacts', 'pullRequests']) {
    if (!words.length) setError(result, key, 'falta a lista de palavras privadas (--private-words)')
    if (!values.length) setError(result, key, 'faltam os segredos em uso (--env-file)')
  }
}

export async function main(argv, { run = runSync, download = downloadZip } = {}) {
  const options = parseArgs(argv)
  const out = resolve(options.out)
  mkdirSync(out, { recursive: true })
  const values = options.envFiles.flatMap((file) => knownValues(readFileSync(file, 'utf8')))
    .filter(({ value }, index, all) => all.findIndex((other) => other.value === value) === index)
  const words = options.privateWords ? privateWords(readFileSync(options.privateWords, 'utf8')) : []
  const result = emptyResult()
  const missing = missingTools({ run })
  const check = (sections, tool, work) => attempt(result, sections, tool, work)
  requireLists(result, { values, words })
  await check(['history'], null, async () => {
    const mirror = mirrorOf({ root: ROOT, out, run })
    await streamGitHistory({ mirror, values, words, result })
    await check(['history'], missing.docker, () => scanHistoryKeys({ mirror, out, result, run }))
  })
  await check(['ciLogs', 'ciArtifacts'], missing.gh, () => collectCi({ root: ROOT, out, options, values, words, result, run, download }))
  await check(['ciLogs', 'ciArtifacts'], missing.docker, () => scanSavedFilesKeys({ out, result, run }))
  await check(['pullRequests'], missing.gh, () => collectGitHubText({ root: ROOT, values, words, result, run }))
  await check(['workflows'], null, () => {
    const folder = join(ROOT, '.github', 'workflows')
    const files = readdirSync(folder).filter((name) => /\.ya?ml$/.test(name)).sort()
      .map((name) => ({ path: `.github/workflows/${name}`, text: readFileSync(join(folder, name), 'utf8') }))
    for (const risk of workflowRisks(files)) result.sections.workflows.findings.push({ file: risk.path, kind: risk.kind })
  })

  hidePrivatePaths(result, { values, words })
  const text = summary(result)
  writeFileSync(join(out, 'resultado.txt'), text)
  console.log(text)
  return exitCode(result)
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.exitCode = await main(process.argv.slice(2))
  } catch (error) {
    console.error(error.message)
    process.exitCode = 2
  }
}
