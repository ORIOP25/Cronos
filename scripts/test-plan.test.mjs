import assert from 'node:assert/strict'
import { globSync } from 'node:fs'
import test from 'node:test'
import { AREAS, FULL_PLAN, NIGHTLY_ONLY_SPECS, SMOKE_SPEC, planFor, specsIn } from './test-plan.mjs'

const specsOf = (area) => AREAS[area].specs

test('documentation and skills alone run no suite', () => {
  const plan = planFor({ changedPaths: ['documentation/x.md', '.agents/skills/y/SKILL.md', 'backend/README.md'] })
  assert.deepEqual(
    { backend: plan.backend, frontend: plan.frontend, runtime: plan.runtime, browser: plan.browser },
    { backend: false, frontend: false, runtime: false, browser: false },
  )
})

test('a page of one area runs the frontend gate and that area with the smoke journey', () => {
  const plan = planFor({ changedPaths: ['frontend/src/pages/Timesheets.jsx'] })
  assert.equal(plan.frontend, true)
  assert.equal(plan.backend, false)
  assert.equal(plan.runtime, false)
  assert.deepEqual(plan.browserSpecs, [...specsOf('operacoes'), SMOKE_SPEC].sort())
})

test('a shared frontend file runs everything', () => {
  const plan = planFor({ changedPaths: ['frontend/src/apiClient.js'] })
  assert.deepEqual({ ...plan, reason: undefined }, { ...FULL_PLAN, reason: undefined })
  assert.match(plan.reason, /frontend\/src\/apiClient\.js/)
})

test('a file that no rule knows runs everything and names the file', () => {
  const plan = planFor({ changedPaths: ['frontend/src/novapasta/x.jsx'] })
  assert.equal(plan.browserSpecs, 'all')
  assert.equal(plan.backend && plan.frontend && plan.runtime && plan.browser, true)
  assert.match(plan.reason, /frontend\/src\/novapasta\/x\.jsx/)
})

test('a scheduler engine change runs the backend and the runtime proof, not the browser', () => {
  const plan = planFor({ changedPaths: ['backend/app/scheduler/domain/constraint_policy.py'] })
  assert.equal(plan.backend, true)
  assert.equal(plan.runtime, true)
  assert.equal(plan.frontend, false)
  assert.equal(plan.browser, false)
})

test('a scheduler service behind the API runs the backend, the runtime proof and the timetable journeys', () => {
  const plan = planFor({ changedPaths: ['backend/app/services/schedule_service.py'] })
  assert.equal(plan.backend, true)
  assert.equal(plan.runtime, true)
  assert.deepEqual(plan.browserSpecs, [...specsOf('horarios'), SMOKE_SPEC].sort())
})

test('a scheduler engine test change runs the backend and the runtime proof only', () => {
  const plan = planFor({ changedPaths: ['backend/tests/unit/test_scheduler_typology_v1.py'] })
  assert.deepEqual(
    { backend: plan.backend, frontend: plan.frontend, runtime: plan.runtime, browser: plan.browser },
    { backend: true, frontend: false, runtime: true, browser: false },
  )
})

test('two areas run both sets of journeys once, with the smoke journey', () => {
  const plan = planFor({
    changedPaths: ['frontend/src/pages/Dashboard.jsx', 'backend/app/services/timesheet_service.py'],
  })
  assert.equal(plan.backend, true)
  assert.equal(plan.frontend, true)
  assert.deepEqual(plan.browserSpecs, [...new Set([...specsOf('dashboard'), ...specsOf('operacoes'), SMOKE_SPEC])].sort())
})

test('a changed browser spec runs that spec with the smoke journey', () => {
  const plan = planFor({ changedPaths: ['frontend/e2e/dashboard/dashboard.spec.js'] })
  assert.equal(plan.frontend, false)
  assert.deepEqual(plan.browserSpecs, ['e2e/dashboard/dashboard.spec.js', SMOKE_SPEC])
})

test('a red nightly run makes every plan complete', () => {
  const plan = planFor({ changedPaths: ['documentation/x.md'], nightlyGreen: false })
  assert.equal(plan.browserSpecs, 'all')
  assert.equal(plan.backend && plan.frontend && plan.runtime, true)
  assert.match(plan.reason, /noturna/)
})

test('an empty change set runs everything, because the diff could not be read', () => {
  assert.equal(planFor({ changedPaths: [] }).browserSpecs, 'all')
})

