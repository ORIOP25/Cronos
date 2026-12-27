import assert from 'node:assert/strict'
import test from 'node:test'

import { deliver, judgeSonar, missingProof, parseArgs, protectedChanges } from './deliver-pr.mjs'

const HEAD = 'a'.repeat(40)
const MERGE = 'b'.repeat(40)
const PR = { number: 7, state: 'OPEN', headRefOid: HEAD, isDraft: false, mergeCommit: null }
const GREEN_RUN = { id: 1, status: 'completed', conclusion: 'success' }
const jobsWith = (overrides = {}) => Object.entries({
  backend: 'success', frontend: 'success', 'e2e-runtime': 'skipped', 'e2e-browser': 'success', ...overrides,
}).filter(([, conclusion]) => conclusion).map(([name, conclusion], id) => ({ id, name, conclusion }))

test('parseArgs requires the worktree and the branch, and accepts the pull request text and the Sonar judgement', () => {
  assert.deepEqual(
    parseArgs(['--worktree', 'C:/wt', '--branch', 'feat/x', '--title', 'feat: x', '--body-file', 'C:/b.md', '--accept-sonar', '--owner-approval', 'D13']),
    { worktree: 'C:/wt', branch: 'feat/x', title: 'feat: x', bodyFile: 'C:/b.md', acceptSonar: true, ownerApproval: 'D13' },
  )
  assert.throws(() => parseArgs(['--branch', 'feat/x']), /--worktree/)
  assert.throws(() => parseArgs(['--worktree', 'C:/wt']), /--branch/)
  assert.throws(() => parseArgs(['--worktree']), /--worktree/)
  assert.throws(() => parseArgs(['--worktree', 'C:/wt', '--force']), /--force/)
})

test('missingProof never takes a skipped, cancelled or missing gate for a green one', () => {
  assert.equal(missingProof(GREEN_RUN, jobsWith()), null)
  const allSkipped = { backend: 'skipped', frontend: 'skipped', 'e2e-runtime': 'skipped', 'e2e-browser': 'skipped' }
  for (const [name, run, jobs, reason] of [
    ['job with the plan cancelled', GREEN_RUN, jobsWith({ ...allSkipped, frontend: 'cancelled' }), /frontend/],
    ['every job skipped (draft)', GREEN_RUN, jobsWith(allSkipped), /frontend/],
    ['job with the plan missing', GREEN_RUN, jobsWith({ frontend: null }), /frontend/],
    ['required job missing', GREEN_RUN, jobsWith({ 'e2e-browser': null }), /e2e-browser/],
    ['required job failed', { ...GREEN_RUN, conclusion: 'failure' }, jobsWith({ backend: 'failure' }), /backend/],
    ['Dependabot, whose browser job never runs', { ...GREEN_RUN, actor: { login: 'dependabot[bot]' } }, jobsWith({ 'e2e-browser': 'skipped' }), /Dependabot/],
    ['run cancelled', { ...GREEN_RUN, conclusion: 'cancelled' }, jobsWith(), /cancelled/],
  ]) {
    assert.match(missingProof(run, jobs), reason, name)
  }
})

test('judgeSonar blocks a failure until the coordinator accepts it, and never blocks on a missing check', () => {
  const sonar = (conclusion, status = 'completed') => [{ name: 'SonarCloud Code Analysis', status, conclusion }]
  assert.equal(judgeSonar(sonar('failure'), false).blocks, true)
  assert.equal(judgeSonar(sonar('failure'), true).blocks, false)
  assert.equal(judgeSonar(sonar('success'), false).blocks, false)
  assert.equal(judgeSonar(sonar(null, 'in_progress'), false).blocks, false)
  assert.equal(judgeSonar([], false).blocks, false)
})

const CI_RUNS = `gh api repos/{owner}/{repo}/actions/workflows/ci.yml/runs?event=pull_request&head_sha=${HEAD}&per_page=1`
const DEPLOY_RUNS = `gh api repos/{owner}/{repo}/actions/workflows/deploy-check.yml/runs?head_sha=${MERGE}&per_page=1`
const CHECK_RUNS = `gh api repos/{owner}/{repo}/commits/${HEAD}/check-runs?per_page=100`
const ANCESTOR = `git merge-base --is-ancestor origin/main ${HEAD}`

