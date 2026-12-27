import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import test from 'node:test'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { spawnSync } from 'node:child_process'
import {
  acquireWarmStack,
  ARTIFACTS,
  backendFastArgs,
  backendTestPaths,
  backendWorkerCount,
  changedE2eArgs,
  childSpec,
  cleanupOwnedResources,
  compactPytestArgs,
  containerEnvironment,
  criticalEnvironment,
  criticalNeedsStack,
  compactRunOptions,
  composeDownEnv,
  computeAppSourceHash,
  criticalPytestArgs,
  displayArgs,
  e2eClerkExecEnvArgs,
  e2eRunArgs,
  e2eStackTargetIdentity,
  FAST_BACKEND_WORKERS,
  findInstalledChromium,
  formatCompactOutput,
  frontendFastArgs,
  frontendJunitEnv,
  frontendSetupNpmArgs,
  fullUnitPytestArgs,
  hasAllRequiredServices,
  integrationRunsContracts,
  isOwnedResource,
  isWarmTestProject,
  loadE2eEnvFile,
  orphanWarmNetworks,
  parseArgs,
  parseCriticalManifest,
  preservePrimaryFailure,
  ROOT,
  resolveE2eBaseUrl,
  runtimeProofFailures,
  spawnProcess,
  staleWarmProjects,
  summarizeJunit,
  usesWarmE2eStack,
  usesWarmStack,
  validateDatabaseTargets,
  WARM_E2E_PROJECT_PREFIX,
  warmE2eDbResetStatements,
  warmStackIdentity,
  composeContainerListArgs,
} from './test.mjs'
import { redactSecrets, sanitizeDirectory } from './sanitize-test-artifacts.mjs'
import { classifyPath, collectFiles, countNonBlankLines, measureFiles } from './loc-report.mjs'

test('cleanup never lists a container started with docker run', () => {
  // The test image carries the project label of the stack that built it.
  const onlyCompose = 'label=com.docker.compose.project.working_dir'
  assert.deepEqual(composeContainerListArgs('{{.ID}}'), [
    'ps', '--all', '--filter', onlyCompose, '--format', '{{.ID}}',
  ])
  assert.deepEqual(composeContainerListArgs('{{.ID}}', 'cronos-e2e-warm-0123456789ab'), [
    'ps', '--all', '--filter', onlyCompose,
    '--filter', 'label=com.docker.compose.project=cronos-e2e-warm-0123456789ab', '--format', '{{.ID}}',
  ])
})

test('the isolated E2E frontend uses the Clerk test browser policy', () => {
  const compose = readFileSync(join(ROOT, 'docker-compose.test.yml'), 'utf8')
  assert.match(compose, /frontend:\s+build:\s+context: \.\/frontend\s+target: ci/)
})

test('the CI E2E backend ships the administrative database URL the joint seed needs', () => {
  // The joint-history seed opens its own connection to read the RLS-forced
  // organization row, so the CI backend must expose the migrator URL the way
  // the isolated test stack already does. Without it the seed falls back to the
  // RLS-bound app URL and cannot find the organization.
  const compose = readFileSync(join(ROOT, 'docker-compose.ci.yml'), 'utf8')
  const backendService = compose.slice(compose.indexOf('\n  backend:'), compose.indexOf('\n  worker:'))
  assert.match(backendService, /MIGRATION_DATABASE_URL:\s+postgresql\+psycopg2:\/\/cronos_migrator:/)
})

test('parses forwarded runner arguments without rebuilding a shell command', () => {
  const parsed = parseArgs(['fast', '--scope', 'backend', '--', 'tests/unit/test name.py', '-q'])
  assert.equal(parsed.scope, 'backend')
  assert.deepEqual(parsed.forwarded, ['tests/unit/test name.py', '-q'])
})

test('rejects invalid arguments with usage code information', () => {
  assert.throws(() => parseArgs(['fast', '--scope', 'backend', '--scope', 'frontend']), /Only one --scope/)
  assert.throws(() => parseArgs(['e2e', '--project', 'unknown']), /Invalid E2E project/)
  assert.throws(() => parseArgs(['benchmark', '--profile', 'integration', '--scope', 'all']), /only valid for benchmark/)
  assert.equal(parseArgs(['benchmark', '--profile', 'fast', '--scope', 'frontend']).scope, 'frontend')
})

test('e2e --changed selects the browser specs of the local changes', () => {
  assert.equal(parseArgs(['e2e', '--changed']).changed, true)
  assert.equal(parseArgs(['e2e']).changed, false)
  assert.throws(() => parseArgs(['fast', '--scope', 'all', '--changed']), /--changed is only valid for e2e/)
  assert.throws(() => parseArgs(['e2e', '--changed', '--project', 'app']), /--changed replaces --project/)
  assert.deepEqual(changedE2eArgs(['frontend/src/pages/Timesheets.jsx']), [
    'e2e/operations/absence-period.spec.js',
    'e2e/operations/planned-credit.spec.js',
    'e2e/operations/weekly-operations.spec.js',
    'e2e/smoke/real-stack.spec.js',
  ])
  assert.deepEqual(changedE2eArgs(['frontend/src/apiClient.js']), [])
  assert.equal(changedE2eArgs(['documentation/x.md']), null)
})

test('keeps capacity as an explicit E2E gate', () => {
  assert.equal(parseArgs(['capacity']).command, 'capacity')
  assert.equal(parseArgs(['capacity-smoke']).command, 'capacity-smoke')
  assert.equal(parseArgs(['e2e', '--project', 'capacity']).project, 'capacity')
})

test('selects the isolated and readonly projects and retires the faults alias', () => {
  assert.equal(parseArgs(['e2e', '--project', 'isolated']).project, 'isolated')
  assert.equal(parseArgs(['e2e', '--project', 'readonly']).project, 'readonly')
  assert.throws(() => parseArgs(['e2e', '--project', 'faults']), /Invalid E2E project/)
})

test('the fast backend run skips the slow solver test and parallelizes unless single-file or explicit -n', () => {
  assert.equal(FAST_BACKEND_WORKERS, 4)
  assert.deepEqual(backendFastArgs(), ['-m', 'not slow_solver', '-n', '4', '--dist=worksteal'])
  assert.deepEqual(backendFastArgs(['-k', 'timesheet']), [
    '-m', 'not slow_solver', '-k', 'timesheet', '-n', '4', '--dist=worksteal',
  ])
  assert.deepEqual(backendFastArgs(['tests/unit/test_rooms.py']), [
    '-m', 'not slow_solver', 'tests/unit/test_rooms.py', '-n', '0',
  ])
  assert.deepEqual(backendFastArgs(['tests/unit/test_rooms.py::test_create_room']), [
    '-m', 'not slow_solver', 'tests/unit/test_rooms.py::test_create_room', '-n', '0',
  ])
  assert.deepEqual(backendFastArgs(['tests/unit/test_a.py', 'tests/unit/test_b.py']), [
    '-m', 'not slow_solver', 'tests/unit/test_a.py', 'tests/unit/test_b.py', '-n', '4', '--dist=worksteal',
  ])
  assert.deepEqual(backendFastArgs(['-n', '2']), ['-m', 'not slow_solver', '-n', '2'])
  assert.deepEqual(backendFastArgs(['-n4']), ['-m', 'not slow_solver', '-n4'])
  assert.deepEqual(backendFastArgs(['-n0']), ['-m', 'not slow_solver', '-n0'])
  assert.deepEqual(backendFastArgs(['--numprocesses', '2']), ['-m', 'not slow_solver', '--numprocesses', '2'])
  assert.deepEqual(backendFastArgs(['--numprocesses=3']), ['-m', 'not slow_solver', '--numprocesses=3'])
  // The full corpus also leaves the long CP-SAT proofs to the weekly slow-solver job.
  assert.deepEqual(fullUnitPytestArgs('unit.xml').slice(-8, -2), [
    '-m', 'not slow_solver', '-n', '4', '--dist=worksteal', '--disable-socket',
  ])
  assert.deepEqual(backendFastArgs(['-m', 'slow_solver']), ['-m', 'slow_solver', '-n', '4', '--dist=worksteal'])
  assert.equal(backendWorkerCount(['-n', '4']), 4)
  assert.equal(backendWorkerCount(['-n', '0']), 1)
  assert.equal(backendWorkerCount(['--numprocesses=3']), 3)
  assert.equal(backendWorkerCount(['-k', 'x']), 1)
})

