import assert from 'node:assert/strict'
import test from 'node:test'

import { deliver, judgeSonar, missingProof, parseArgs } from './deliver-pr.mjs'

const HEAD = 'a'.repeat(40)
const MERGE = 'b'.repeat(40)
const PR = { number: 7, state: 'OPEN', headRefOid: HEAD, isDraft: false, mergeCommit: null }
const GREEN_RUN = { id: 1, status: 'completed', conclusion: 'success' }
const jobsWith = (overrides = {}) => Object.entries({
  plan: 'success', backend: 'success', frontend: 'success', 'e2e-runtime': 'skipped', 'e2e-browser': 'success', ...overrides,
}).filter(([, conclusion]) => conclusion).map(([name, conclusion], id) => ({ id, name, conclusion }))

test('parseArgs requires the worktree and accepts the pull request text and the Sonar judgement', () => {
  assert.deepEqual(
    parseArgs(['--worktree', 'C:/wt', '--title', 'feat: x', '--body-file', 'C:/b.md', '--accept-sonar']),
    { worktree: 'C:/wt', title: 'feat: x', bodyFile: 'C:/b.md', acceptSonar: true },
  )
  assert.throws(() => parseArgs(['--title', 'x']), /--worktree/)
  assert.throws(() => parseArgs(['--worktree']), /--worktree/)
  assert.throws(() => parseArgs(['--worktree', 'C:/wt', '--force']), /--force/)
})

