import assert from 'node:assert/strict'
import test from 'node:test'
import { billedMinutes, collectMonth, forecast, isBilled, runMinutes, shouldThrottle, workflowLabel } from './ci-minutes.mjs'

const job = (seconds, conclusion = 'success') => ({
  conclusion,
  started_at: '2026-11-03T10:00:00Z',
  completed_at: new Date(Date.parse('2026-11-03T10:00:00Z') + seconds * 1000).toISOString(),
})

test('GitHub bills each job rounded up to the whole minute', () => {
  assert.equal(billedMinutes(job(61)), 2)
  assert.equal(billedMinutes(job(60)), 1)
  assert.equal(billedMinutes(job(1)), 1)
})

test('a skipped or unfinished job costs nothing', () => {
  assert.equal(billedMinutes(job(0, 'skipped')), 0)
  assert.equal(billedMinutes({ conclusion: null, started_at: '2026-11-03T10:00:00Z', completed_at: null }), 0)
})

test('the forecast extends the daily pace to the whole month', () => {
  assert.deepEqual(forecast({ minutes: 1400, now: new Date('2026-11-12T12:00:00Z') }), {
    minutes: 1400, day: 12, daysInMonth: 30, perDay: 117, projected: 3500,
  })
})

test('a private repository on pace for more than 2 700 minutes throttles the scheduled runs', () => {
  assert.equal(shouldThrottle({ projected: 3500, isPrivate: true }), true)
  assert.equal(shouldThrottle({ projected: 2700, isPrivate: true }), false)
})

test('a public repository never throttles, because its standard runners are free', () => {
  assert.equal(shouldThrottle({ projected: 9000, isPrivate: false }), false)
})

test('the month total sums the billed jobs of every run created this month', async () => {
  const responses = {
    '/repos/o/r': { private: true },
    '/repos/o/r/actions/runs?created=%3E%3D2026-11-01&per_page=100&page=1': {
      workflow_runs: [{ id: 1, name: 'CI' }, { id: 2, name: 'Deploy check' }],
    },
    '/repos/o/r/actions/runs?created=%3E%3D2026-11-01&per_page=100&page=2': { workflow_runs: [] },
    '/repos/o/r/actions/runs/1/jobs?filter=all&per_page=100': { jobs: [job(61), job(0, 'skipped'), job(300)] },
    '/repos/o/r/actions/runs/2/jobs?filter=all&per_page=100': { jobs: [job(90)] },
    '/search/issues?q=repo%3Ao%2Fr%20is%3Apr%20is%3Amerged%20merged%3A%3E%3D2026-11-01&per_page=1': { total_count: 4 },
  }
  const fetchImpl = async (url) => {
    const path = url.replace('https://api.github.com', '')
    if (!(path in responses)) throw new Error(`unexpected request ${path}`)
    return Response.json(responses[path])
  }
  const month = await collectMonth({ repo: 'o/r', token: 't', now: new Date('2026-11-03T12:00:00Z'), fetchImpl })
  assert.deepEqual(month, {
    isPrivate: true,
    minutes: 9,
    runs: 2,
    byWorkflow: { CI: 7, 'Deploy check': 2 },
    mergedPullRequests: 4,
  })
})

test('a rerun bills its new attempts, and never the jobs that GitHub copies into them', () => {
  const first = { name: 'backend', ...job(61) }
  const second = { name: 'e2e-browser', ...job(300, 'failure') }
  const rerun = { ...second, started_at: '2026-11-01T11:00:00Z', completed_at: '2026-11-01T11:04:30Z', conclusion: 'success' }
  assert.equal(runMinutes([first, second, { ...first }, rerun]), 2 + 5 + 5)
})

test('Dependabot update jobs are free on standard runners, but other dynamic runs are billed', () => {
  assert.equal(isBilled({ path: 'dynamic/dependabot/dependabot-updates' }), false)
  assert.equal(isBilled({ path: 'dynamic/github-code-scanning/codeql' }), true)
  assert.equal(isBilled({ path: '.github/workflows/ci.yml' }), true)
  assert.equal(isBilled({}), true)
})

test('a failed request fails the report instead of lowering the total', async () => {
  const fetchImpl = async (url) => {
    if (url.includes('/jobs?')) return new Response('', { status: 502 })
    if (url.endsWith('&page=1')) return Response.json({ workflow_runs: [{ id: 1, name: 'CI' }] })
    return Response.json({ private: true, workflow_runs: [] })
  }
  await assert.rejects(collectMonth({ repo: 'o/r', token: 't', fetchImpl }), /502/)
})

test('the report prints only fixed workflow labels, never text from the API', () => {
  assert.equal(workflowLabel({ name: 'Deploy check', path: '.github/workflows/deploy-check.yml' }), 'Deploy check')
  assert.equal(workflowLabel({ name: 'CI\n::error::fake', path: '.github/workflows/x.yml' }), 'Outro')
  assert.equal(workflowLabel({ name: 'pip in /backend for filelock', path: 'dynamic/dependabot/dependabot-updates' }), 'Dependabot')
})