test('a filtered integration run skips the infrastructure contracts', () => {
  assert.equal(integrationRunsContracts([]), true)
  assert.equal(integrationRunsContracts(['-k', 'occurrences']), false)
})

test('a backend run collects only the test path that comes first', () => {
  for (const suite of ['unit', 'integration']) {
    const wholeSuite = [join(ROOT, 'backend', 'tests', suite)]
    assert.deepEqual(backendTestPaths(suite), wholeSuite)
    assert.deepEqual(backendTestPaths(suite, ['-k', 'rooms']), wholeSuite)
    assert.deepEqual(backendTestPaths(suite, ['--deselect', `tests/${suite}/test_rooms.py`]), wholeSuite)
    assert.deepEqual(backendTestPaths(suite, [`tests/${suite}/test_rooms.py`]), [])
  }
})

test('only a filtered run inside Docker reuses the warm test stack', () => {
  const artifactDir = join(ARTIFACTS, 'run')
  assert.equal(usesWarmStack(['-k', 'rooms'], artifactDir, true), true)
  assert.equal(usesWarmStack([], artifactDir, true), false)
  assert.equal(usesWarmStack(['-k', 'rooms'], artifactDir, false), false)
  assert.equal(usesWarmStack(['-k', 'rooms'], join(tmpdir(), 'elsewhere'), true), false)
})

test('a local critical run owns a stack, and external database URLs always win', () => {
  assert.equal(criticalNeedsStack({}, true), true)
  assert.equal(criticalNeedsStack({}, false), false)
  for (const key of ['DATABASE_URL', 'TEST_DATABASE_URL', 'MIGRATION_DATABASE_URL']) {
    assert.equal(criticalNeedsStack({ [key]: 'postgresql://ci' }, true), false, key)
  }
})

test('a critical run on a stack uses its services and one coverage file per group', () => {
  const stack = { env: { DATABASE_URL: 'postgresql://stack/db', REDIS_URL: 'redis://stack' } }
  const env = criticalEnvironment({ RATELIMIT_ENABLED: 'false' }, stack)
  assert.equal(env.DATABASE_URL, 'postgresql://stack/db')
  assert.equal(env.REDIS_URL, 'redis://stack')
  assert.equal(env.RATELIMIT_ENABLED, 'false')

  const context = { artifactDir: join(ARTIFACTS, 'run') }
  const coverageFile = join(ROOT, 'backend', '.coverage.unit')
  const withCoverage = containerEnvironment({ ...env, COVERAGE_FILE: coverageFile }, context, null)
  assert.equal(withCoverage.COVERAGE_FILE, '/workspace/backend/.coverage.unit')
  assert.equal('COVERAGE_FILE' in containerEnvironment(env, context, null), false)
})

test('each worktree owns one warm stack with stable credentials', () => {
  const one = warmStackIdentity('/work/one')
  assert.deepEqual(warmStackIdentity('/work/one'), one)
  assert.match(one.project, /^cronos-test-warm-[0-9a-f]{12}$/)
  assert.notEqual(warmStackIdentity('/work/two').project, one.project)
  assert.equal(new Set([one.postgresPassword, one.migratorPassword, one.appPassword]).size, 3)
})

test('a warm stack serves one run at a time', async () => {
  const project = `cronos-test-warm-${process.pid}`
  const release = await acquireWarmStack(project)
  assert.equal(typeof release, 'function')
  assert.equal(await acquireWarmStack(project), null)
  await release()
  const again = await acquireWarmStack(project)
  assert.equal(typeof again, 'function')
  await again()
})

test('warm stacks without a recent run or without a worktree are stale', () => {
  const hour = 60 * 60 * 1000
  const now = 10 * hour
  const lastRuns = { '/work/current': 0, '/work/recent': now - hour, '/work/idle': now - 4 * hour }
  const running = [
    { project: 'cronos-test-warm-current', root: '/work/current' },
    { project: 'cronos-test-warm-recent', root: '/work/recent' },
    { project: 'cronos-test-warm-idle', root: '/work/idle' },
    { project: 'cronos-test-warm-deleted', root: '/work/deleted' },
    { project: 'cronos-test-1234-owned', root: '/work/idle' },
  ]
  assert.deepEqual(
    staleWarmProjects(running, { current: 'cronos-test-warm-current', now, lastRunAt: (root) => lastRuns[root] ?? null }),
    ['cronos-test-warm-idle', 'cronos-test-warm-deleted'],
  )
})

test('cleanup releases a warm stack without removing it', async () => {
  let released = 0
  const project = 'cronos-test-warm-cleanup'
  const context = {
    stack: { project, started: true, ownedResourceIds: new Set([project]), release: async () => { released += 1 } },
  }
  assert.deepEqual(await cleanupOwnedResources(context), { code: 0, failures: [] })
  assert.equal(released, 1)
})

test('the warm test service runs on a container-local copy of the backend', () => {
  const compose = readFileSync(join(ROOT, 'docker-compose.test.yml'), 'utf8').replace(/\r\n/g, '\n')
  const service = compose.split(/^  (?=\S)/m).find((block) => block.startsWith('tests:'))
  assert.match(service, /profiles: \[warm\]/)
  assert.match(service, /- \.:\/workspace$/m)
  assert.match(service, /tmpfs:\n\s+- \/workspace\/backend:/)
})

test('the e2e run forwards a scenario selection to Playwright', () => {
  assert.deepEqual(parseArgs(['e2e', '--project', 'app', '--', '-g', 'imports a CSV']).forwarded, ['-g', 'imports a CSV'])
  assert.deepEqual(e2eRunArgs(undefined, []), ['run', 'test:e2e', '--'])
  assert.deepEqual(
    e2eRunArgs('app', ['-g', 'imports a CSV']),
    ['run', 'test:e2e', '--', '--project', 'app', '-g', 'imports a CSV'],
  )
  assert.throws(() => parseArgs(['capacity', '--', '-g', 'x']), /not supported by capacity/)
})

test('the fast frontend run selects every Vitest project, including dom-network data hooks', () => {
  assert.deepEqual(
    frontendFastArgs(['-t', 'getWeekSubmissionBlockers']),
    [
      'test', '--',
      '--project=node', '--project=dom', '--project=dom-network',
      '-t', 'getWeekSubmissionBlockers',
    ],
  )
})

test('each frontend runner wires its own JUnit report for truthful suite counts', () => {
  assert.deepEqual(frontendJunitEnv('vitest', 'frontend-fast.xml'), { VITEST_JUNIT_OUTPUT_FILE: 'frontend-fast.xml' })
  assert.deepEqual(frontendJunitEnv('playwright', 'e2e-all.xml'), { PLAYWRIGHT_JUNIT_OUTPUT_FILE: 'e2e-all.xml' })
  assert.deepEqual(frontendJunitEnv('vitest', null), {})
})

