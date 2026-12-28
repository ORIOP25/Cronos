import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import test from 'node:test'

import {
  ROOT,
  buildIndex,
  renderIndex,
  searchContext,
} from './agent-context.mjs'

// The index and the context CLI keep an agent on the right files without
// reading the whole repository. These tests are fast and read only the
// tracked production files: no network, no Docker, no database.

const SCRIPT = join(ROOT, 'scripts', 'agent-context.mjs')
const read = (path) => readFileSync(path.startsWith(ROOT) ? path : join(ROOT, path), 'utf8').replaceAll('\r\n', '\n')
const runCli = (...args) => spawnSync(process.execPath, [SCRIPT, ...args], {
  cwd: ROOT,
  encoding: 'utf8',
  timeout: 30000,
})
const index = buildIndex(ROOT)

test('buildIndex is deterministic and renders valid JSON', () => {
  const second = buildIndex(ROOT)
  assert.deepEqual(index, second)
  const rendered = renderIndex(index)
  assert.equal(typeof rendered, 'string')
  assert.ok(!rendered.includes('\r'))
  assert.deepEqual(JSON.parse(rendered), index)
})

test('routes cover every endpoint decorator, known routes and valid lines', () => {
  const endpointDir = join(ROOT, 'backend', 'app', 'api', 'v1', 'endpoints')
  const endpointFiles = readdirSync(endpointDir).filter((name) => name.endsWith('.py')).sort()
  let decorators = 0
  for (const file of endpointFiles) {
    const text = read(join(endpointDir, file))
    decorators += [...text.matchAll(/@\w+\.(?:get|post|put|patch|delete)\s*\(/g)].length
  }
  const endpointRoutes = index.routes.filter((route) => (
    route.file.startsWith('backend/app/api/v1/endpoints/')
  ))
  assert.equal(endpointRoutes.length, decorators, 'every endpoint decorator must be indexed')
  assert.ok(decorators > 100, `expected many endpoint routes, found ${decorators}`)

  const mainText = read('backend/app/main.py')
  const mainDecorators = [...mainText.matchAll(/@app\.(?:get|post|put|patch|delete)\s*\(/g)].length
  assert.equal(index.routes.filter((route) => route.file === 'backend/app/main.py').length, mainDecorators)

  const keys = new Set(index.routes.map((route) => `${route.method} ${route.path}`))
  for (const expected of [
    'GET /api/v1/foundation/status',
    'GET /api/v1/legal/status',
    'POST /api/v1/scheduler/generate',
    'POST /api/v1/occurrences/absence-period',
    'GET /health/live',
    'GET /',
  ]) {
    assert.ok(keys.has(expected), `missing route ${expected}`)
  }

  const methods = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
  for (const route of index.routes) {
    assert.ok(methods.has(route.method), `bad method: ${JSON.stringify(route)}`)
    assert.match(route.path, /^\//, `route path must start with /: ${route.path}`)
    assert.ok(!route.path.includes('//'), `route path has //: ${route.path}`)
    assert.ok(route.path === '/' || !route.path.endsWith('/'), `route path has trailing /: ${route.path}`)
    assert.match(route.handler, /^[A-Za-z_]\w*$/, `bad handler: ${route.handler}`)
    assert.ok(existsSync(join(ROOT, route.file)), `missing route file: ${route.file}`)
    assert.ok(Number.isInteger(route.line) && route.line > 0, `bad line: ${JSON.stringify(route)}`)
    const line = read(route.file).split('\n')[route.line - 1] ?? ''
    assert.match(line, new RegExp(`^(?:async\\s+)?def\\s+${route.handler}\\b`), `line ${route.file}:${route.line} is not def ${route.handler}`)
  }
})

test('tables include known models with valid file, line and columns', () => {
  const byTable = new Map(index.tables.map((entry) => [entry.table, entry]))
  for (const name of ['course', 'user', 'class', 'subject', 'lesson_occurrence', 'scheduler_lesson_v1']) {
    const entry = byTable.get(name)
    assert.ok(entry, `missing table ${name}`)
    assert.ok(entry.columns.length > 0, `table ${name} has no columns`)
    assert.ok(entry.columns.includes('id'), `table ${name} has no id column`)
  }
  assert.ok(byTable.get('course').columns.includes('name'))
  assert.ok(byTable.get('course').columns.includes('abbreviation'))
  assert.ok(byTable.get('lesson_occurrence').columns.includes('status'))

  const tableCount = ['backend/app/models.py', 'backend/app/scheduler/infrastructure/models.py']
    .reduce((total, file) => total + [...read(file).matchAll(/^\s+__tablename__\s*=\s*["']/gm)].length, 0)
  assert.equal(index.tables.length, tableCount, 'every __tablename__ in the model files must be indexed')

  for (const entry of index.tables) {
    assert.ok(existsSync(join(ROOT, entry.file)), `missing table file: ${entry.file}`)
    assert.ok(Number.isInteger(entry.line) && entry.line > 0, `bad table line: ${JSON.stringify(entry)}`)
    const line = read(entry.file).split('\n')[entry.line - 1] ?? ''
    assert.match(line, new RegExp(`^class\\s+${entry.model}\\b`), `line ${entry.file}:${entry.line} is not class ${entry.model}`)
    assert.ok(Array.isArray(entry.columns) && entry.columns.length > 0, `empty columns: ${entry.table}`)
    assert.equal(new Set(entry.columns).size, entry.columns.length, `duplicate columns: ${entry.table}`)
  }
})

test('symbols find known definitions with exact lines and no test files', () => {
  const courseSymbols = index.symbols['backend/app/services/course_service.py'] ?? []
  const createCourse = courseSymbols.find((symbol) => symbol.name === 'create_course')
  assert.ok(createCourse, 'missing create_course symbol')
  const courseLine = read('backend/app/services/course_service.py').split('\n')[createCourse.line - 1] ?? ''
  assert.match(courseLine, /\bdef\s+create_course\b/)

  const configSymbols = index.symbols['frontend/src/features/schoolConfig/SchoolConfigSections.jsx'] ?? []
  const calendarSection = configSymbols.find((symbol) => symbol.name === 'CalendarSection')
  assert.ok(calendarSection, 'missing CalendarSection symbol')
  const configLine = read('frontend/src/features/schoolConfig/SchoolConfigSections.jsx').split('\n')[calendarSection.line - 1] ?? ''
  assert.match(configLine, /\bCalendarSection\b/)

  assert.ok(Object.keys(index.symbols).length > 100)
  for (const file of Object.keys(index.symbols)) {
    assert.ok(!file.includes('__pycache__'), `cache file indexed: ${file}`)
    assert.ok(!file.includes('/assets/'), `asset file indexed: ${file}`)
    assert.ok(!file.includes('/test/') && !file.includes('/tests/'), `test file indexed: ${file}`)
    assert.ok(!/\.(test|spec)\.(js|jsx)$/.test(file), `test file indexed: ${file}`)
  }
})

test('features, errors and glossary are complete and every feature path exists', () => {
  assert.ok(index.features.length >= 14, `expected at least 14 features, found ${index.features.length}`)
  const ids = index.features.map((feature) => feature.id)
  assert.equal(new Set(ids).size, ids.length, 'feature ids must be unique')

  for (const feature of index.features) {
    assert.ok(feature.aliases.length > 0, `feature ${feature.id} has no aliases`)
    for (const list of ['files', 'tests', 'guides']) {
      for (const path of feature[list]) {
        assert.ok(
          existsSync(join(ROOT, path)),
          `feature ${feature.id} ${list} path does not exist: ${path}`,
        )
      }
    }
  }

  for (const code of ['grid_regeneration_blocked', 'authentication_required']) {
    const entry = index.errors[code]
    assert.ok(entry?.backend, `missing backend error ${code}`)
    assert.ok(entry?.frontend, `missing frontend error ${code}`)
  }
  assert.ok(index.errors.FOUNDATION_REQUIRED, 'missing FOUNDATION_REQUIRED error')
  assert.match(index.errors.FOUNDATION_REQUIRED.frontend, /^frontend\/src\/utils\/apiErrors\.js:\d+$/)

  const falta = index.glossary.find((term) => term.pt === 'Falta')
  assert.ok(falta, 'missing Falta glossary term')
  assert.equal(falta.en, 'Absence')
  assert.ok(index.glossary.length >= 20)
})

test('context search handles accents and returns the expected files', () => {
  const faltas = searchContext(index, ['faltas'])
  assert.ok(faltas.features.some((feature) => feature.id === 'faltas'), 'faltas feature not found')
  const faltaFiles = faltas.features.flatMap((feature) => feature.files)
  assert.ok(faltaFiles.includes('backend/app/api/v1/endpoints/occurrences.py'))
  assert.ok(faltas.routes.some((route) => route.path.startsWith('/api/v1/occurrences')))
  assert.ok(faltas.tables.some((entry) => entry.table === 'lesson_occurrence'))
  assert.ok(faltas.glossary.some((term) => term.pt === 'Falta' && term.en === 'Absence'))

  const progressao = searchContext(index, ['progressao'])
  assert.ok(progressao.features.some((feature) => feature.id === 'progressao'))
  assert.ok(progressao.features.flatMap((feature) => feature.files).includes('frontend/src/pages/Progression.jsx'))
  assert.ok(progressao.routes.some((route) => route.path === '/api/v1/progression'))
  assert.ok(progressao.glossary.some((term) => term.pt === 'Progressão'))

  const equipa = searchContext(index, ['equipa'])
  assert.ok(equipa.features.some((feature) => feature.id === 'equipa'))
  assert.ok(equipa.features.flatMap((feature) => feature.files).includes('frontend/src/pages/Members.jsx'))
  assert.ok(equipa.routes.some((route) => route.path.startsWith('/api/v1/members')))

  const regras = searchContext(index, ['regras'])
  assert.ok(regras.features.some((feature) => feature.id === 'regras'))
  assert.ok(regras.features.flatMap((feature) => feature.files).includes('frontend/src/pages/SchoolRules.jsx'))
  assert.ok(regras.routes.some((route) => route.path.startsWith('/api/v1/school-rules')))

  const sumarios = searchContext(index, ['sumarios'])
  assert.ok(sumarios.features.some((feature) => feature.id === 'sumarios'))
})

test('CLI context card is concise and lists the matches', () => {
  const result = runCli('faltas')
  assert.equal(result.status, 0, result.stderr)
  assert.match(result.stdout, /occurrences\.py/)
  assert.match(result.stdout, /lesson_occurrence/)
  assert.match(result.stdout, /Falta\s*→\s*Absence/)
  assert.ok(result.stdout.length < 8000, 'context card should stay concise')
  assert.ok(!result.stdout.includes('"routes"'), 'context card must not dump the whole index')

  const elsewhere = spawnSync(process.execPath, [SCRIPT, 'faltas'], {
    cwd: join(ROOT, 'frontend'),
    encoding: 'utf8',
    timeout: 30000,
  })
  assert.equal(elsewhere.status, 0, elsewhere.stderr)
  assert.match(elsewhere.stdout, /occurrences\.py/)
})

test('CLI tests recommends tests and commands with --compact', () => {
  const course = runCli('tests', 'backend/app/services/course_service.py')
  assert.equal(course.status, 0, course.stderr)
  assert.match(course.stdout, /backend\/tests\/integration\/committed\/test_courses_endpoints\.py/)
  assert.match(course.stdout, /node scripts\/test\.mjs integration --compact --/)
  assert.doesNotMatch(course.stdout, /frontend\/src\/test\//)
  assert.doesNotMatch(course.stdout, /--scope frontend/)

  const form = runCli('tests', 'frontend/src/components/Forms/CourseForm.jsx')
  assert.equal(form.status, 0, form.stderr)
  assert.match(form.stdout, /frontend\/src\/test\/CourseForm\.test\.jsx/)
  assert.match(form.stdout, /node scripts\/test\.mjs fast --compact --scope frontend --/)
  assert.doesNotMatch(form.stdout, /backend\/tests\//)
  assert.doesNotMatch(form.stdout, /--scope backend/)

  const availability = runCli('tests', 'frontend/src/pages/MyAvailability.jsx')
  assert.equal(availability.status, 0, availability.stderr)
  assert.match(availability.stdout, /frontend\/src\/test\/MyAvailability\.test\.jsx/)
  assert.match(availability.stdout, /node scripts\/test\.mjs fast --compact --scope frontend --/)
  assert.doesNotMatch(availability.stdout, /backend\/tests\//)
  assert.doesNotMatch(availability.stdout, /--scope backend/)
  assert.doesNotMatch(availability.stdout, /integration --compact/)

  const docs = runCli('tests', 'documentation/00_getting_started/PROJECT_OVERVIEW.md')
  assert.equal(docs.status, 0, docs.stderr)
  assert.match(docs.stdout, /Plano de CI\/testes/)
  assert.match(docs.stdout, /Sem testes diretamente ligados/)
})

test('CLI tests shortens long browser spec lists and keeps the changed alternative', () => {
  const course = runCli('tests', 'backend/app/services/course_service.py')
  assert.equal(course.status, 0, course.stderr)
  assert.match(course.stdout, /Browser specs: .*\.\.\. \(\+\d+ omitidos\)/)
  assert.match(course.stdout, /node scripts\/test\.mjs e2e --compact --changed/)
  assert.doesNotMatch(course.stdout, /node scripts\/test\.mjs e2e --compact -- e2e\//)
})

test('CLI with no arguments or help shows usage and exits 0', () => {
  for (const args of [[], ['--help'], ['help']]) {
    const result = runCli(...args)
    assert.equal(result.status, 0, result.stderr)
    assert.match(result.stdout, /Uso:/)
    assert.match(result.stdout, /agent-context\.mjs build/)
    assert.match(result.stdout, /agent-context\.mjs tests/)
    assert.match(result.stdout, /snapshot agent-index\.json/)
  }
})