test('every browser spec belongs to an area, the smoke journey or the nightly-only list', () => {
  const owned = new Set([SMOKE_SPEC, ...NIGHTLY_ONLY_SPECS, ...Object.values(AREAS).flatMap((area) => area.specs)])
  const specs = globSync('e2e/**/*.spec.js', { cwd: new URL('../frontend/', import.meta.url) })
    .map((path) => path.replaceAll('\\', '/'))
  assert.ok(specs.length > 20)
  assert.deepEqual(specs.filter((spec) => !owned.has(spec)), [])
})

test('every browser fixture belongs to an area', () => {
  const fixtures = globSync('e2e/fixtures/*', { cwd: new URL('../frontend/', import.meta.url) })
    .map((path) => `frontend/${path.replaceAll('\\', '/')}`)
  assert.ok(fixtures.length > 0)
  assert.deepEqual(fixtures.filter((path) => planFor({ changedPaths: [path] }).browserSpecs === 'all'), [])
})

test('every area spec exists', () => {
  const specs = new Set(globSync('e2e/**/*.spec.js', { cwd: new URL('../frontend/', import.meta.url) })
    .map((path) => path.replaceAll('\\', '/')))
  const listed = [SMOKE_SPEC, ...NIGHTLY_ONLY_SPECS, ...Object.values(AREAS).flatMap((area) => area.specs)]
  assert.deepEqual(listed.filter((spec) => !specs.has(spec)), [])
})

test('a shared stylesheet runs the frontend gate and the smoke journey only', () => {
  const plan = planFor({ changedPaths: ['frontend/src/styles/smart-table.css'] })
  assert.equal(plan.frontend, true)
  assert.equal(plan.backend, false)
  assert.deepEqual(plan.browserSpecs, [SMOKE_SPEC])
})

test('an area stylesheet runs the journeys of that area', () => {
  assert.deepEqual(planFor({ changedPaths: ['frontend/src/styles/dashboard.css'] }).browserSpecs,
    [...specsOf('dashboard'), SMOKE_SPEC].sort())
})

test('a script test runs the frontend job, which owns test:scripts', () => {
  const plan = planFor({ changedPaths: ['scripts/test.test.mjs', 'frontend/scripts/edge-worker.test.mjs'] })
  assert.deepEqual(
    { backend: plan.backend, frontend: plan.frontend, runtime: plan.runtime, browser: plan.browser },
    { backend: false, frontend: true, runtime: false, browser: false },
  )
})

test('the local agent scripts, which CI never runs, run only the frontend job that tests them', () => {
  const plan = planFor({ changedPaths: ['scripts/delegate-opencode.mjs', 'scripts/deliver-pr.mjs'] })
  assert.deepEqual(
    { backend: plan.backend, frontend: plan.frontend, runtime: plan.runtime, browser: plan.browser },
    { backend: false, frontend: true, runtime: false, browser: false },
  )
})

test('a script that CI runs, such as this planner, runs everything', () => {
  assert.equal(planFor({ changedPaths: ['scripts/test-plan.mjs'] }).browserSpecs, 'all')
})

test('the privacy maintenance task runs the backend and the browser job that proves the production image', () => {
  const plan = planFor({ changedPaths: ['backend/scripts/privacy.py'] })
  assert.equal(plan.backend, true)
  assert.deepEqual(plan.browserSpecs, [SMOKE_SPEC])
})

test('the reason names the areas and the jobs', () => {
  assert.equal(planFor({ changedPaths: ['frontend/src/pages/Timesheets.jsx'] }).reason, 'frontend + browser: operacoes')
  assert.equal(planFor({ changedPaths: ['documentation/x.md'] }).reason, 'nenhum job: só documentação')
})

test('error_catalog.py runs only the backend job', () => {
  const plan = planFor({ changedPaths: ['backend/app/core/error_catalog.py'] })
  assert.deepEqual(
    { backend: plan.backend, frontend: plan.frontend, runtime: plan.runtime, browser: plan.browser },
    { backend: true, frontend: false, runtime: false, browser: false },
  )
  assert.deepEqual(plan.browserSpecs, [])
})

test('exceptions.py still triggers the full CI plan', () => {
  const plan = planFor({ changedPaths: ['backend/app/core/exceptions.py'] })
  assert.equal(plan.browserSpecs, 'all')
  assert.equal(plan.backend && plan.frontend && plan.runtime && plan.browser, true)
})