test('the critical manifest accepts explicit test paths and fails closed on invalid selections', () => {
  const valid = () => ({
    groups: [
      {
        name: 'unit',
        paths: [
          'tests/unit/test_scheduler_room_eligibility.py',
          'tests/unit/test_scheduler_typology_v1.py::test_forty_eight_classes_generate_a_complete_valid_schedule',
        ],
        args: ['--disable-socket'],
        workers: 4,
      },
      { name: 'db', paths: ['tests/integration/committed/test_worker_process_recovery.py'], workers: 1 },
    ],
    coverage: {
      sources: ['app/scheduler/domain/room_eligibility.py', 'app/scheduler/domain/candidate_validation.py'],
      fail_under: 80,
      includes: [
        { path: 'app/scheduler/domain/room_eligibility.py', fail_under: 100 },
        { path: 'app/scheduler/domain/candidate_validation.py', fail_under: 90 },
      ],
    },
  })

  const manifest = parseCriticalManifest(valid())
  assert.deepEqual(manifest.groups.map((group) => group.name), ['unit', 'db'])
  assert.deepEqual(manifest.groups[0].args, ['--disable-socket'])
  assert.equal(manifest.groups[0].paths[1], 'tests/unit/test_scheduler_typology_v1.py::test_forty_eight_classes_generate_a_complete_valid_schedule')
  assert.equal(manifest.groups[1].workers, 1)
  assert.equal(manifest.coverage.fail_under, 80)
  assert.deepEqual(manifest.coverage.sources, [
    'app/scheduler/domain/room_eligibility.py',
    'app/scheduler/domain/candidate_validation.py',
  ])

  assert.throws(() => parseCriticalManifest(null), /object/)
  assert.throws(() => parseCriticalManifest({ groups: [] }), /at least one group/)
  assert.throws(() => parseCriticalManifest({ ...valid(), coverage: { ...valid().coverage, sources: [] } }), /coverage.sources/)
  assert.throws(() => parseCriticalManifest({ ...valid(), coverage: { ...valid().coverage, sources: ['app/a.py', 'app/a.py'] } }), /duplicated/)
  assert.throws(
    () => parseCriticalManifest({ ...valid(), coverage: { sources: ['app/a.py'], includes: [{ path: 'app/scheduler/domain/room_eligibility.py', fail_under: 100 }] } }),
    /protected coverage gate/,
  )
  {
    const missing = valid()
    missing.coverage.includes = missing.coverage.includes.filter((entry) => !entry.path.endsWith('candidate_validation.py'))
    assert.throws(() => parseCriticalManifest(missing), /protected coverage gate/)
  }
  {
    const wrong = valid()
    wrong.coverage.includes = wrong.coverage.includes.map((entry) => (
      entry.path.endsWith('room_eligibility.py') ? { ...entry, fail_under: 99 } : entry
    ))
    assert.throws(() => parseCriticalManifest(wrong), /protected coverage gate/)
  }
  {
    const duplicate = valid()
    duplicate.groups = [{ name: 'unit', paths: ['tests/unit/a.py'] }, { name: 'unit', paths: ['tests/unit/b.py'] }]
    assert.throws(() => parseCriticalManifest(duplicate), /unique/)
  }
  assert.throws(() => parseCriticalManifest({ ...valid(), groups: [{ name: 'unit', paths: ['app/main.py'] }] }), /outside tests/)
  assert.throws(() => parseCriticalManifest({ ...valid(), groups: [{ name: 'Unit', paths: ['tests/unit/a.py'] }] }), /name/)

  assert.equal(parseArgs(['critical']).scope, 'backend')
  assert.equal(parseArgs(['critical', '--scope', 'backend']).command, 'critical')
  assert.throws(() => parseArgs(['critical', '--scope', 'all']), /backend/)
  assert.throws(() => parseArgs(['critical', '--scope', 'frontend']), /backend/)
})

test('the runtime proof guard fails closed on missing, skipped or wrong proof cases', () => {
  const required = [
    'test_an_owned_worker_never_duplicates_delivery_of_a_queued_job',
    'test_an_owned_worker_process_loss_is_recovered_by_a_real_supervisor',
    'test_forty_eight_classes_generate_a_complete_valid_schedule',
  ]
  const passed = `<testsuite tests="3">${
    required.map((name) => `<testcase classname="x" name="${name}" />`).join('')
  }</testsuite>`
  assert.deepEqual(runtimeProofFailures(passed, { minCollected: 3, required }), [])
  assert.ok(runtimeProofFailures('', { minCollected: 3, required }).includes('no test cases'))

  const skipped = `<testsuite tests="3">${
    required.map((name, index) => `<testcase classname="x" name="${name}">${index === 0 ? '<skipped />' : ''}</testcase>`).join('')
  }</testsuite>`
  assert.ok(runtimeProofFailures(skipped, { minCollected: 3, required }).some((failure) => /skipped/.test(failure)))

  const wrong = `<testsuite tests="3"><testcase classname="x" name="test_other" /></testsuite>`
  assert.ok(runtimeProofFailures(wrong, { minCollected: 3, required }).some((failure) => /missing case/.test(failure)))
  assert.ok(runtimeProofFailures(wrong, { minCollected: 3, required }).some((failure) => /collected 1 < 3/.test(failure)))
})

test('critical pytest arguments keep every manifest path as a separate native argument', () => {
  assert.deepEqual(
    criticalPytestArgs({ name: 'unit', paths: ['tests/unit/a.py', 'tests/unit/b.py'], args: ['--disable-socket'] }, 'report.xml'),
    ['tests/unit/a.py', 'tests/unit/b.py', '--disable-socket', '--junitxml=report.xml'],
  )
})