test('missingProof never takes a skipped, cancelled or missing gate for a green one', () => {
  assert.equal(missingProof(GREEN_RUN, jobsWith()), null)
  const allSkipped = { backend: 'skipped', frontend: 'skipped', 'e2e-runtime': 'skipped', 'e2e-browser': 'skipped' }
  for (const [name, run, jobs, reason] of [
    ['plan cancelled', GREEN_RUN, jobsWith({ ...allSkipped, plan: 'cancelled' }), /plan/],
    ['plan skipped (draft)', GREEN_RUN, jobsWith({ ...allSkipped, plan: 'skipped' }), /plan/],
    ['plan missing', GREEN_RUN, jobsWith({ plan: null }), /plan/],
    ['required job missing', GREEN_RUN, jobsWith({ 'e2e-browser': null }), /e2e-browser/],
    ['required job failed', { ...GREEN_RUN, conclusion: 'failure' }, jobsWith({ backend: 'failure' }), /backend/],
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

// A fake `gh` and `git`. Each key is a prefix of the command line; a list
// answers one call after the other and repeats its last value.
function scenario(overrides = {}, args = {}) {
  const answers = {
    'git status --porcelain': '',
    'git branch --show-current': 'feat/x',
    'git rev-parse HEAD': HEAD,
    'git fetch': '',
    'git merge-base --is-ancestor': '',
    'git push': '',
    'gh pr list': [PR],
    'gh pr create': '',
    'gh pr view': [{ ...PR, state: 'MERGED', mergeCommit: { oid: MERGE } }],
    'gh pr merge': '',
    'gh api repos/{owner}/{repo}/actions/workflows/ci.yml/runs': [{ workflow_runs: [GREEN_RUN] }],
    'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: jobsWith() }],
    'gh api repos/{owner}/{repo}/commits/': [{ check_runs: [] }],
    'gh api repos/{owner}/{repo}/actions/workflows/deploy-check.yml/runs': [{ workflow_runs: [{ ...GREEN_RUN, id: 2 }] }],
    'gh api repos/{owner}/{repo}/actions/runs/2/jobs': [{ jobs: [{ id: 9, name: 'production', conclusion: 'success' }] }],
    'gh run view': 'log line',
    ...overrides,
  }
  const calls = []
  const lines = []
  let clock = 0
  const run = async (command, commandArgs) => {
    const line = [command, ...commandArgs].join(' ')
    calls.push(line)
    const key = Object.keys(answers).filter((prefix) => line.startsWith(prefix)).sort((a, b) => b.length - a.length)[0]
    if (!key) throw new Error(`unexpected command: ${line}`)
    let answer = answers[key]
    if (Array.isArray(answer)) answer = answer.length > 1 ? answer.shift() : answer[0]
    if (answer instanceof Error) throw answer
    if (key === 'gh pr list') return JSON.stringify(answer ? [answer].flat() : [])
    return typeof answer === 'string' ? answer : JSON.stringify(answer)
  }
  const promise = deliver(
    { worktree: 'C:/wt', title: 'feat: x', bodyFile: 'C:/b.md', acceptSonar: false, ...args },
    { run, log: (line) => lines.push(line), now: () => clock, sleep: async (ms) => { clock += ms } },
  )
  return { promise, calls, lines }
}

const merged = (calls) => calls.some((line) => line.startsWith('gh pr merge'))

test('deliver pushes, merges the verified commit and confirms its deployment', async () => {
  const { promise, calls } = scenario({ 'gh pr list': [null, PR] })
  assert.match(await promise, /^DELIVERED \| pr=7 \| merge=bbbbbbbb \| deploy=success/)
  assert.ok(calls.includes('git push -u origin HEAD:refs/heads/feat/x'))
  assert.ok(calls.some((line) => line.startsWith('gh pr create --base main --head feat/x --title feat: x --body-file C:/b.md')))
  assert.ok(calls.includes(`gh pr merge 7 --squash --match-head-commit ${HEAD}`))
  assert.ok(calls.every((line) => !/--force|--admin|--auto/.test(line)))
})

test('deliver waits for a run that is not registered yet, and survives a transient API error', async () => {
  const { promise } = scenario({
    'gh api repos/{owner}/{repo}/actions/workflows/ci.yml/runs': [
      { workflow_runs: [] }, new Error('HTTP 502'), { workflow_runs: [{ ...GREEN_RUN, status: 'in_progress' }] }, { workflow_runs: [GREEN_RUN] },
    ],
  })
  assert.match(await promise, /^DELIVERED/)
})

test('deliver stops before the merge whenever something is not proven', async () => {
  const ciRuns = 'gh api repos/{owner}/{repo}/actions/workflows/ci.yml/runs'
  const sonarFailed = { check_runs: [{ name: 'SonarCloud Code Analysis', status: 'completed', conclusion: 'failure' }] }
  for (const [name, overrides, args, reason] of [
    ['dirty tree', { 'git status --porcelain': '?? backend/new.py' }, {}, /new\.py/],
    ['on main', { 'git branch --show-current': 'main' }, {}, /main/],
    ['detached head', { 'git branch --show-current': '' }, {}, /branch/],
    ['old base', { 'git merge-base --is-ancestor': [new Error('exit 1')] }, {}, /origin\/main/],
    ['diverged remote', { 'git push': [new Error('rejected (non-fast-forward)')] }, {}, /non-fast-forward/],
    ['draft', { 'gh pr list': [{ ...PR, isDraft: true }] }, {}, /draft/],
    ['closed unmerged', { 'gh pr list': [{ ...PR, state: 'CLOSED' }] }, {}, /closed/],
    ['new pull request without text', { 'gh pr list': [null] }, { title: null }, /--title/],
    ['no run at all', { [ciRuns]: [{ workflow_runs: [] }] }, {}, /no CI run/],
    ['API down', { [ciRuns]: [new Error('HTTP 502')] }, {}, /502/],
    ['run never ends', { [ciRuns]: [{ workflow_runs: [{ ...GREEN_RUN, status: 'in_progress' }] }] }, {}, /deadline/],
    ['failed gate', { 'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: jobsWith({ backend: 'failure' }) }], [ciRuns]: [{ workflow_runs: [{ ...GREEN_RUN, conclusion: 'failure' }] }] }, {}, /backend/],
    ['Sonar failed', { 'gh api repos/{owner}/{repo}/commits/': [sonarFailed] }, {}, /Sonar/],
    ['main moved during CI', { 'git merge-base --is-ancestor': ['', new Error('exit 1')] }, {}, /origin\/main/],
  ]) {
    const { promise, calls } = scenario(overrides, args)
    await assert.rejects(promise, reason, name)
    assert.equal(merged(calls), false, name)
  }
})

test('deliver prints the last lines of a failed job', async () => {
  const { promise, lines } = scenario({
    'gh api repos/{owner}/{repo}/actions/workflows/ci.yml/runs': [{ workflow_runs: [{ ...GREEN_RUN, conclusion: 'failure' }] }],
    'gh api repos/{owner}/{repo}/actions/runs/1/jobs': [{ jobs: jobsWith({ backend: 'failure' }) }],
    'gh run view': Array.from({ length: 100 }, (_, index) => `line ${index}`).join('\n'),
  })
  await assert.rejects(promise)
  const printed = lines.join('\n').split('\n').filter((line) => line.startsWith('line '))
  assert.equal(printed.length, 40)
  assert.equal(printed.at(-1), 'line 99')
})

test('deliver merges over a Sonar failure only when the coordinator accepted it', async () => {
  const { promise } = scenario({
    'gh api repos/{owner}/{repo}/commits/': [{ check_runs: [{ name: 'SonarCloud Code Analysis', status: 'completed', conclusion: 'failure' }] }],
  }, { acceptSonar: true })
  assert.match(await promise, /^DELIVERED/)
})

test('a second run after the merge goes straight to the deployment', async () => {
  const { promise, calls } = scenario({
    'gh pr list': [{ ...PR, state: 'MERGED', mergeCommit: { oid: MERGE } }],
    // After a squash merge, main is never an ancestor of the branch.
    'git merge-base --is-ancestor': [new Error('exit 1')],
  })
  assert.match(await promise, /^DELIVERED/)
  assert.equal(calls.some((line) => line.startsWith('git push')), false)
  assert.equal(merged(calls), false)
})

test('deliver never reports an unproven deployment as a success', async () => {
  const deployRuns = 'gh api repos/{owner}/{repo}/actions/workflows/deploy-check.yml/runs'
  const superseded = scenario({ [deployRuns]: [{ workflow_runs: [{ ...GREEN_RUN, id: 2, conclusion: 'cancelled' }] }] })
  await assert.rejects(superseded.promise, /merged.*superseded/)
  const failed = scenario({
    [deployRuns]: [{ workflow_runs: [{ ...GREEN_RUN, id: 2, conclusion: 'failure' }] }],
    'gh api repos/{owner}/{repo}/actions/runs/2/jobs': [{ jobs: [{ id: 9, name: 'production', conclusion: 'failure' }] }],
  })
  await assert.rejects(failed.promise, /merged.*Deploy check.*failure/)
})