test('school_acceptance.py runs only the backend job', () => {
  const plan = planFor({ changedPaths: ['backend/scripts/school_acceptance.py'] })
  assert.deepEqual(
    { backend: plan.backend, frontend: plan.frontend, runtime: plan.runtime, browser: plan.browser },
    { backend: true, frontend: false, runtime: false, browser: false },
  )
  assert.deepEqual(plan.browserSpecs, [])
})

test('availability grid marks runs the availability area instead of everything', () => {
  const plan = planFor({ changedPaths: ['backend/app/services/availability_grid_marks.py'] })
  assert.equal(plan.backend, true)
  assert.equal(plan.frontend, false)
  assert.notEqual(plan.browserSpecs, 'all')
  assert.match(plan.reason, /catalogo/)
})

test('a building screen change runs the multi-building browser journey in catalogo', () => {
  const plan = planFor({ changedPaths: ['frontend/src/features/schoolConfig/SchoolConfigSections.jsx'] })
  assert.equal(plan.backend, false)
  assert.equal(plan.frontend, true)
  assert.ok(plan.browserSpecs.includes('e2e/config/buildings.spec.js'))
  assert.match(plan.reason, /catalogo/)
})

test('a building backend change runs the catalogo area instead of everything', () => {
  for (const path of [
    'backend/app/services/building_service.py',
    'backend/app/api/v1/endpoints/buildings.py',
  ]) {
    const plan = planFor({ changedPaths: [path] })
    assert.equal(plan.backend, true)
    assert.equal(plan.frontend, false)
    assert.notEqual(plan.browserSpecs, 'all')
    assert.ok(plan.browserSpecs.includes('e2e/config/buildings.spec.js'))
    assert.match(plan.reason, /catalogo/)
  }
})

test('a roles or meetings backend change runs the catalogo area instead of everything', () => {
  for (const path of [
    'backend/app/services/role_service.py',
    'backend/app/services/meeting_service.py',
    'backend/app/api/v1/endpoints/roles.py',
    'backend/app/api/v1/endpoints/meetings.py',
  ]) {
    const plan = planFor({ changedPaths: [path] })
    assert.equal(plan.backend, true)
    assert.equal(plan.frontend, false)
    assert.notEqual(plan.browserSpecs, 'all')
    assert.match(plan.reason, /catalogo/)
  }
})

test('the roles screens feature runs the catalogo area instead of everything', () => {
  const plan = planFor({ changedPaths: ['frontend/src/features/roles/data.js'] })
  assert.equal(plan.backend, false)
  assert.equal(plan.frontend, true)
  assert.notEqual(plan.browserSpecs, 'all')
  assert.match(plan.reason, /catalogo/)
})

test('the roles browser journey in e2e/roles runs with the catalogo area', () => {
  const plan = planFor({ changedPaths: ['frontend/src/features/roles/data.js'] })
  assert.ok(specsOf('catalogo').includes('e2e/roles/roles.spec.js'))
  assert.ok(plan.browserSpecs.includes('e2e/roles/roles.spec.js'))
})

test('the shared week grid changes run the timetable area instead of everything', () => {
  for (const path of [
    'frontend/src/components/WeekGrid.jsx',
    'frontend/src/utils/weekGridModel.js',
  ]) {
    const plan = planFor({ changedPaths: [path] })
    assert.equal(plan.backend, false)
    assert.equal(plan.frontend, true)
    assert.notEqual(plan.browserSpecs, 'all')
    assert.match(plan.reason, /horarios/)
  }
})

test('availability proposal services run the catalogo area instead of everything', () => {
  for (const path of [
    'backend/app/services/availability_proposal_import.py',
    'backend/app/services/availability_proposal_policy.py',
  ]) {
    const plan = planFor({ changedPaths: [path] })
    assert.equal(plan.backend, true)
    assert.equal(plan.frontend, false)
    assert.notEqual(plan.browserSpecs, 'all')
    assert.match(plan.reason, /catalogo/)
  }
})

test('specsIn discovers sorted POSIX spec paths and fails fast on missing directories', () => {
  const expected = globSync('e2e/scheduler/*.spec.js', { cwd: new URL('../frontend/', import.meta.url) })
    .map((path) => path.replaceAll('\\', '/'))
    .sort()
  assert.ok(expected.length >= 3)
  assert.deepEqual(specsIn('e2e/scheduler'), expected)
  for (const spec of expected) {
    assert.ok(AREAS.horarios.specs.includes(spec))
  }
  assert.throws(() => specsIn('e2e/does-not-exist'), { code: 'ENOENT' })
})