test('root CI runs on ready pull requests, by hand and from the weekly workflow', () => {
  const lines = readFileSync(join(ROOT, '.github/workflows/ci.yml'), 'utf8').split(/\r?\n/)
  const start = lines.indexOf('on:')
  assert.notEqual(start, -1, 'ci.yml must declare an on: trigger block')
  const end = lines.findIndex((line, index) => index > start && line !== '' && !/^\s/.test(line))
  const triggers = lines.slice(start + 1, end).filter((line) => !/^\s*#/.test(line)).join('\n').trimEnd()
  assert.equal(triggers, [
    '  pull_request:', '    types: [opened, synchronize, reopened, ready_for_review]',
    '  workflow_dispatch:',
    '  workflow_call:', '    inputs:', '      suite:', '        type: string', '        required: true',
    '      force:', '        type: boolean', '        default: false',
  ].join('\n'))
  // Only the job with the plan starts by itself. A draft skips it, and every suite needs it.
  const jobs = lines.slice(lines.indexOf('jobs:')).join('\n').split(/\n(?= {2}[a-z0-9-]+:\n)/).slice(1)
  const starters = jobs.filter((job) => !job.includes('\n    needs: frontend\n'))
  assert.deepEqual(starters.map((job) => job.trim().split(':')[0]), ['frontend'])
  assert.ok(lines.includes("    if: github.event_name != 'pull_request' || !github.event.pull_request.draft"))
})

test('the complete run is weekly, and the monthly updates of Dependabot are grouped', () => {
  const weekly = readFileSync(join(ROOT, '.github/workflows/weekly.yml'), 'utf8')
  assert.equal(weekly.match(/- cron:/g).length, 1)
  assert.match(weekly, /cron: "\d+ \d+ \* \* \d"/)
  const updates = readFileSync(join(ROOT, '.github/dependabot.yml'), 'utf8').split('- package-ecosystem: ').slice(1)
  for (const update of updates) {
    assert.match(update, /interval: monthly/)
    assert.match(update, /rebase-strategy: disabled/)
    // CI recognises a security group by its name.
    if (/^(npm|pip|github-actions)/.test(update)) assert.match(update, /-security:\s+applies-to: security-updates/)
  }
})

test('the e2e-browser job prepares a disposable own Clerk organization and passes its id to the browser', () => {
  const lines = readFileSync(join(ROOT, '.github/workflows/ci.yml'), 'utf8').split(/\r?\n/)
  const start = lines.indexOf('  e2e-browser:')
  assert.notEqual(start, -1, 'the e2e-browser job must exist')
  const end = lines.findIndex((line, index) => index > start && /^  [a-z0-9-]+:$/.test(line))
  const job = lines.slice(start, end === -1 ? lines.length : end).join('\n')

  // Each run must own a disposable organization instead of adopting a shared
  // one that another run can delete mid-flight: create a fresh org even though
  // the reserved admin already belongs to organizations.
  assert.match(job, /^\s+E2E_CLERK_AUTO_PROVISION: "true"$/m)
  assert.match(job, /^\s+E2E_CLERK_CREATE_ORGANIZATION: "true"$/m)
  assert.doesNotMatch(job, /E2E_CLERK_CREATE_ORGANIZATION: "false"/)

  // The prepared organization id flows into the browser run.
  assert.match(
    job,
    /E2E_CLERK_ORG_ID: \$\{\{ steps\.prepare-e2e-clerk-state\.outputs\.clerk_org_id \}\}/,
  )

  // Cleanup removes only the organization this run prepared.
  assert.match(job, /E2E_CLERK_DELETE_ORG=true/)
})

test('browser runs of different branches neither wait for nor cancel each other', () => {
  const workflow = readFileSync(join(ROOT, '.github/workflows/ci.yml'), 'utf8')
  // The only queue is per branch: a new push replaces the older run of the same pull request.
  assert.equal(workflow.match(/^\s*concurrency:/gm).length, 1)
  assert.match(workflow, /^ {2}group: ci-\$\{\{ github\.workflow \}\}-\$\{\{ github\.ref \}\}$/m)
})

test('the frontend fast macro stays narrow and the frontend job owns the whole-source checks', () => {
  const scripts = JSON.parse(readFileSync(join(ROOT, 'frontend/package.json'), 'utf8')).scripts
  const fast = scripts['verify:critical:fast']
  assert.ok(fast, 'verify:critical:fast must remain a developer macro')
  assert.match(fast, /npm run test:critical:coverage/, 'the critical coverage gate must stay in the fast macro')
  assert.doesNotMatch(fast, /npm run lint/, 'the full-source frontend lint is a separate step')
  assert.doesNotMatch(fast, /audit:production/, 'the production dependency audit is a separate step')
  assert.doesNotMatch(fast, /test:scripts/, 'the repository script tests are a separate step')

  const lines = readFileSync(join(ROOT, '.github/workflows/ci.yml'), 'utf8').split(/\r?\n/)
  const jobStart = lines.indexOf('  frontend:')
  assert.notEqual(jobStart, -1, 'the frontend job must exist')
  const jobEnd = lines.findIndex((line, index) => index > jobStart && /^  [a-z0-9-]+:$/.test(line))
  const job = lines.slice(jobStart, jobEnd === -1 ? lines.length : jobEnd)
  // The YAML step block that owns a run line, from its `- name:` marker to the next one.
  const stepBlock = (runLine) => {
    let start = runLine
    while (start > 0 && !/^      - /.test(job[start])) start -= 1
    let end = start + 1
    while (end < job.length && !/^      - /.test(job[end])) end += 1
    return job.slice(start, end)
  }
  const install = job.indexOf('        run: npm ci --ignore-scripts')
  const commands = ['lint', 'audit:production', 'test:scripts', 'lint:dead-code', 'lint:dead-code:production', 'build']
    .map((name) => [name, job.indexOf(`        run: npm run ${name}`)])
  for (const [name, runLine] of commands) {
    assert.ok(install !== -1 && install < runLine, `${name} runs after the frontend install`)
    const block = stepBlock(runLine)
    assert.ok(block.includes('        working-directory: frontend'), `${name} runs in the frontend directory`)
    assert.deepEqual(block.filter((line) => /^        if:/.test(line)), ["        if: steps.plan.outputs.frontend == 'true'"], `${name} depends only on the plan`)
  }
  // The job runs in every run, because it holds the plan of the others.
  assert.deepEqual(job.filter((line) => /^    if:/.test(line)), [
    "    if: github.event_name != 'pull_request' || !github.event.pull_request.draft",
  ])
  // Nothing else checks a change that has only rules of the agents.
  assert.ok(lines.includes('        run: node --test scripts/agent-rules.test.mjs'))
})

test('preserves paths and arguments containing spaces as separate child arguments', () => {
  const spec = childSpec('node', [ROOT, 'tests/with spaces/example.test.mjs'])
  assert.deepEqual(spec.args, [ROOT, 'tests/with spaces/example.test.mjs'])
})

test('redacts credentials from registered commands', () => {
  const output = displayArgs([
    'docker', 'exec', '-e', 'PGPASSWORD=secret', 'db',
    '-c', "CREATE ROLE app PASSWORD 'another-secret';",
    'postgresql+asyncpg://app:third-secret@127.0.0.1:5432/cronos_test_db',
  ])
  assert.doesNotMatch(output, /secret|another-secret|third-secret/)
  assert.match(output, /PGPASSWORD=\[redacted\]/)
  assert.match(output, /PASSWORD '\[redacted\]'/)
})

test('redacts fake secrets from text artifacts', () => {
  assert.equal(
    redactSecrets('token=fake-clerk-secret; keep this', ['fake-clerk-secret']),
    'token=[REDACTED]; keep this',
  )
  assert.equal(redactSecrets('verification code 123456', ['123456']), 'verification code [REDACTED]')
})

test('the sanitizer CLI redacts every configured CI credential from text artifacts', () => {
  const directory = mkdtempSync(join(tmpdir(), 'cronos-cli-sanitize-'))
  try {
    writeFileSync(join(directory, 'report.json'), '{"note":"sk_test_fake and whsec_fake, keep this"}\n')
    const result = spawnSync(process.execPath, [join(ROOT, 'scripts/sanitize-test-artifacts.mjs'), directory], {
      windowsHide: true, encoding: 'utf8',
      env: { ...process.env, CLERK_SECRET_KEY: 'sk_test_fake', CLERK_WEBHOOK_SECRET: 'whsec_fake' },
    })
    assert.equal(result.status, 0, result.stderr)
    assert.equal(readFileSync(join(directory, 'report.json'), 'utf8'), '{"note":"[REDACTED] and [REDACTED], keep this"}\n')
  } finally {
    rmSync(directory, { force: true, recursive: true })
  }
})

test('removes nested Playwright auth-state directories', async () => {
  const root = mkdtempSync(join(tmpdir(), 'cronos-artifact-test-'))
  try {
    const authDirectory = join(root, '.auth')
    mkdirSync(authDirectory)
    writeFileSync(join(authDirectory, 'storage.json'), '{"token":"fake"}\n')

    await sanitizeDirectory(root, [])

    assert.equal(existsSync(authDirectory), false)
  } finally {
    rmSync(root, { force: true, recursive: true })
  }
})

test('removes nested Playwright traces while preserving safe reports and screenshots', async () => {
  const root = mkdtempSync(join(tmpdir(), 'cronos-artifact-test-'))
  try {
    const nested = join(root, 'failure', 'deep')
    mkdirSync(nested, { recursive: true })
    const trace = join(nested, 'trace.zip')
    const screenshot = join(nested, 'screenshot.png')
    const junit = join(nested, 'results.xml')
    writeFileSync(trace, Buffer.from('opaque trace'))
    writeFileSync(screenshot, Buffer.from([0, 1, 2, 3]))
    writeFileSync(junit, '<testsuite tests="1" />\n')

    await sanitizeDirectory(root, [])

    assert.equal(existsSync(trace), false)
    assert.equal(existsSync(screenshot), true)
    assert.equal(readFileSync(screenshot).toString('hex'), '00010203')
    assert.equal(readFileSync(junit, 'utf8'), '<testsuite tests="1" />\n')
  } finally {
    rmSync(root, { force: true, recursive: true })
  }
})

test('removes the trace copies of the HTML report and the page that embeds its data', async () => {
  const root = mkdtempSync(join(tmpdir(), 'cronos-artifact-test-'))
  try {
    const data = join(root, 'playwright-report', 'data')
    mkdirSync(data, { recursive: true })
    const traceCopy = join(data, '215922af86140d14af09f9b5f203021a25494976.zip')
    const screenshot = join(data, '9ad79ac0ed4750cc1ed6fc15e23c9ab23c5ffc31.png')
    const report = join(root, 'playwright-report', 'index.html')
    const plainPage = join(root, 'coverage.html')
    writeFileSync(traceCopy, Buffer.from('opaque trace'))
    writeFileSync(screenshot, Buffer.from([0, 1, 2, 3]))
    writeFileSync(report, '<script>window.playwrightReportBase64 = "data:application/zip;base64,UEsDBA=="</script>')
    writeFileSync(plainPage, '<p>keep this</p>')

    await sanitizeDirectory(root, [])

    assert.equal(existsSync(traceCopy), false)
    assert.equal(existsSync(report), false)
    assert.equal(existsSync(screenshot), true)
    assert.equal(readFileSync(plainPage, 'utf8'), '<p>keep this</p>')
  } finally {
    rmSync(root, { force: true, recursive: true })
  }
})

test('redacts sign-in tickets and browser tokens that no variable holds, also from the failure notes', async () => {
  const root = mkdtempSync(join(tmpdir(), 'cronos-artifact-test-'))
  try {
    const ticket = ['eyJhbGciOiJSUzI1NiJ9', 'eyJzdCI6InNpZ25faW5fdG9rZW4ifQ', 'c2lnbmF0dXJl_-x'].join('.')
    for (const name of ['error-context.md', 'e2e-all.xml']) {
      writeFileSync(join(root, name), `goto /sign-in?__clerk_ticket=${ticket}&__clerk_db_jwt=dvb_2abcDEF345&next=1 failed`)
    }

    await sanitizeDirectory(root, [])

    for (const name of ['error-context.md', 'e2e-all.xml']) {
      assert.equal(readFileSync(join(root, name), 'utf8'), 'goto /sign-in?__clerk_ticket=[REDACTED]&__clerk_db_jwt=[REDACTED]&next=1 failed')
    }
  } finally {
    rmSync(root, { force: true, recursive: true })
  }
})

test('the sanitizer CLI leaves nothing to upload when it cannot finish', () => {
  const parent = mkdtempSync(join(tmpdir(), 'cronos-cli-sanitize-'))
  try {
    const good = join(parent, 'report')
    const broken = join(parent, 'not-a-directory')
    mkdirSync(good)
    writeFileSync(join(good, 'picture.png'), 'x')
    writeFileSync(broken, 'x')
    const result = spawnSync(process.execPath, [join(ROOT, 'scripts/sanitize-test-artifacts.mjs'), good, broken], {
      windowsHide: true, encoding: 'utf8',
    })
    assert.notEqual(result.status, 0)
    assert.equal(existsSync(good), false)
    assert.equal(existsSync(broken), false)
  } finally {
    rmSync(parent, { force: true, recursive: true })
  }
})

test('resolves the owned and external E2E stack origins explicitly', () => {
  assert.equal(resolveE2eBaseUrl({ baseUrl: 'http://localhost:5174' }), 'http://localhost:5174')
  assert.equal(resolveE2eBaseUrl({ externalStack: true }), 'http://localhost:5173')
  assert.equal(
    resolveE2eBaseUrl({ externalStack: true, baseUrl: 'https://e2e.example.test' }),
    'https://e2e.example.test',
  )
  assert.equal(resolveE2eBaseUrl(), 'http://127.0.0.1:5174')
  const compose = readFileSync(join(ROOT, 'docker-compose.test.yml'), 'utf8')
  assert.ok(compose.includes(`FRONTEND_URL: ${resolveE2eBaseUrl()}`))
  assert.ok(compose.includes(`CLERK_AUTHORIZED_PARTIES: ${resolveE2eBaseUrl()}`))
})

test('uses one E2E base URL in Playwright, setup, helpers and URL-building specs', () => {
  const consumers = [
    'frontend/playwright.config.js',
    'frontend/e2e/global.setup.js',
    'frontend/e2e/utils/clerk-helpers.js',
    'frontend/e2e/utils/fresh-founder.js',
    'frontend/e2e/auth/local-auth-redirects.spec.js',
    'frontend/e2e/auth/login-layout.spec.js',
    'frontend/e2e/auth/onboarding-create-organization.spec.js',
    'frontend/e2e/foundation/first-schedule-approval-dashboard.spec.js',
    'frontend/e2e/scheduler/generation.spec.js',
  ]

  for (const relativePath of consumers) {
    const source = readFileSync(join(ROOT, relativePath), 'utf8')
    assert.match(source, /import \{[^}]*E2E_BASE_URL[^}]*\} from /)
    assert.doesNotMatch(source, /process\.env\.BASE_URL\s*\|\|/)
  }
})