// A fake `gh` and `git`. Each key is a prefix of the command line, and it holds
// the full commit, so a query for another commit is an unexpected command.
// A list answers one call after the other and repeats its last value.
function scenario(overrides = {}, args = {}) {
  const answers = {
    'git status --porcelain': '',
    'git branch --show-current': 'feat/x',
    'git rev-parse HEAD': HEAD,
    'git fetch origin main': '',
    [ANCESTOR]: '',
    'git diff --no-renames --name-only': 'backend/app/main.py',
    'git diff --unified=0': '',
    'git worktree list': 'worktree C:/main\nHEAD abc\nbranch refs/heads/main\n\nworktree C:/wt\n',
    'git merge --ff-only origin/main': '',
    'git push': '',
    'gh pr list': [PR],
    'gh pr create': '',
    'gh pr view': [{ ...PR, state: 'MERGED', mergeCommit: { oid: MERGE } }],
    'gh pr merge': '',
    'gh pr comment': '',
    [CI_RUNS]: [{ workflow_runs: [GREEN_RUN] }],
    'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: jobsWith() }],
    [CHECK_RUNS]: [{ check_runs: [] }],
    [DEPLOY_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, id: 2 }] }],
    'gh api repos/{owner}/{repo}/actions/runs/2/jobs': [{ jobs: [{ id: 9, name: 'production', conclusion: 'success' }] }],
    'gh run view': 'log line',
    ...overrides,
  }
  const calls = []
  const lines = []
  let clock = 0
  const folders = {}
  const run = async (command, commandArgs, { cwd }) => {
    const line = [command, ...commandArgs].join(' ')
    calls.push(line)
    folders[line] = cwd
    const key = Object.keys(answers).filter((prefix) => line.startsWith(prefix)).sort((a, b) => b.length - a.length)[0]
    if (!key) throw new Error(`unexpected command: ${line}`)
    let answer = answers[key]
    if (Array.isArray(answer)) answer = answer.length > 1 ? answer.shift() : answer[0]
    if (answer instanceof Error) throw answer
    if (key === 'gh pr list') return JSON.stringify(answer ? [answer].flat() : [])
    return typeof answer === 'string' ? answer : JSON.stringify(answer)
  }
  const promise = deliver(
    { worktree: 'C:/wt', branch: 'feat/x', title: 'feat: x', bodyFile: 'C:/b.md', acceptSonar: false, ownerApproval: null, ...args },
    { run, log: (line) => lines.push(line), now: () => clock, sleep: async (ms) => { clock += ms } },
  )
  return { promise, calls, lines, folders }
}

const merged = (calls) => calls.some((line) => line.startsWith('gh pr merge'))

test('deliver pushes, merges the verified commit and confirms its deployment', async () => {
  const { promise, calls } = scenario({ 'gh pr list': [null, PR] })
  assert.match(await promise, /^DELIVERED \| pr=7 \| merge=bbbbbbbb \| deploy=success/)
  assert.ok(calls.includes(`git push -u origin ${HEAD}:refs/heads/feat/x`))
  assert.ok(calls.some((line) => line.startsWith('gh pr create --base main --head feat/x --title feat: x --body-file C:/b.md')))
  assert.ok(calls.includes(`gh pr merge 7 --squash --match-head-commit ${HEAD}`))
  assert.ok(calls.every((line) => !/--force|--admin|--auto/.test(line)))
  assert.ok(calls.filter((line) => line.startsWith('gh pr list')).every((line) => line.includes('--base main --head feat/x')))
  // main is fetched again right before each comparison, also after the wait for CI.
  const comparisons = calls.flatMap((line, index) => (line === ANCESTOR ? [calls[index - 1]] : []))
  assert.deepEqual(comparisons, ['git fetch origin main', 'git fetch origin main'])
})

test('deliver ignores an old pull request of the same branch name, and prefers the open one', async () => {
  const old = { ...PR, number: 3, state: 'MERGED', headRefOid: 'c'.repeat(40), mergeCommit: { oid: 'd'.repeat(40) } }
  const reused = scenario({ 'gh pr list': [[old], [old, PR]] })
  assert.match(await reused.promise, /pr=7/)
  assert.ok(merged(reused.calls))
  const sameHead = scenario({ 'gh pr list': [[{ ...old, headRefOid: HEAD }, PR]] })
  assert.match(await sameHead.promise, /pr=7/)
  assert.ok(sameHead.calls.some((line) => line.startsWith('gh pr merge 7 ')))
})

