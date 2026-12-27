import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const WORKFLOW = readFileSync(join(ROOT, '.github/workflows/ci.yml'), 'utf8').replaceAll('\r\n', '\n')

const jobs = Object.fromEntries(
  WORKFLOW.slice(WORKFLOW.indexOf('\njobs:\n')).split(/\n(?= {2}[a-z0-9-]+:\n)/).slice(1)
    .map((job) => [job.trim().split(':')[0], job]),
)

function condition(job) {
  const [, first, rest] = /\n {4}if: (.*)((?:\n {6}.*)*)/.exec(job)
  return `${first === '>-' ? '' : first}${rest}`.replace(/\s+/g, ' ').trim()
}

// On Windows, `bash` alone can be the one of WSL.
function bashPath() {
  if (process.platform !== 'win32') return 'bash'
  const execPath = spawnSync('git', ['--exec-path'], { encoding: 'utf8' }).stdout.trim()
  return resolve(execPath, '../../../bin/bash.exe')
}

const lines = WORKFLOW.slice(WORKFLOW.indexOf('- name: Plan the suites')).split('\n')
const start = lines.indexOf('        run: |') + 1
const length = lines.slice(start).findIndex((line) => line !== '' && !line.startsWith('          '))
const PLAN = lines.slice(start, start + length).map((line) => line.slice(10)).join('\n')

// Runs the real plan step with a false `gh`, `git` and `node`.
function plan(env) {
  const folder = mkdtempSync(join(tmpdir(), 'cronos-ci-plan-'))
  const posix = folder.replaceAll('\\', '/')
  const fakes = `
    git() { :; }
    gh() { [ -n "$WEEKLY" ] && echo "$WEEKLY"; }
    node() {
      case "$1" in
        scripts/ci-minutes.mjs) echo "throttle=$BRAKE" >> "$GITHUB_OUTPUT" ;;
        scripts/test-plan.mjs) echo "weekly-green=\${*: -1}" >> "$GITHUB_OUTPUT" ;;
      esac
    }
  `
  try {
    const result = spawnSync(bashPath(), ['-c', `${fakes}\n${PLAN}`], {
      encoding: 'utf8',
      env: {
        ...process.env, REPO: 'a/b', SHA: 'abc', PR_BASE: 'base', SUITE: '', FORCE: '', PR_AUTHOR: 'owner', PR_BRANCH: 'feat/x',
        WEEKLY: '', BRAKE: 'false', GITHUB_OUTPUT: `${posix}/output`, GITHUB_STEP_SUMMARY: `${posix}/summary`, ...env,
      },
    })
    const output = result.status === 0 ? readFileSync(join(folder, 'output'), 'utf8') : ''
    return { status: result.status, ...Object.fromEntries(output.trim().split('\n').map((line) => line.split('='))) }
  } finally {
    rmSync(folder, { recursive: true, force: true })
  }
}

const daysAgo = (days) => new Date(Date.now() - days * 86_400_000).toISOString().replace(/\.\d+Z$/, 'Z')

test('each planned job runs when the plan asks for it, also after a red frontend check', () => {
  assert.deepEqual(Object.fromEntries(Object.entries(jobs).map(([name, job]) => [name, condition(job)])), {
    frontend: "github.event_name != 'pull_request' || !github.event.pull_request.draft",
    backend: "${{ !cancelled() && needs.frontend.outputs.backend == 'true' }}",
    'e2e-browser': "!cancelled() && needs.frontend.outputs.browser == 'true' && github.actor != 'dependabot[bot]' && "
      + "(github.event_name != 'pull_request' || github.event.pull_request.head.repo.full_name == github.repository)",
    'e2e-runtime': "${{ !cancelled() && needs.frontend.outputs.runtime == 'true' }}",
    'full-backend': "${{ !cancelled() && needs.frontend.outputs.full_corpus == 'true' }}",
    'full-frontend': "${{ !cancelled() && needs.frontend.outputs.full_corpus == 'true' }}",
    'slow-solver': "${{ !cancelled() && needs.frontend.outputs.slow_solver == 'true' }}",
  })
  const outputs = [...jobs.frontend.matchAll(/^ {6}(\w+): \$\{\{ steps\.plan\.outputs\.(\w+) \}\}$/gm)]
  assert.deepEqual(outputs.map(([, name]) => name),
    ['backend', 'runtime', 'browser', 'browser_specs', 'full_corpus', 'capacity', 'slow_solver'])
  for (const [, name, source] of outputs) assert.equal(name, source)
})

test('only a recent green weekly run lets a pull request leave suites out', () => {
  assert.equal(plan({ WEEKLY: `success ${daysAgo(6)}` })['weekly-green'], 'true')
  assert.equal(plan({ WEEKLY: `failure ${daysAgo(1)}` })['weekly-green'], 'false')
  assert.equal(plan({ WEEKLY: `success ${daysAgo(10)}` })['weekly-green'], 'false')
  assert.equal(plan({ WEEKLY: 'null null' })['weekly-green'], 'false')
  assert.equal(plan({ WEEKLY: '' })['weekly-green'], 'false')
})

test('the brake stops ordinary Dependabot updates, never a security correction', () => {
  const bot = { PR_AUTHOR: 'dependabot[bot]', BRAKE: 'true' }
  assert.equal(plan({ ...bot, PR_BRANCH: 'dependabot/npm_and_yarn/frontend/react-19' }).status, 1)
  assert.equal(plan({ ...bot, PR_BRANCH: 'dependabot/npm_and_yarn/frontend/npm-security-1a2b' }).status, 0)
  assert.equal(plan({ ...bot, BRAKE: 'false', PR_BRANCH: 'dependabot/npm_and_yarn/frontend/react-19' }).status, 0)
  assert.equal(plan({ BRAKE: 'true' }).status, 0)
})

test('the weekly run is complete, and with the brake keeps only the browser', () => {
  const suites = ({ browser, full_corpus: corpus, slow_solver: solver }) => [browser, corpus, solver]
  assert.deepEqual(suites(plan({ SUITE: 'weekly' })), ['true', 'true', 'true'])
  assert.deepEqual(suites(plan({ SUITE: 'weekly', BRAKE: 'true' })), ['true', 'false', 'false'])
  assert.deepEqual(suites(plan({ SUITE: 'weekly', WEEKLY: 'abc' })), ['false', 'false', 'false'])
  assert.deepEqual(suites(plan({ SUITE: 'weekly', WEEKLY: 'abc', FORCE: 'true' })), ['true', 'true', 'true'])
})