test('keeps the primary failure when cleanup also fails', () => {
  assert.equal(preservePrimaryFailure(1, 3), 1)
  assert.equal(preservePrimaryFailure(0, 3), 3)
  assert.equal(preservePrimaryFailure(7, 3), 7)
})

test('owned cleanup runs every cleaner once and labels every failed cleaner', async () => {
  const calls = []
  const healthy = await cleanupOwnedResources({}, [
    ['clerk', async () => { calls.push('clerk'); return 0 }],
    ['stack', async () => { calls.push('stack'); return 0 }],
  ])
  assert.deepEqual(calls, ['clerk', 'stack'])
  assert.deepEqual(healthy, { code: 0, failures: [] })

  const mixed = await cleanupOwnedResources({}, [
    ['clerk', async () => { calls.push('clerk'); return 3 }],
    ['stack', async () => { calls.push('stack'); return 1 }],
  ])
  assert.deepEqual(calls, ['clerk', 'stack', 'clerk', 'stack'])
  assert.equal(mixed.code, 3)
  assert.deepEqual(mixed.failures, ['clerk: failed (3)', 'stack: failed (1)'])
})

test('a throwing first cleaner never prevents stopping the owned test stack', async () => {
  const calls = []
  const result = await cleanupOwnedResources({}, [
    ['clerk', async () => { calls.push('clerk'); throw undefined }],
    ['stack', async () => { calls.push('stack'); throw new Error('raw provider payload secret') }],
  ])
  assert.deepEqual(calls, ['clerk', 'stack'])
  assert.equal(result.code, 3)
  assert.deepEqual(result.failures, ['clerk: failed (3)', 'stack: failed (3)'])
  assert.equal(JSON.stringify(result.failures).includes('raw provider payload'), false)

  calls.length = 0
  const preserved = await cleanupOwnedResources({}, [
    ['clerk', async () => { calls.push('clerk'); throw null }],
    ['stack', async () => { calls.push('stack'); return 1 }],
  ])
  assert.deepEqual(calls, ['clerk', 'stack'])
  assert.equal(preserved.code, 3)
  assert.deepEqual(preserved.failures, ['clerk: failed (3)', 'stack: failed (1)'])
})

test('refuses resources that are not owned by the current run', () => {
  assert.equal(isOwnedResource('cronos-test-owned', new Set(['cronos-test-owned'])), true)
  assert.equal(isOwnedResource('cronos-dev', new Set(['cronos-test-owned'])), false)
})

test('exposes only the non-secret Compose project name to the browser specs', () => {
  assert.deepEqual(
    e2eStackTargetIdentity({
      externalStack: false,
      composeProjectName: undefined,
      stackProject: 'cronos-test-owned',
    }),
    { E2E_COMPOSE_PROJECT_NAME: 'cronos-test-owned' },
  )
  assert.deepEqual(
    e2eStackTargetIdentity({
      externalStack: true,
      composeProjectName: 'cronos-ci-1-1',
      stackProject: undefined,
    }),
    { E2E_COMPOSE_PROJECT_NAME: 'cronos-ci-1-1' },
  )
  // An external run without a project name adds nothing instead of a fallback.
  assert.deepEqual(
    e2eStackTargetIdentity({ externalStack: true, composeProjectName: undefined, stackProject: 'ignored' }),
    {},
  )
})

