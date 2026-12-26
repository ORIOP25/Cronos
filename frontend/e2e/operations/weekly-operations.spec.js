import { expect, test } from '@playwright/test'
import { formatDateLong } from '../../src/utils/formatUtils.js'
import { getLessonLogStatus } from '../../src/utils/presentation.js'
import {
  allowApiFailure,
  attachRuntimeGuards,
  goTo,
  loginAsAdminReal,
  loginAsTeacherReal,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  generateAndApproveThroughUi,
  getNormalRoomTypeId,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10)
const isApi = (response, path, method) => new URL(response.url()).pathname === `/api/v1/${path}`
  && response.request().method() === method

// Keep only lessons that end well after now: with lesson logs off, a lesson that has ended counts
// automatically and leaves the planned state, and the published period can start today.
// Leave out lessons with a record: on a Friday the only lesson left in the week can be the
// one that an earlier test reported as an absence.
const LESSON_MARGIN_MS = 30 * 60 * 1000
async function firstPublishedWeek(page, horizon) {
  const after = Date.now() + LESSON_MARGIN_MS
  for (let weekStart = horizon.min_week_start; weekStart <= horizon.hard_end_date; weekStart = addDays(weekStart, 7)) {
    const rows = (await apiRequest(page, 'GET', `/schedule/week?week_start=${weekStart}`))
      .filter((row) => row.scheduler_lesson_id && Date.parse(row.ends_at) > after
        && !row.lesson_log_status)
    if (rows.length) return { weekStart, rows: [...rows].sort((a, b) => Date.parse(a.ends_at) - Date.parse(b.ends_at)) }
  }
  throw new Error('The published CI schedule has no lessons for the teacher')
}

