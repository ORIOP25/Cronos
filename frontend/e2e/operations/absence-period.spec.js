import { createClerkClient } from '@clerk/backend'
import { expect, test } from '@playwright/test'
import { absenceLessonSelectLabel, formatAbsenceDayHeading } from '../../src/features/operations/absencePeriodModel.js'
import { formatDateInput } from '../../src/utils/formatUtils.js'
import { allowApiFailure, attachRuntimeGuards, goTo } from '../utils/clerk-helpers.js'
import {
  apiRequest,
  generateAndApproveThroughUi,
  getNormalRoomTypeId,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, completeFoundation, createFreshFounder } from '../utils/fresh-founder.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10)
const weekStartOf = (isoDate) => addDays(isoDate, -((new Date(`${isoDate}T00:00:00Z`).getUTCDay() + 6) % 7))
const isApi = (response, path, method) => new URL(response.url()).pathname === `/api/v1/${path}`
  && response.request().method() === method

const ABSENCE_FIXTURE = {
  subjectName: 'E2E Absence Period Subject',
  moduleNames: ['E2E Absence Period Module A', 'E2E Absence Period Module B'],
  moduleCodes: ['E2E-ABS-1', 'E2E-ABS-2'],
}

async function createAbsenceSubject(page) {
  await apiRequest(page, 'POST', '/subjects/', {
    name: ABSENCE_FIXTURE.subjectName,
    room_type_id: await getNormalRoomTypeId(page),
    modules: ABSENCE_FIXTURE.moduleNames.map((name, order) => ({
      name, code: ABSENCE_FIXTURE.moduleCodes[order], hours_total: 2, order,
    })),
  })
  const subjects = await apiRequest(page, 'GET', '/subjects/')
  const saved = subjects.find((subject) => subject.name === ABSENCE_FIXTURE.subjectName)
  const moduleByName = new Map(saved.modules.map((module) => [module.name, module]))
  return {
    id: saved.id,
    modules: ABSENCE_FIXTURE.moduleNames.map((name) => moduleByName.get(name)),
  }
}

async function findWholeWeekWithNewSubject(page, teacherId, subjectId) {
  const today = new Date().toISOString().slice(0, 10)
  const monday = weekStartOf(today)
  let fallback = null
  for (let offset = 0; offset <= 8; offset += 1) {
    const from = addDays(monday, offset * 7)
    if (from < today) continue
    const to = addDays(from, 4)
    const rows = await apiRequest(page, 'GET', `/schedule/week?teacher_id=${teacherId}&week_start=${from}`)
    const lessons = rows.filter((row) => (
      row.scheduler_lesson_id
      && row.teacher?.id === teacherId
      && row.date >= from
      && row.date <= to
      && !row.lesson_log_status
    ))
    if (lessons.length === 0) continue
    if (lessons.some((row) => row.subject?.id === subjectId)) return { from, to, lessons }
    if (!fallback) fallback = { from, to, lessons }
  }
  if (fallback) return fallback
  throw new Error('The published schedule has no future whole week with lessons for the absent teacher.')
}