test('summarizes structured JUnit cases without parsing terminal output', () => {
  const summary = summarizeJunit(`
    <testsuites><testsuite tests="3">
      <testcase name="ok" />
      <testcase name="failed"><failure /></testcase>
      <testcase name="skipped"><skipped /></testcase>
    </testsuite></testsuites>
  `)
  assert.deepEqual(summary, { collected: 3, passed: 1, failed: 1, skipped: 1, errors: 0 })
})

test('rejects database DDL targets outside the owned test database', () => {
  assert.throws(() => validateDatabaseTargets({
    runtimeUrl: 'postgresql+asyncpg://app:test@127.0.0.1:5432/cronos_test_db',
    migrationUrl: 'postgresql+psycopg2://migrator:test@127.0.0.1:5433/cronos_test_db',
    host: '127.0.0.1',
    port: 5432,
    database: 'cronos_test_db',
  }), /outside the owned test database/)
  assert.throws(() => validateDatabaseTargets({
    runtimeUrl: 'postgresql+asyncpg://app:test@127.0.0.1:5432/cronos_test_db',
    migrationUrl: 'postgresql+psycopg2://migrator:test@127.0.0.1:5432/production',
    host: '127.0.0.1',
    port: 5432,
    database: 'cronos_test_db',
  }), /outside the owned test database/)
})

test('counts nonblank source lines and classifies measured code', () => {
  assert.equal(countNonBlankLines('\nconst value = 1\n  \n'), 1)
  assert.equal(classifyPath('backend/app/services/example.py'), 'backendProduction')
  assert.equal(classifyPath('frontend/src/test/example.test.jsx'), 'frontendTests')
  assert.equal(classifyPath('frontend/e2e/example.spec.js'), 'e2eTests')
  assert.equal(classifyPath('documentation/README.md'), null)
})

test('includes untracked source paths in the measured file set', () => {
  const files = collectFiles('backend/app/new_file.py\nfrontend/src/new_file.jsx\n')
  const measured = measureFiles(
    files,
    (filePath) => filePath.endsWith('.py') ? 'x = 1\n' : 'export const x = 1\n',
    () => true,
  )
  assert.deepEqual(measured.files.map(({ path }) => path), ['backend/app/new_file.py', 'frontend/src/new_file.jsx'])
  assert.deepEqual(measured.counts, {
    backendProduction: 1,
    frontendProduction: 1,
    backendTests: 0,
    frontendTests: 0,
    e2eTests: 0,
  })
})

test('the shared E2E env file fills only missing Clerk inputs', () => {
  const dir = mkdtempSync(join(tmpdir(), 'cronos-e2e-env-'))
  try {
    const file = join(dir, 'e2e.env')
    writeFileSync(file, [
      '# comment',
      'CLERK_SECRET_KEY=sk_test_file',
      'E2E_CLERK_ADMIN_EMAIL="admin+clerk_test@example.com"',
      'E2E_CLERK_TEACHER_EMAIL=teacher+clerk_test@example.com',
      'DATABASE_URL=postgresql://unrelated',
      '',
    ].join('\n'))
    const env = { E2E_CLERK_TEACHER_EMAIL: 'shell+clerk_test@example.com' }
    assert.equal(loadE2eEnvFile(file, env), true)
    assert.equal(env.CLERK_SECRET_KEY, 'sk_test_file')
    assert.equal(env.E2E_CLERK_ADMIN_EMAIL, 'admin+clerk_test@example.com')
    assert.equal(env.E2E_CLERK_TEACHER_EMAIL, 'shell+clerk_test@example.com')
    assert.equal(env.DATABASE_URL, undefined)
    assert.equal(loadE2eEnvFile(join(dir, 'missing.env'), {}), false)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('frontend setup uses offline-preferring flags and skips Playwright install when matching Chromium exists', () => {
  assert.deepEqual(frontendSetupNpmArgs(), ['ci', '--ignore-scripts', '--prefer-offline', '--no-audit', '--no-fund'])

  const dir = mkdtempSync(join(tmpdir(), 'cronos-pw-check-'))
  try {
    const frontendDir = join(dir, 'frontend')
    const playwrightCoreDir = join(frontendDir, 'node_modules', 'playwright-core')
    const browsersDir = join(dir, 'browsers')
    mkdirSync(playwrightCoreDir, { recursive: true })
    writeFileSync(join(playwrightCoreDir, 'browsers.json'), JSON.stringify({
      browsers: [
        { name: 'chromium', revision: '1234' },
        { name: 'chromium-headless-shell', revision: '1234' },
      ],
    }))

    const expectedExec = join(browsersDir, 'chromium-1234', 'chrome-linux', 'chrome')
    const headlessDir = join(browsersDir, 'chromium_headless_shell-1234')
    const headlessExec = join(headlessDir, 'chrome-headless-shell-linux64', 'chrome-headless-shell')
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'linux' }),
      null,
    )

    // Full chromium alone must not satisfy chromium-headless-shell requirement.
    mkdirSync(join(browsersDir, 'chromium-1234', 'chrome-linux'), { recursive: true })
    writeFileSync(expectedExec, '')
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'linux' }),
      null,
    )

    // Both full chromium and headless shell present -> returns chromium executable.
    mkdirSync(join(headlessDir, 'chrome-headless-shell-linux64'), { recursive: true })
    writeFileSync(headlessExec, '')
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'linux' }),
      expectedExec,
    )

    // INSTALLATION_COMPLETE marker also satisfies headless shell directory check.
    rmSync(headlessExec)
    writeFileSync(join(headlessDir, 'INSTALLATION_COMPLETE'), '')
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'linux' }),
      expectedExec,
    )

    // Wrong revision must not satisfy browsers.json when browsers.json is readable.
    rmSync(join(browsersDir, 'chromium-1234'), { recursive: true, force: true })
    mkdirSync(join(browsersDir, 'chromium-9999', 'chrome-linux'), { recursive: true })
    writeFileSync(join(browsersDir, 'chromium-9999', 'chrome-linux', 'chrome'), '')
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'linux' }),
      null,
    )

    // Missing or unreadable browsers.json fails closed (never accepts stale chromium-* dirs).
    rmSync(join(playwrightCoreDir, 'browsers.json'))
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'linux' }),
      null,
    )

    // macOS Google Chrome for Testing.app is supported alongside Chromium.app.
    writeFileSync(join(playwrightCoreDir, 'browsers.json'), JSON.stringify({
      browsers: [
        { name: 'chromium', revision: '1234' },
        { name: 'chromium-headless-shell', revision: '1234' },
      ],
    }))
    const macExec = join(
      browsersDir,
      'chromium-1234',
      'chrome-mac-arm64',
      'Google Chrome for Testing.app',
      'Contents',
      'MacOS',
      'Google Chrome for Testing',
    )
    const macHeadless = join(headlessDir, 'chrome-headless-shell-mac-arm64', 'chrome-headless-shell')
    mkdirSync(join(macExec, '..'), { recursive: true })
    writeFileSync(macExec, '')
    mkdirSync(join(macHeadless, '..'), { recursive: true })
    writeFileSync(macHeadless, '')
    assert.equal(
      findInstalledChromium({ env: { PLAYWRIGHT_BROWSERS_PATH: browsersDir }, frontendDir, platform: 'darwin' }),
      macExec,
    )

    // Platform default directories when PLAYWRIGHT_BROWSERS_PATH is unset or '0'.
    const fakeWinLocal = join(dir, 'win-local')
    const winExec = join(fakeWinLocal, 'ms-playwright', 'chromium-1234', 'chrome-win64', 'chrome.exe')
    const winHeadless = join(
      fakeWinLocal,
      'ms-playwright',
      'chromium_headless_shell-1234',
      'chrome-headless-shell-win64',
      'chrome-headless-shell.exe',
    )
    mkdirSync(join(winExec, '..'), { recursive: true })
    writeFileSync(winExec, '')
    mkdirSync(join(winHeadless, '..'), { recursive: true })
    writeFileSync(winHeadless, '')
    assert.equal(
      findInstalledChromium({ env: { LOCALAPPDATA: fakeWinLocal, PLAYWRIGHT_BROWSERS_PATH: '0' }, frontendDir, platform: 'win32' }),
      winExec,
    )
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('--compact parses only on supported commands and formats pytest args and output concisely', () => {
  for (const cmd of ['fast', 'integration', 'e2e', 'setup', 'all', 'critical']) {
    assert.equal(parseArgs([cmd, '--compact']).compact, true)
  }
  assert.throws(() => parseArgs(['doctor', '--compact']), /--compact/)
  assert.throws(() => parseArgs(['clean', '--compact']), /--compact/)

  assert.deepEqual(compactPytestArgs([]), ['-q', '--tb=short', '--no-header'])
  assert.deepEqual(compactPytestArgs(['-k', 'rooms']), ['-k', 'rooms', '-q', '--tb=short', '--no-header'])
  assert.deepEqual(compactPytestArgs(['--quiet', '--tb=long', '--no-header']), ['--quiet', '--tb=long', '--no-header'])
  assert.deepEqual(compactPytestArgs(['-vv']), ['-vv', '--tb=short', '--no-header'])

  const passSummary = formatCompactOutput({
    code: 0,
    output: 'collecting...\n....\n4 passed in 0.42s\n\n',
    logPath: '/tmp/run/backend-unit.log',
  })
  assert.match(passSummary, /4 passed in 0\.42s/)
  assert.match(passSummary, /\/tmp\/run\/backend-unit\.log/)
  assert.doesNotMatch(passSummary, /collecting\.\.\./)

  const lines = Array.from({ length: 60 }, (_, idx) => `line ${idx + 1}`).join('\n')
  const failSummary = formatCompactOutput({
    code: 1,
    output: lines,
    logPath: '/tmp/run/backend-unit.log',
  })
  assert.doesNotMatch(failSummary, /\bline 1\b/)
  assert.match(failSummary, /\bline 60\b/)
  assert.match(failSummary, /\/tmp\/run\/backend-unit\.log/)
})