test('deliver waits for a run that is not registered yet, and survives a transient API error', async () => {
  const { promise } = scenario({
    [CI_RUNS]: [
      { workflow_runs: [] }, new Error('HTTP 502'), { workflow_runs: [{ ...GREEN_RUN, status: 'in_progress' }] }, { workflow_runs: [GREEN_RUN] },
    ],
  })
  assert.match(await promise, /^DELIVERED/)
})

test('deliver stops before the merge whenever something is not proven', async () => {
  const sonarFailed = { check_runs: [{ name: 'SonarCloud Code Analysis', status: 'completed', conclusion: 'failure' }] }
  for (const [name, overrides, args, reason] of [
    ['dirty tree', { 'git status --porcelain': '?? backend/new.py' }, {}, /new\.py/],
    ['on main', { 'git branch --show-current': 'main' }, { branch: 'main' }, /main/],
    ['worktree moved to the next slice', { 'git branch --show-current': 'feat/next' }, {}, /feat\/next/],
    ['detached head', { 'git branch --show-current': '' }, {}, /branch/],
    ['old base', { [ANCESTOR]: [new Error('exit 1')] }, {}, /origin\/main/],
    ['diverged remote', { 'git push': [new Error('rejected (non-fast-forward)')] }, {}, /non-fast-forward/],
    ['draft', { 'gh pr list': [{ ...PR, isDraft: true }] }, {}, /draft/],
    ['closed unmerged', { 'gh pr list': [{ ...PR, state: 'CLOSED' }] }, {}, /closed/],
    ['new pull request without text', { 'gh pr list': [null] }, { title: null }, /--title/],
    ['no run at all', { [CI_RUNS]: [{ workflow_runs: [] }] }, {}, /no CI run/],
    ['API down', { [CI_RUNS]: [new Error('HTTP 502')] }, {}, /502/],
    ['run never ends', { [CI_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, status: 'in_progress' }] }] }, {}, /deadline/],
    ['failed gate', { 'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: jobsWith({ backend: 'failure' }) }], [CI_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, conclusion: 'failure' }] }] }, {}, /backend/],
    ['Sonar failed', { [CHECK_RUNS]: [sonarFailed] }, {}, /Sonar/],
    ['main moved during CI', { [ANCESTOR]: ['', new Error('exit 1')] }, {}, /origin\/main/],
  ]) {
    const { promise, calls } = scenario(overrides, args)
    await assert.rejects(promise, reason, name)
    assert.equal(merged(calls), false, name)
  }
})

test('deliver prints the last lines of a failed job', async () => {
  const { promise, lines } = scenario({
    [CI_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, conclusion: 'failure' }] }],
    'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: jobsWith({ backend: 'failure' }) }],
    'gh run view': Array.from({ length: 100 }, (_, index) => `line ${index}`).join('\n'),
  })
  await assert.rejects(promise)
  const printed = lines.join('\n').split('\n').filter((line) => line.startsWith('line '))
  assert.equal(printed.length, 40)
  assert.equal(printed.at(-1), 'line 99')
})

test('deliver says when GitHub refused to start the jobs', async () => {
  const message = 'The job was not started because recent account payments have failed or your spending limit needs to be increased.'
  const { promise, lines, calls } = scenario({
    [CI_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, conclusion: 'failure' }] }],
    'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: [{ id: 5, name: 'frontend', conclusion: 'failure', steps: [] }] }],
    'gh api repos/{owner}/{repo}/check-runs/5/annotations': [[{ message }]],
  })
  await assert.rejects(promise)
  assert.match(lines.join('\n'), /GitHub did not start this job[\s\S]*spending limit/)
  assert.equal(merged(calls), false)
})

test('deliver merges over a Sonar failure only when the coordinator accepted it', async () => {
  const { promise } = scenario({
    [CHECK_RUNS]: [{ check_runs: [{ name: 'SonarCloud Code Analysis', status: 'completed', conclusion: 'failure' }] }],
  }, { acceptSonar: true })
  assert.match(await promise, /^DELIVERED/)
})

test('a second run after the merge goes straight to the deployment', async () => {
  const { promise, calls } = scenario({
    'gh pr list': [{ ...PR, state: 'MERGED', mergeCommit: { oid: MERGE } }],
    // After a squash merge, main is never an ancestor of the branch.
    [ANCESTOR]: [new Error('exit 1')],
  })
  assert.match(await promise, /^DELIVERED/)
  assert.equal(calls.some((line) => line.startsWith('git push')), false)
  assert.equal(merged(calls), false)
})