test('admin registar falta for a whole week, accepts the suggestions and decides the pending lesson', async ({ page }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the absence period journey.')
  const client = createClerkClient({ secretKey })

  let founder
  try {
    founder = await createFreshFounder(page, client, 'Absence Period')
    const today = new Date().toISOString().slice(0, 10)
    await completeFoundation(page, { schoolStartDate: today, schoolHardEndDate: addDays(today, 60) })
    const { id: classId } = await seedMinimalSchedulerInputs(page, founder.email)
    // Start the school year on a future whole week so the generated schedule
    // never lands in the current partial week, whatever the time of day.
    const scheduleStart = addDays(weekStartOf(today), 7)
    await apiRequest(page, 'POST', '/school/settings/', {
      school_start_date: scheduleStart,
      school_hard_end_date: addDays(scheduleStart, 60),
      preferred_end_date: addDays(scheduleStart, 60),
    })
    const subject = await createAbsenceSubject(page)

    const classLinks = await apiRequest(page, 'GET', `/classes/${classId}/subjects`)
    const plannedTeacherId = classLinks.subjects.find((link) => link.teacher_id)?.teacher_id
    if (!plannedTeacherId) throw new Error('The seeded class has no assigned teacher.')

    const members = await apiRequest(page, 'GET', '/members')
    const teacherMember = members.items.find(
      (item) => item.email?.toLowerCase() === founder.email.toLowerCase(),
    )
    await apiRequest(page, 'PATCH', `/members/${teacherMember.id}`, {
      subject_ids: [...(teacherMember.subject_ids || []), subject.id],
      lock_version: teacherMember.lock_version,
    })

    const colleague = await apiRequest(page, 'POST', '/members', {
      organization_display_name: 'E2E Absence Colleague',
      email: `e2e-absence-${Date.now().toString(36)}@example.com`,
      capabilities: ['teacher'],
      teacher_access_mode: 'scheduler_only',
      subject_ids: [subject.id],
    })
    if (!colleague.teacher_id) throw new Error('The colleague member has no teacher profile.')

    await apiRequest(page, 'POST', `/classes/${classId}/subjects`, { subject_id: subject.id })
    await apiRequest(page, 'PATCH', `/classes/${classId}/subjects/${subject.id}`, {
      teacher_id: plannedTeacherId,
      module_ids: subject.modules.map((module) => module.id),
      modules: subject.modules.map((module, index) => ({
        module_id: module.id,
        teacher_id: index === 0 ? plannedTeacherId : colleague.teacher_id,
      })),
    })

    // Place generated lessons starting next Monday so a future whole week always exists.
    const nextMonday = addDays(weekStartOf(today), 7)
    await apiRequest(page, 'POST', '/school/settings/', {
      school_start_date: nextMonday,
      school_hard_end_date: addDays(nextMonday, 60),
      preferred_end_date: addDays(nextMonday, 60),
      lesson_logs_enabled: true,
      lesson_approval_enabled: true,
    })
    await generateAndApproveThroughUi(page)

    const week = await findWholeWeekWithNewSubject(page, plannedTeacherId, subject.id)
    const lessonCount = week.lessons.length
    let clicks = 0
    const click = async (locator) => {
      clicks += 1
      await locator.click()
    }

    await goTo(page, '/absences')
    await expect(page.getByRole('heading', { name: 'Faltas e Ocorrências', exact: true })).toBeVisible()

    await click(page.getByRole('button', { name: 'Registar falta', exact: true }))
    await expect(page.getByRole('heading', { name: 'Registar falta', exact: true })).toBeVisible()

    await page.getByLabel('Professor', { exact: true }).selectOption(String(plannedTeacherId))
    const fromInput = page.getByLabel('Primeiro dia', { exact: true })
    const toInput = page.getByLabel('Último dia', { exact: true })
    await fromInput.fill(formatDateInput(week.from))
    await expect(toInput).toHaveValue(formatDateInput(week.from))
    const previewPromise = page.waitForResponse((response) => (
      isApi(response, 'occurrences/absence-period/preview', 'POST')
      && response.request().postDataJSON()?.date_from === week.from
      && response.request().postDataJSON()?.date_to === week.to
    ))
    await toInput.fill(formatDateInput(week.to))
    const previewResponse = await previewPromise
    if (!previewResponse.ok()) {
      throw new Error(`Absence preview failed: ${previewResponse.status()} ${await previewResponse.text()}`)
    }
    const firstPreview = await previewResponse.json()
    expect(firstPreview.lessons.length).toBe(lessonCount)

    await click(page.getByRole('button', { name: 'Aceitar sugestões', exact: true }))
    const lessonCountLabel = firstPreview.lessons.length === 1 ? '1 aula em' : `${firstPreview.lessons.length} aulas em`
    await expect(page.getByText(lessonCountLabel, { exact: false })).toBeVisible()

    const pendingLesson = firstPreview.lessons.find((lesson) => lesson.state === 'NEW')
    if (!pendingLesson) throw new Error('The week has no lesson that can be left pending.')
    const daySection = page.getByRole('region', { name: formatAbsenceDayHeading(pendingLesson.date), exact: true })
    const lessonSelect = daySection.getByRole('combobox', {
      name: absenceLessonSelectLabel(pendingLesson),
      exact: true,
    }).first()
    const pendingPreviewPromise = page.waitForResponse((response) => (
      isApi(response, 'occurrences/absence-period/preview', 'POST')
      && response.request().postDataJSON()?.choices?.some((choice) => (
        choice.lesson_id === pendingLesson.lesson_id && choice.decision === 'PENDING'
      ))
    ))
    await lessonSelect.selectOption({ label: 'Decidir depois' })
    const pendingPreviewResponse = await pendingPreviewPromise
    if (!pendingPreviewResponse.ok()) {
      throw new Error(`Absence pending preview failed: ${pendingPreviewResponse.status()} ${await pendingPreviewResponse.text()}`)
    }
    const secondPreview = await pendingPreviewResponse.json()
    const toRecord = secondPreview.substituted + secondPreview.gaps + secondPreview.pending
    expect(toRecord).toBeGreaterThan(0)

    const saveLabel = `Registar ${toRecord} ${toRecord === 1 ? 'falta' : 'faltas'}`
    const saveButton = page.getByRole('button', { name: saveLabel, exact: true })
    await expect(saveButton).toBeEnabled()
    const savePromise = page.waitForResponse((response) => isApi(response, 'occurrences/absence-period', 'POST'))
    await click(saveButton)
    const saveResponse = await savePromise
    if (!saveResponse.ok()) {
      throw new Error(`Absence save failed: ${saveResponse.status()} ${await saveResponse.text()}`)
    }
    const savedBody = saveResponse.request().postDataJSON()
    expect(savedBody.teacher_id).toBe(plannedTeacherId)
    expect(savedBody.fingerprint).toBe(secondPreview.fingerprint)
    expect(savedBody.without_choice).toBe('SUGGESTED')
    expect(savedBody.choices).toEqual(expect.arrayContaining([expect.objectContaining({
      lesson_id: pendingLesson.lesson_id,
      decision: 'PENDING',
      substitute_teacher_id: null,
      substitute_subject_id: null,
    })]))

    const toastText = toRecord === 1 ? 'Falta registada.' : 'Faltas registadas.'
    await expect(page.getByText(toastText, { exact: true })).toBeVisible()
    expect(clicks).toBeLessThanOrEqual(6)
    await expect(page.getByRole('heading', { name: 'Faltas e Ocorrências', exact: true })).toBeVisible()

    const pendingOccurrence = (await apiRequest(page, 'GET', `/occurrences/?date_from=${week.from}&date_to=${week.to}`))
      .items.find((item) => item.operational_state === 'OPEN_PENDING')
    if (!pendingOccurrence) throw new Error('The pending lesson has no occurrence in the pending list.')

    const decideButton = page.getByRole('button', { name: 'Decidir', exact: true }).first()
    await expect(decideButton).toBeVisible({ timeout: 30_000 })
    await decideButton.click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'Furo', exact: true }).click()
    await expect(dialog.getByRole('button', { name: 'Confirmar decisão', exact: true })).toBeDisabled()
    await dialog.getByLabel('Confirmo esta decisão operacional para a ocorrência selecionada.', { exact: true }).check()
    const decidedPromise = page.waitForResponse((response) => (
      new URL(response.url()).pathname === `/api/v1/occurrences/${pendingOccurrence.id}`
      && response.request().method() === 'PATCH'
    ))
    await dialog.getByRole('button', { name: 'Confirmar decisão', exact: true }).click()
    const decidedResponse = await decidedPromise
    expect(decidedResponse.status()).toBe(200)
    await expect(page.getByText('Decisão registada.', { exact: true })).toBeVisible()
    await expect(dialog).toBeHidden()

    const occurrences = await apiRequest(page, 'GET', `/occurrences/?date_from=${week.from}&date_to=${week.to}`)
    expect(occurrences.total).toBe(lessonCount)
    expect(occurrences.items).toHaveLength(lessonCount)
  } finally {
    await cleanupFreshFounder(client, founder)
  }
})