test('spawnProcess in compact mode writes full combined stdout+stderr to logPath', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'cronos-compact-log-'))
  try {
    const logPath = join(dir, 'step.log')
    const result = await spawnProcess(
      childSpec(process.execPath, ['-e', 'console.log("out line"); console.error("err line");']),
      { compact: true, logPath },
    )
    assert.equal(result.code, 0)
    const logged = readFileSync(logPath, 'utf8')
    assert.match(logged, /out line/)
    assert.match(logged, /err line/)
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('e2e --warm / --reuse-stack parses only on e2e, is disabled in CI, and hashes app sources without test dirs', () => {
  assert.equal(parseArgs(['e2e', '--warm']).warm, true)
  assert.equal(parseArgs(['e2e', '--reuse-stack']).warm, true)
  assert.equal(parseArgs(['e2e']).warm, false)
  assert.throws(() => parseArgs(['fast', '--warm']), (error) => {
    assert.match(error.message.split('\n')[0], /^--warm \/ --reuse-stack is only valid for e2e\.$/)
    return true
  })
  assert.throws(() => parseArgs(['integration', '--reuse-stack']), (error) => {
    assert.match(error.message.split('\n')[0], /^--warm \/ --reuse-stack is only valid for e2e\.$/)
    return true
  })

  assert.equal(usesWarmE2eStack({ warm: true, ci: false, externalStack: false }), true)
  assert.equal(usesWarmE2eStack({ warm: true, ci: true, externalStack: false }), false)
  assert.equal(usesWarmE2eStack({ warm: true, ci: false, externalStack: true }), false)
  assert.equal(usesWarmE2eStack({ warm: false, ci: false, externalStack: false }), false)

  const identity = warmStackIdentity('/work/one', WARM_E2E_PROJECT_PREFIX)
  assert.match(identity.project, /^cronos-e2e-warm-[0-9a-f]{12}$/)

  assert.equal(hasAllRequiredServices(['db', 'redis', 'backend', 'worker', 'scheduler-supervisor', 'frontend']), true)
  assert.equal(hasAllRequiredServices(['db', 'redis', 'backend']), false)

  const dir = mkdtempSync(join(tmpdir(), 'cronos-app-hash-'))
  try {
    mkdirSync(join(dir, 'backend', 'app'), { recursive: true })
    mkdirSync(join(dir, 'backend', 'tests', 'unit'), { recursive: true })
    mkdirSync(join(dir, 'backend', '__pycache__'), { recursive: true })
    mkdirSync(join(dir, 'backend', '.ruff_cache', '0.11'), { recursive: true })
    mkdirSync(join(dir, 'backend', '.mypy_cache', '3.14'), { recursive: true })
    mkdirSync(join(dir, 'frontend', 'src', 'pages'), { recursive: true })
    mkdirSync(join(dir, 'frontend', 'src', 'test'), { recursive: true })
    mkdirSync(join(dir, 'frontend', 'public'), { recursive: true })
    mkdirSync(join(dir, 'frontend', 'scripts'), { recursive: true })
    mkdirSync(join(dir, 'frontend', 'e2e', 'scheduler'), { recursive: true })
    writeFileSync(join(dir, 'backend', 'app', 'main.py'), 'app = 1\n')
    writeFileSync(join(dir, 'backend', 'tests', 'unit', 'test_main.py'), 'def test_x(): pass\n')
    writeFileSync(join(dir, 'backend', '__pycache__', 'main.pyc'), 'pyc')
    writeFileSync(join(dir, 'backend', '.ruff_cache', '0.11', 'cache'), 'ruff1')
    writeFileSync(join(dir, 'backend', '.mypy_cache', '3.14', 'cache'), 'mypy1')
    writeFileSync(join(dir, 'backend', '.env'), 'SECRET=1\n')
    writeFileSync(join(dir, 'frontend', 'src', 'pages', 'App.jsx'), 'export default 1\n')
    writeFileSync(join(dir, 'frontend', 'src', 'test', 'App.test.js'), 'test(1)\n')
    writeFileSync(join(dir, 'frontend', 'public', 'robots.txt'), 'User-agent: *\n')
    writeFileSync(join(dir, 'frontend', 'nginx.conf'), 'server { listen 8080; }\n')
    writeFileSync(join(dir, 'frontend', 'nginx.ci.conf'), 'server { listen 8080; }\n')
    writeFileSync(join(dir, 'frontend', 'scripts', 'build-marketing-pages.mjs'), 'export const a = 1\n')
    writeFileSync(join(dir, 'frontend', 'scripts', 'write-build-revision.mjs'), 'export const b = 1\n')
    writeFileSync(join(dir, 'frontend', 'e2e', 'scheduler', 'gen.spec.js'), 'spec(1)\n')
    writeFileSync(join(dir, 'docker-compose.test.yml'), 'services: {}\n')

    const buildArgs = { VITE_CLERK_PUBLISHABLE_KEY: 'pk_test_one', VITE_TURNSTILE_SITE_KEY: 'ts_one' }
    const initialHash = computeAppSourceHash(dir, { buildArgs })

    // Test-only and ignored file edits must keep the exact same hash.
    writeFileSync(join(dir, 'frontend', 'e2e', 'scheduler', 'gen.spec.js'), 'spec(2)\n')
    writeFileSync(join(dir, 'backend', 'tests', 'unit', 'test_main.py'), 'def test_y(): pass\n')
    writeFileSync(join(dir, 'frontend', 'src', 'test', 'App.test.js'), 'test(2)\n')
    writeFileSync(join(dir, 'backend', '.env'), 'SECRET=2\n')
    writeFileSync(join(dir, 'backend', '.ruff_cache', '0.11', 'cache'), 'ruff2')
    writeFileSync(join(dir, 'backend', '.mypy_cache', '3.14', 'cache'), 'mypy2')
    assert.equal(computeAppSourceHash(dir, { buildArgs }), initialHash)

    // Real app, public asset, nginx, marketing build, or build arg changes must invalidate the hash.
    writeFileSync(join(dir, 'backend', 'app', 'main.py'), 'app = 2\n')
    const afterBackendEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterBackendEdit, initialHash)

    writeFileSync(join(dir, 'frontend', 'src', 'pages', 'App.jsx'), 'export default 2\n')
    const afterFrontendEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterFrontendEdit, afterBackendEdit)

    writeFileSync(join(dir, 'frontend', 'public', 'robots.txt'), 'User-agent: Googlebot\n')
    const afterPublicEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterPublicEdit, afterFrontendEdit)

    writeFileSync(join(dir, 'frontend', 'nginx.conf'), 'server { listen 8081; }\n')
    const afterNginxEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterNginxEdit, afterPublicEdit)

    writeFileSync(join(dir, 'frontend', 'nginx.ci.conf'), 'server { listen 8082; }\n')
    const afterNginxCiEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterNginxCiEdit, afterNginxEdit)

    writeFileSync(join(dir, 'frontend', 'scripts', 'build-marketing-pages.mjs'), 'export const a = 2\n')
    const afterMarketingScriptEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterMarketingScriptEdit, afterNginxCiEdit)

    writeFileSync(join(dir, 'frontend', 'scripts', 'write-build-revision.mjs'), 'export const b = 2\n')
    const afterRevisionScriptEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterRevisionScriptEdit, afterMarketingScriptEdit)

    writeFileSync(join(dir, 'docker-compose.test.yml'), 'services: { db: {} }\n')
    const afterComposeEdit = computeAppSourceHash(dir, { buildArgs })
    assert.notEqual(afterComposeEdit, afterRevisionScriptEdit)

    assert.notEqual(
      computeAppSourceHash(dir, { buildArgs: { ...buildArgs, VITE_CLERK_PUBLISHABLE_KEY: 'pk_test_two' } }),
      afterComposeEdit,
    )
    assert.notEqual(
      computeAppSourceHash(dir, { buildArgs: { ...buildArgs, VITE_TURNSTILE_SITE_KEY: 'ts_two' } }),
      afterComposeEdit,
    )
  } finally {
    rmSync(dir, { recursive: true, force: true })
  }
})