test('deliver never reports an unproven deployment as a success', async () => {
  const superseded = scenario({ [DEPLOY_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, id: 2, conclusion: 'cancelled' }] }] })
  await assert.rejects(superseded.promise, /merged.*superseded/)
  const failed = scenario({
    [DEPLOY_RUNS]: [{ workflow_runs: [{ ...GREEN_RUN, id: 2, conclusion: 'failure' }] }],
    'gh api repos/{owner}/{repo}/actions/runs/2/jobs': [{ jobs: [{ id: 9, name: 'production', conclusion: 'failure' }] }],
  })
  await assert.rejects(failed.promise, /merged.*Deploy check.*failure/)
})

test('protectedChanges names the protected files and every changed test limit', () => {
  const paths = [
    'AGENTS.md', '.agents/skills/cronos-implement/SKILL.md', '.github/workflows/ci.yml', 'scripts/ci-budget.mjs',
    'scripts/agent-rules.test.mjs', 'scripts/ui-rules.test.mjs',
    '.agents/skills/cronos-backend/SKILL.md', 'scripts/test.mjs', 'backend/app/main.py',
  ]
  const limits = [
    '--- a/backend/pyproject.toml', '+++ b/backend/pyproject.toml', '-fail_under = 70', '+fail_under = 60',
    '-CRITICAL_COVERAGE_MIN = 80', '+    ("app/scheduler/domain/room_eligibility.py", 10),', '+    "app/new.py",',
    '+++ b/frontend/vitest.config.js', "+  'src/new.js',", '+      statements: 10,',
  ].join('\n')
  assert.deepEqual(protectedChanges(paths, limits), [
    'AGENTS.md', '.agents/skills/cronos-implement/SKILL.md', '.github/workflows/ci.yml', 'scripts/ci-budget.mjs',
    'scripts/agent-rules.test.mjs', 'scripts/ui-rules.test.mjs',
    '-fail_under = 70', '+fail_under = 60',
    '-CRITICAL_COVERAGE_MIN = 80', '+    ("app/scheduler/domain/room_eligibility.py", 10),', '+      statements: 10,',
  ])
  assert.deepEqual(protectedChanges(['backend/app/main.py'], ''), [])
})

test('deliver stops on the protected core until the owner agrees, and writes the approval in the pull request', async () => {
  const core = { 'git diff --no-renames --name-only': 'AGENTS.md\nbackend/app/main.py' }
  const stopped = scenario(core)
  await assert.rejects(stopped.promise, /--owner-approval[\s\S]*AGENTS\.md/)
  assert.equal(stopped.calls.some((line) => line.startsWith('git push')), false)
  const limitOnly = scenario({ 'git diff --unified=0': '-fail_under = 70' }, { ownerApproval: ' ' })
  await assert.rejects(limitOnly.promise, /fail_under = 70/)
  const approved = scenario(core, { ownerApproval: 'sim, dito a 27 de dezembro (D13)' })
  assert.match(await approved.promise, /^DELIVERED/)
  const comment = approved.calls.findIndex((line) => line.startsWith('gh pr comment 7 ') && line.includes('(D13)') && line.includes('AGENTS.md'))
  assert.ok(comment > -1 && comment < approved.calls.findIndex((line) => line.startsWith('gh pr merge')))
})

test('deliver moves the main folder to the merged main, and only reports when it cannot', async () => {
  const moved = scenario()
  await moved.promise
  const update = moved.calls.indexOf('git merge --ff-only origin/main')
  assert.equal(moved.calls[update - 1], 'git fetch origin main')
  assert.equal(moved.folders['git merge --ff-only origin/main'], 'C:/main')
  const resumed = scenario({ 'gh pr list': [{ ...PR, state: 'MERGED', mergeCommit: { oid: MERGE } }] })
  await resumed.promise
  assert.ok(resumed.calls.includes('git merge --ff-only origin/main'))
  const elsewhere = scenario({ 'git worktree list': 'worktree C:/main\nHEAD abc\nbranch refs/heads/feat/y\n' })
  assert.match(await elsewhere.promise, /^DELIVERED/)
  assert.equal(elsewhere.calls.some((line) => line.startsWith('git merge --ff-only')), false)
  assert.match(elsewhere.lines.join('\n'), /C:\/main/)
  const blocked = scenario({ 'git merge --ff-only origin/main': [new Error('local changes')] })
  assert.match(await blocked.promise, /^DELIVERED/)
  assert.match(blocked.lines.join('\n'), /local changes/)
})