async function openTeacherWeek(page, horizon, weekStart) {
  await goTo(page, '/my-schedules')
  await expect(page.getByRole('heading', { name: 'Meus horários', exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Horário semanal', exact: true })).toBeVisible()
  await expect(page.getByText('Ainda sem horário publicado', { exact: true })).toHaveCount(0)
  let visibleWeek = horizon.week_start_recommended
  const direction = visibleWeek > weekStart ? 'Semana anterior' : 'Próxima semana'
  while (visibleWeek !== weekStart) {
    const requested = addDays(visibleWeek, direction === 'Semana anterior' ? -7 : 7)
    const loaded = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/v1/schedule/week'
      && new URL(response.url()).searchParams.get('week_start') === requested)
    await page.getByRole('button', { name: direction, exact: true }).click()
    expect((await loaded).status()).toBe(200)
    visibleWeek = requested
  }
}

// The teacher's grid names the class. The same subject can repeat in a week:
// match the lesson's own interval, class and date.
async function openLessonRecord(page, row, status) {
  const cells = page.getByRole('table', { name: 'Grelha semanal de horários', exact: true })
    .getByRole('gridcell', { name: `${row.subject.name}, ${row.class_info.name}, ${row.room.name}, ${status}`, exact: true })
  await expect(cells.first()).toBeVisible()
  const interval = `${row.timeslot.start_time} – ${row.timeslot.end_time}`
  for (const cell of await cells.all()) {
    await cell.getByRole('button', { name: `Abrir registo de ${row.subject.name}`, exact: true }).click()
    const dialog = page.getByRole('dialog')
    const text = await dialog.innerText()
    if (text.includes(interval) && text.includes(row.class_info.name) && text.includes(formatDateLong(row.date))) return dialog
    await dialog.getByRole('button', { name: 'Cancelar', exact: true }).click()
    await expect(dialog).toBeHidden()
  }
  throw new Error(`Lesson ${row.scheduler_lesson_id} is not visible in the week grid`)
}

async function decideGap(page, occurrence) {
  const dialog = page.getByRole('dialog')
  // A lesson that has not ended cannot be decided as given.
  await expect(dialog.getByRole('button', { name: 'Dada', exact: true })).toBeDisabled()
  await dialog.getByRole('button', { name: 'Furo', exact: true }).click()
  await expect(dialog.getByRole('button', { name: 'Confirmar decisão', exact: true })).toBeDisabled()
  await dialog.getByLabel('Confirmo esta decisão operacional para a ocorrência selecionada.', { exact: true }).check()
  const decided = page.waitForResponse((response) => isApi(response, `occurrences/${occurrence.id}`, 'PATCH'))
  await dialog.getByRole('button', { name: 'Confirmar decisão', exact: true }).click()
  const response = await decided
  expect(response.status()).toBe(200)
  expect(response.request().postDataJSON()).toEqual({
    status: 'GAP', version: occurrence.version, substitute_teacher_id: null, substitute_subject_id: null,
  })
  await expect(page.getByText('Decisão registada.', { exact: true })).toBeVisible()
}

test('teacher records an occurrence in advance and the admin decides it once', async ({ page, browser }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  await loginAsAdminReal(page)
  await goTo(page, '/dashboard')
  await seedMinimalSchedulerInputs(page)
  await generateAndApproveThroughUi(page)

  const teacherContext = await browser.newContext()
  try {
    const teacherPage = await teacherContext.newPage()
    attachRuntimeGuards(teacherPage)
    await loginAsTeacherReal(teacherPage)
    const horizon = await apiRequest(teacherPage, 'GET', '/schedule/me/horizon')
    const week = await firstPublishedWeek(teacherPage, horizon)
    const weekPath = `/schedule/week?week_start=${week.weekStart}`
    const lesson = week.rows[0]
    const debtsBefore = await apiRequest(page, 'GET', '/occurrences/debts')
    const writes = []
    teacherPage.on('request', (request) => {
      if (new URL(request.url()).pathname.startsWith('/api/v1/') && request.method() !== 'GET') writes.push(request.method())
    })

    await test.step('teacher cannot execute a lesson before the lessons end', async () => {
      await openTeacherWeek(teacherPage, horizon, week.weekStart)
      const dialog = await openLessonRecord(teacherPage, lesson, 'Planeado')
      await expect(dialog.getByText(
        'Só pode concluir esta aula depois do seu término. Pode preencher o sumário e criar ocorrência antecipadamente.',
        { exact: true },
      )).toBeVisible()
      await dialog.getByLabel('Sumário', { exact: true }).fill('CI: aula ainda por dar.')
      await expect(dialog.getByRole('button', { name: 'Aula dada', exact: true })).toBeDisabled()
      await dialog.getByRole('button', { name: 'Cancelar', exact: true }).click()
      await expect(teacherPage.getByRole('dialog')).toHaveCount(0)
      expect(writes).toEqual([])
    })

    let occurrence
    await test.step('teacher creates the occurrence in advance through the lesson dialog', async () => {
      const dialog = await openLessonRecord(teacherPage, lesson, 'Planeado')
      await dialog.getByLabel('Sumário', { exact: true }).fill('CI: falta prevista.')
      await dialog.getByRole('button', { name: 'Criar ocorrência', exact: true }).click()
      await expect(dialog.getByText('Criar ocorrência?', { exact: true })).toBeVisible()
      const saved = teacherPage.waitForResponse((response) => isApi(response, `schedule/lessons/${lesson.scheduler_lesson_id}/log`, 'PUT'))
      await dialog.getByRole('button', { name: 'Sim, criar ocorrência', exact: true }).click()
      const response = await saved
      expect(response.status()).toBe(200)
      expect(response.request().postDataJSON()).toEqual({ status: 'OCCURRENCE', summary: 'CI: falta prevista.', notes: '' })
      await expect(teacherPage.getByText('Registo guardado.', { exact: true })).toBeVisible()
      await expect(dialog).toBeHidden()

      const row = (await apiRequest(teacherPage, 'GET', weekPath)).find((item) => item.scheduler_lesson_id === lesson.scheduler_lesson_id)
      expect(row).toMatchObject({ lesson_log_status: 'OCCURRENCE', can_complete: false })
      occurrence = await apiRequest(page, 'GET', `/occurrences/${row.occurrence_id}`)
      expect(occurrence).toMatchObject({ operational_state: 'OPEN_PENDING', decided_at: null })
      // A pending occurrence creates no debt before the admin decides it.
      expect(await apiRequest(page, 'GET', '/occurrences/debts')).toEqual(debtsBefore)
    })

    await test.step('admin decides the gap once and it moves to the history', async () => {
      await goTo(page, `/absences?occurrence_id=${occurrence.id}`)
      await decideGap(page, occurrence)
      const gap = await apiRequest(page, 'GET', `/occurrences/${occurrence.id}`)
      expect(gap).toMatchObject({ id: occurrence.id, operational_state: 'DECIDED_GAP' })
      const debtsAfter = await apiRequest(page, 'GET', '/occurrences/debts')
      expect(debtsAfter.total_hours_owed).toBeGreaterThan(debtsBefore.total_hours_owed)

      // A decided occurrence offers no second decision; it is only listed in the history.
      await page.reload()
      await expect(page.getByRole('heading', { name: 'Faltas e Ocorrências', exact: true })).toBeVisible()
      await expect(page.getByRole('dialog')).toHaveCount(0)
      await goTo(page, '/absences?tab=historical')
      await expect(page.getByText('Furo', { exact: true }).first()).toBeVisible()
      expect(await apiRequest(page, 'GET', `/occurrences/${occurrence.id}`)).toEqual(gap)
      expect(await apiRequest(page, 'GET', '/occurrences/debts')).toEqual(debtsAfter)
    })

    await test.step('teacher sees the occurrence in the published week', async () => {
      await openTeacherWeek(teacherPage, horizon, week.weekStart)
      const row = (await apiRequest(teacherPage, 'GET', weekPath)).find((item) => item.scheduler_lesson_id === lesson.scheduler_lesson_id)
      expect(row).toMatchObject({ occurrence_id: occurrence.id, occurrence_status: 'GAP' })
      await expect(teacherPage.getByRole('table', { name: 'Grelha semanal de horários', exact: true })
        .getByRole('gridcell', { name: `${lesson.subject.name}, ${lesson.class_info.name}, ${lesson.room.name}, ${getLessonLogStatus('OCCURRENCE').label}`, exact: true })
        .first()).toBeVisible()
    })
  } finally {
    await teacherContext.close()
  }
})

const SUBSTITUTE_FIXTURE = {
  subjectName: 'E2E Substitute Subject',
  moduleNames: ['E2E Substitute Module A', 'E2E Substitute Module B'],
  moduleCodes: ['E2E-SUB-1', 'E2E-SUB-2'],
}

async function ensureSubstituteSubject(page) {
  const subjects = await apiRequest(page, 'GET', '/subjects/')
  const existing = subjects.find((subject) => subject.name === SUBSTITUTE_FIXTURE.subjectName)
  const existingByName = new Map((existing?.modules || []).map((module) => [module.name, module]))
  const modules = SUBSTITUTE_FIXTURE.moduleNames.map((name, order) => ({
    ...(existingByName.get(name)?.id ? { id: existingByName.get(name).id } : {}),
    name,
    code: SUBSTITUTE_FIXTURE.moduleCodes[order],
    hours_total: 2,
    order,
  }))
  const payload = {
    name: SUBSTITUTE_FIXTURE.subjectName,
    room_type_id: await getNormalRoomTypeId(page),
    modules,
  }
  if (existing) await apiRequest(page, 'PATCH', `/subjects/${existing.id}`, payload)
  else await apiRequest(page, 'POST', '/subjects/', payload)
  const refreshed = await apiRequest(page, 'GET', '/subjects/')
  const saved = refreshed.find((subject) => subject.name === SUBSTITUTE_FIXTURE.subjectName)
  if (!saved) throw new Error(`Substitute fixture subject not found: ${SUBSTITUTE_FIXTURE.subjectName}`)
  const moduleByName = new Map(saved.modules.map((module) => [module.name, module]))
  return {
    id: saved.id,
    modules: SUBSTITUTE_FIXTURE.moduleNames.map((name) => moduleByName.get(name)),
  }
}

async function firstFutureLessonOfSubject(page, classId, subjectId, teacherId) {
  const after = Date.now() + LESSON_MARGIN_MS
  const monday = new Date()
  monday.setHours(12, 0, 0, 0)
  monday.setDate(monday.getDate() - ((monday.getDay() + 6) % 7))
  for (let week = 0; week < 12; week += 1) {
    const start = new Date(monday)
    start.setDate(start.getDate() + week * 7)
    const weekStart = start.toISOString().slice(0, 10)
    const rows = await apiRequest(page, 'GET', `/schedule/week?class_id=${classId}&week_start=${weekStart}`)
    const row = rows.find((item) => item.scheduler_lesson_id
      && item.subject?.id === subjectId
      && item.teacher?.id === teacherId
      && Date.parse(item.ends_at) > after
      && !item.lesson_log_status)
    if (row) return { weekStart, row }
  }
  throw new Error('The published schedule has no future substitute-subject lesson for the planned teacher.')
}

// Runs after the test above, on the schedule it published (the file runs in order).
test('with lesson logs off the approvals menu goes away and a lesson cannot be logged', async ({ page, browser }) => {
  test.setTimeout(180_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 409, url: '/log' })
  await loginAsAdminReal(page)
  await goTo(page, '/dashboard')
  const menu = page.getByRole('navigation', { name: 'Navegação da aplicação' })
  await expect(menu.getByRole('link', { name: 'Aprovação de aulas', exact: true })).toBeVisible()

  const teacherContext = await browser.newContext()
  try {
    const teacherPage = await teacherContext.newPage()
    attachRuntimeGuards(teacherPage)
    allowApiFailure(teacherPage, { status: 409, url: '/log' })
    await loginAsTeacherReal(teacherPage)
    const horizon = await apiRequest(teacherPage, 'GET', '/schedule/me/horizon')
    const week = await firstPublishedWeek(teacherPage, horizon)
    const lesson = week.rows.at(-1)

    try {
      await goTo(page, '/config')
      await page.getByRole('tab', { name: 'Sumários e aprovação', exact: true }).click()
      const saved = page.waitForResponse((response) => isApi(response, 'school/settings/', 'POST'))
      const logsSwitch = page.getByLabel('Sumários no Cronos', { exact: true })
      await logsSwitch.click()
      await expect(logsSwitch).not.toBeChecked()
      expect((await saved).status()).toBe(200)
      await expect(page.getByLabel('Aprovação de aulas', { exact: true })).toBeDisabled()
      await expect(menu.getByRole('link', { name: 'Aprovação de aulas', exact: true })).toHaveCount(0)

      await openTeacherWeek(teacherPage, horizon, week.weekStart)
      const dialog = await openLessonRecord(teacherPage, lesson, 'Planeado')
      await expect(dialog.getByText('Os sumários estão desligados nesta escola. Só pode comunicar uma falta.', { exact: true })).toBeVisible()
      await expect(dialog.getByRole('button', { name: 'Aula dada', exact: true })).toHaveCount(0)
      await dialog.getByRole('button', { name: 'Cancelar', exact: true }).click()

      await expect(apiRequest(teacherPage, 'PUT', `/schedule/lessons/${lesson.scheduler_lesson_id}/log`,
        { status: 'COMPLETED', summary: 'CI', notes: '' })).rejects.toThrow('lesson_logs_disabled')
    } finally {
      await apiRequest(page, 'POST', '/school/settings/', { lesson_logs_enabled: true, lesson_approval_enabled: true })
    }
    await page.reload()
    await expect(menu.getByRole('link', { name: 'Aprovação de aulas', exact: true })).toBeVisible()
  } finally {
    await teacherContext.close()
  }
})

test('admin accepts a colleague of the same subject as substitute and reads the reason', async ({ page }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  await loginAsAdminReal(page)
  await goTo(page, '/dashboard')

  let seeded = false
  let classId
  let subject
  let linked = false
  let colleague
  let teacherMemberId
  let originalSubjectIds
  try {
    const classroom = await seedMinimalSchedulerInputs(page)
    seeded = true
    classId = classroom.id
    subject = await ensureSubstituteSubject(page)

    const classLinks = await apiRequest(page, 'GET', `/classes/${classId}/subjects`)
    const plannedTeacherId = classLinks.subjects.find((link) => link.teacher_id)?.teacher_id
    if (!plannedTeacherId) throw new Error('The seeded class has no assigned teacher.')

    const teacherEmail = process.env.E2E_CLERK_TEACHER_EMAIL
    const members = await apiRequest(page, 'GET', '/members')
    const teacherMember = members.items.find(
      (item) => item.email?.toLowerCase() === teacherEmail?.toLowerCase(),
    )
    if (!teacherMember) throw new Error(`Prepared E2E teacher member not found: ${teacherEmail}`)
    teacherMemberId = teacherMember.id
    originalSubjectIds = [...(teacherMember.subject_ids || [])]
    await apiRequest(page, 'PATCH', `/members/${teacherMemberId}`, {
      subject_ids: Array.from(new Set([...originalSubjectIds, subject.id])),
      lock_version: teacherMember.lock_version,
    })

    colleague = await apiRequest(page, 'POST', '/members', {
      organization_display_name: 'E2E Substitute Colleague',
      email: `e2e-substitute-${Date.now().toString(36)}@example.com`,
      capabilities: ['teacher'],
      teacher_access_mode: 'scheduler_only',
      subject_ids: [subject.id],
    })
    if (!colleague.teacher_id) throw new Error('The colleague member has no teacher profile.')

    const currentLinks = await apiRequest(page, 'GET', `/classes/${classId}/subjects`)
    if (!currentLinks.subjects.some((link) => link.subject_id === subject.id)) {
      await apiRequest(page, 'POST', `/classes/${classId}/subjects`, { subject_id: subject.id })
    }
    linked = true
    await apiRequest(page, 'PATCH', `/classes/${classId}/subjects/${subject.id}`, {
      teacher_id: plannedTeacherId,
      module_ids: subject.modules.map((module) => module.id),
      modules: subject.modules.map((module, index) => ({
        module_id: module.id,
        teacher_id: index === 0 ? plannedTeacherId : colleague.teacher_id,
      })),
    })

    await apiRequest(page, 'POST', '/school/settings/', {
      lesson_logs_enabled: true,
      lesson_approval_enabled: true,
    })
    await generateAndApproveThroughUi(page)

    const { weekStart, row: lesson } = await firstFutureLessonOfSubject(
      page, classId, subject.id, plannedTeacherId,
    )
    await apiRequest(page, 'PUT', `/schedule/lessons/${lesson.scheduler_lesson_id}/log`, {
      status: 'OCCURRENCE',
      summary: 'CI: falta para substituição.',
      notes: '',
    })
    const weekRows = await apiRequest(page, 'GET', `/schedule/week?class_id=${classId}&week_start=${weekStart}`)
    const occurrenceId = weekRows.find(
      (row) => row.scheduler_lesson_id === lesson.scheduler_lesson_id,
    )?.occurrence_id
    if (!occurrenceId) throw new Error('The created absence is missing from the published week.')

    const recommendations = await apiRequest(
      page, 'GET', `/occurrences/${occurrenceId}/substitutes/recommendations`,
    )
    const candidate = recommendations.find((item) => item.teacher_id === colleague.teacher_id
      && item.subject_id === subject.id)
    expect(candidate, `missing colleague recommendation: ${JSON.stringify(recommendations)}`).toBeTruthy()
    expect(candidate).toMatchObject({
      teacher_id: colleague.teacher_id,
      subject_id: subject.id,
      subject_name: SUBSTITUTE_FIXTURE.subjectName,
    })
    expect(candidate.justification).toEqual(expect.any(String))
    expect(candidate.justification.length).toBeGreaterThan(0)
    const occurrence = await apiRequest(page, 'GET', `/occurrences/${occurrenceId}`)

    await goTo(page, `/absences?occurrence_id=${occurrenceId}`)
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'Substituída', exact: true }).click()
    const select = dialog.getByLabel('Candidato recomendado', { exact: true })
    const candidateLabel = `${candidate.teacher_name} — ${candidate.subject_name}`
    await expect(select.locator('option', { hasText: candidateLabel })).toHaveCount(1)
    await select.selectOption({ label: candidateLabel })
    await expect(select).toHaveAttribute('aria-describedby', 'substituteRecommendationReason')
    const reason = dialog.locator('#substituteRecommendationReason')
    await expect(reason).toBeVisible()
    await expect(reason).toHaveText(candidate.justification)

    await dialog.getByLabel('Confirmo esta decisão operacional para a ocorrência selecionada.', { exact: true }).check()
    const decided = page.waitForResponse((response) => isApi(response, `occurrences/${occurrenceId}`, 'PATCH'))
    await dialog.getByRole('button', { name: 'Confirmar decisão', exact: true }).click()
    const response = await decided
    expect(response.status()).toBe(200)
    expect(response.request().postDataJSON()).toEqual({
      status: 'SUBSTITUTED',
      version: occurrence.version,
      substitute_teacher_id: colleague.teacher_id,
      substitute_subject_id: subject.id,
    })
    await expect(page.getByText('Decisão registada.', { exact: true })).toBeVisible()
    await expect(dialog).toBeHidden()

    const decidedOccurrence = await apiRequest(page, 'GET', `/occurrences/${occurrenceId}`)
    expect(decidedOccurrence).toMatchObject({
      operational_state: 'DECIDED_SUBSTITUTED',
      substitute_teacher_id: colleague.teacher_id,
      substitute_subject_id: subject.id,
    })
    await goTo(page, '/absences?tab=historical')
    await expect(page.getByRole('heading', { name: 'Faltas e Ocorrências', exact: true })).toBeVisible()
    const substitution = `${candidate.teacher_name} (${candidate.subject_name}) — Planeada`
    await expect(page.getByText(substitution, { exact: true }).first()).toBeVisible()
  } finally {
    if (seeded) {
      await apiRequest(page, 'POST', '/school/settings/soft-reset', { confirm_phrase: 'Confirmo' })
      if (linked && subject) {
        await apiRequest(page, 'DELETE', `/classes/${classId}/subjects/${subject.id}`)
      }
      if (teacherMemberId && originalSubjectIds) {
        const members = await apiRequest(page, 'GET', '/members')
        const teacherMember = members.items.find((item) => item.id === teacherMemberId)
        if (teacherMember) {
          await apiRequest(page, 'PATCH', `/members/${teacherMemberId}`, {
            subject_ids: originalSubjectIds,
            lock_version: teacherMember.lock_version,
          })
        }
      }
      if (colleague?.id) {
        await apiRequest(page, 'POST', `/members/${colleague.id}/remove`)
      }
      await apiRequest(page, 'POST', '/school/settings/', {
        lesson_logs_enabled: true,
        lesson_approval_enabled: true,
      })
    }
  }
})