test('clean command and warm project/network guards never match the local app stack', () => {
  assert.equal(parseArgs(['clean']).command, 'clean')
  assert.throws(() => parseArgs(['clean', '--', 'extra']), /not supported by clean/)
  assert.throws(() => parseArgs(['clean', '--project', 'app']), /--project is only valid for e2e/)

  assert.equal(isWarmTestProject('cronos-test-warm-0123456789ab'), true)
  assert.equal(isWarmTestProject('cronos-e2e-warm-abcdef012345'), true)
  assert.equal(isWarmTestProject('cronos'), false)
  assert.equal(isWarmTestProject('cronos_default'), false)
  assert.equal(isWarmTestProject('cronos-dev'), false)
  assert.equal(isWarmTestProject('cronos-test-123456'), false)
  assert.equal(isWarmTestProject('cronos-ci-1-1'), false)

  const stale = staleWarmProjects(
    [
      { project: 'cronos-e2e-warm-0123456789ab', root: '/work/idle' },
      { project: 'cronos-e2e-warm-fedcba987654', root: '/work/recent' },
    ],
    {
      current: 'cronos-e2e-warm-current00000',
      now: 10 * 3600 * 1000,
      lastRunAt: (root) => (root === '/work/idle' ? 0 : 9 * 3600 * 1000),
    },
  )
  assert.deepEqual(stale, ['cronos-e2e-warm-0123456789ab'])

  assert.deepEqual(
    orphanWarmNetworks(
      [
        'bridge',
        'host',
        'cronos_default',
        'cronos-prod_default',
        'cronos-test-warm-0123456789ab_default',
        'cronos-test-warm-111111111111_default',
        'cronos-e2e-warm-abcdef012345_default',
        'cronos-e2e-warm-222222222222_default',
      ],
      new Set(['cronos-test-warm-111111111111', 'cronos-e2e-warm-222222222222']),
    ),
    [
      'cronos-test-warm-0123456789ab_default',
      'cronos-e2e-warm-abcdef012345_default',
    ],
  )
})

test('warm E2E Clerk exec passes current run env vars with secret redaction and DB reset statements', () => {
  const stack = {
    e2eEnvironment: {
      secretKey: 'sk_test_current_secret',
      adminEmail: 'admin+clerk_test@example.com',
      teacherEmail: 'teacher+clerk_test@example.com',
      inviteCreateEmail: 'create-run2+clerk_test@example.com',
      inviteConvertEmail: 'convert-run2+clerk_test@example.com',
    },
    composeEnv: {
      E2E_CLERK_ORG_ID: '',
      E2E_CLERK_CREATE_ORGANIZATION: 'true',
    },
  }
  const execEnvArgs = e2eClerkExecEnvArgs(stack)
  assert.deepEqual(execEnvArgs, [
    '-e', 'CLERK_SECRET_KEY=sk_test_current_secret',
    '-e', 'E2E_CLERK_ADMIN_EMAIL=admin+clerk_test@example.com',
    '-e', 'E2E_CLERK_TEACHER_EMAIL=teacher+clerk_test@example.com',
    '-e', 'E2E_CLERK_INVITE_CREATE_EMAIL=create-run2+clerk_test@example.com',
    '-e', 'E2E_CLERK_INVITE_CONVERT_EMAIL=convert-run2+clerk_test@example.com',
    '-e', 'E2E_CLERK_ORG_ID=',
    '-e', 'E2E_CLERK_CREATE_ORGANIZATION=true',
  ])
  const redacted = displayArgs(['exec', '-T', ...execEnvArgs, 'backend', 'python', 'scripts/prepare_e2e_clerk_state.py'])
  assert.doesNotMatch(redacted, /sk_test_current_secret/)
  assert.match(redacted, /CLERK_SECRET_KEY=\[redacted\]/)
  assert.match(redacted, /E2E_CLERK_INVITE_CREATE_EMAIL=create-run2\+clerk_test@example\.com/)

  const statements = warmE2eDbResetStatements()
  assert.deepEqual(statements, [
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'cronos_test_db' AND pid <> pg_backend_pid()",
    'DROP DATABASE IF EXISTS cronos_test_db',
    'CREATE DATABASE cronos_test_db OWNER cronos_migrator',
    'GRANT CONNECT ON DATABASE cronos_test_db TO cronos_app',
  ])
})

test('composeDownEnv provides default interpolation passwords for clean without overriding caller env', () => {
  assert.deepEqual(composeDownEnv({}), {
    POSTGRES_PASSWORD: 'clean',
    CRONOS_MIGRATOR_PASSWORD: 'clean',
    CRONOS_APP_PASSWORD: 'clean',
  })
  assert.deepEqual(composeDownEnv({ POSTGRES_PASSWORD: 'real', PATH: '/usr/bin' }), {
    POSTGRES_PASSWORD: 'real',
    CRONOS_MIGRATOR_PASSWORD: 'clean',
    CRONOS_APP_PASSWORD: 'clean',
    PATH: '/usr/bin',
  })
})

test('compactRunOptions builds per-step artifact log paths only when compact mode is active', () => {
  assert.deepEqual(compactRunOptions({ compact: true, artifactDir: '/tmp/run' }, 'stack-build'), {
    compact: true,
    logPath: join('/tmp/run', 'stack-build.log'),
  })
  assert.deepEqual(compactRunOptions({ compact: false, artifactDir: '/tmp/run' }, 'stack-build'), {})
  assert.deepEqual(compactRunOptions(null, 'stack-build'), {})
})
