import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'
import { DAY_LABELS } from '../../src/constants.js'
import { formatDate, formatDateInput, normalizeTimeLabel } from '../../src/utils/formatUtils.js'

const FIXTURE_COURSE_NAME = 'E2E Dashboard Course'
const ROLE_TYPE_NAME = 'Direção de turma'
const ROLE_HOURS_PER_YEAR = '80'
const MEETING_TITLE = 'Ponto de situação'
const SAVE_CLASS_LABEL = 'Guardar alterações'

function nextSchoolDates() {
  const start = new Date()
  start.setHours(12, 0, 0, 0)
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7) + 7)
  const end = new Date(start)
  end.setDate(end.getDate() + 60)
  return { schoolStartDate: isoDate(start), schoolHardEndDate: isoDate(end) }
}

function isoDate(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

function addDaysIso(iso, days) {
  const date = new Date(`${iso}T12:00:00`)
  date.setDate(date.getDate() + days)
  return isoDate(date)
}

function weekStartOf(iso) {
  const date = new Date(`${iso}T12:00:00`)
  return addDaysIso(iso, -((date.getDay() + 6) % 7))
}

// Fresh-organization onboarding, mirroring the proven founder flow, so this
// journey never touches the shared disposable E2E organization.
async function completeFoundation(page, dates) {
  await expect(page.locator('#school_start_date')).toBeEnabled({ timeout: 30_000 })
  await page.locator('#school_start_date').fill(dates.schoolStartDate)
  await page.locator('#school_hard_end_date').fill(dates.schoolHardEndDate)
  for (let step = 1; step < 8; step += 1) {
    await page.getByRole('button', { name: /seguinte/i }).click()
  }
  const automaticHolidays = page.getByRole('checkbox', { name: /feriados automáticos/i })
  await expect(automaticHolidays).not.toBeChecked()
  const draftSaveResponse = page.waitForResponse((response) => (
    response.url().includes('/api/v1/foundation/draft')
    && response.request().method() === 'PUT'
    && response.status() === 200
  ))
  await automaticHolidays.check()
  await draftSaveResponse
  await page.getByRole('button', { name: /seguinte/i }).click()
  await page.getByRole('button', { name: /ignorar por agora/i }).click()
  await page.locator('#foundation-confirmation').check()
  await page.getByRole('button', { name: /^ativar escola$/i }).click()
  await expectRouteReady(page, '/dashboard')
}

function responseFor(page, { method, urlPart }) {
  return page.waitForResponse((response) => (
    response.url().includes(`/api/v1${urlPart}`)
    && response.request().method() === method
  ))
}

function expectOk(response, label) {
  expect(response.ok(), `${label} failed: ${response.status()}`).toBeTruthy()
}

function expectToast(page, text) {
  return expect(
    page.locator('[data-rht-toaster]').getByText(text, { exact: true }).first(),
  ).toBeVisible({ timeout: 30_000 })
}

// The engine never publishes into periods that already started, so the
// published lesson is looked up in the teacher's future weeks.
async function firstPublishedWeek(page, teacherId) {
  const today = isoDate(new Date())
  let weekStart = weekStartOf(today)
  for (let attempt = 0; attempt < 12; attempt += 1) {
    const rows = await apiRequest(page, 'GET', `/schedule/week?teacher_id=${teacherId}&week_start=${weekStart}`)
    const published = rows.filter((row) => row.scheduler_lesson_id)
    const futureLessons = published.filter((row) => (
      row.date > today && Date.parse(row.ends_at) > Date.now()
    ))
    if (futureLessons.length >= 2) return { weekStart, published, futureLessons }
    weekStart = addDaysIso(weekStart, 7)
  }
  throw new Error('No published week with at least two lessons of the teacher was found.')
}

test.describe('Cargos, reuniões e diretores de turma', () => {
  test('adiciona cargos protegidos, diretor de turma e uma reunião e mostra-os no horário', async ({ page }) => {
    test.setTimeout(300_000)

    attachRuntimeGuards(page)
    allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
    const secretKey = process.env.CLERK_SECRET_KEY
    if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the roles journey.')
    const client = createClerkClient({ secretKey })

    let founder
    let primaryError = null
    let cleanupError = null

    try {
      founder = await createFreshFounder(page, client, 'Roles')
      const schoolDates = nextSchoolDates()
      await completeFoundation(page, schoolDates)
      const seededClass = await seedMinimalSchedulerInputs(page, founder.email)
      // The shared seed rewrites the school to a start two weeks ago, so the
      // engine may plan the lessons for today or already-started hours. Move the
      // year to the next Monday before generating, as the scheduler journey does.
      await apiRequest(page, 'POST', '/school/settings/', {
        school_start_date: schoolDates.schoolStartDate,
        school_hard_end_date: schoolDates.schoolHardEndDate,
        preferred_end_date: schoolDates.schoolHardEndDate,
        repair_stability_window_days: 0,
      })

      const members = await apiRequest(page, 'GET', '/members')
      const founderMember = members.items.find((item) => (
        item.email?.toLowerCase() === founder.email.toLowerCase()
      ))
      if (!founderMember?.organization_display_name) {
        throw new Error('Fresh founder member was not found for the roles journey.')
      }
      const teacherId = founderMember.teacher_id
      if (!teacherId) throw new Error('Fresh founder member has no teacher profile.')
      const teachers = await apiRequest(page, 'GET', '/teachers/')
      const teacherName = teachers.find((teacher) => teacher.id === teacherId)?.name
      if (!teacherName) throw new Error('Teacher profile was not found for the roles journey.')

      const timeslots = [...(await apiRequest(page, 'GET', '/timeslots/'))].sort((left, right) => (
        left.day_of_week - right.day_of_week
        || normalizeTimeLabel(left.start_time).localeCompare(normalizeTimeLabel(right.start_time))
        || left.id - right.id
      ))
      const roleTimeslot = timeslots[0]
      if (!roleTimeslot) throw new Error('The school grid has no timeslots for the protected role.')
      const roleSlotRange = `${normalizeTimeLabel(roleTimeslot.start_time)}–${normalizeTimeLabel(roleTimeslot.end_time)}`
      const roleSlotLabel = [DAY_LABELS[roleTimeslot.day_of_week], roleSlotRange].join(' ')

      const courses = await apiRequest(page, 'GET', '/courses/')
      const course = courses.find((item) => item.name === FIXTURE_COURSE_NAME)
      if (!course) throw new Error('Fixture course was not found for the roles journey.')

      await test.step('adds a protected role of 80 hours per year and keeps it after reload', async () => {
        await goTo(page, '/members')
        await expectRouteReady(page, '/members')
        const openMember = async () => {
          const row = page.locator('tbody tr')
            .filter({ hasText: founderMember.organization_display_name })
            .first()
          await expect(row).toBeVisible({ timeout: 30_000 })
          await row.getByRole('button', { name: 'Editar membro', exact: true }).click()
          const dialog = page.getByRole('dialog')
          await expect(dialog).toBeVisible()
          await expect(dialog.getByRole('heading', { name: 'Cargos', exact: true })).toBeVisible({
            timeout: 30_000,
          })
          return dialog
        }

        let dialog = await openMember()
        await dialog.getByRole('button', { name: 'Adicionar cargo', exact: true }).click()
        await dialog.getByLabel('Tipo de cargo', { exact: true }).selectOption({ label: ROLE_TYPE_NAME })
        await dialog.getByLabel('Horas por ano', { exact: true }).fill(ROLE_HOURS_PER_YEAR)
        await dialog.getByLabel('Protegido', { exact: true }).check()
        const slotsGroup = dialog.getByRole('group', { name: 'Horários do cargo', exact: true })
        await slotsGroup.getByRole('checkbox', { name: roleSlotLabel, exact: true }).check()
        const rolePromise = responseFor(page, {
          method: 'POST',
          urlPart: `/teachers/${teacherId}/roles`,
        })
        await dialog.getByRole('button', { name: 'Guardar cargo', exact: true }).click()
        const roleWrite = await rolePromise
        expectOk(roleWrite, 'teacher role create')
        expect(roleWrite.request().postDataJSON()).toMatchObject({
          annual_minutes: 4800,
          protected: true,
          slots: [{ timeslot_id: roleTimeslot.id, week: 1 }],
        })
        await expectToast(page, 'Cargo adicionado.')
        const roleRow = dialog.locator('tbody tr').filter({ hasText: ROLE_TYPE_NAME })
        await expect(roleRow).toContainText('80 h por ano')
        await expect(roleRow).toContainText('2 h por semana')
        await expect(roleRow).toContainText('Protegido')

        await page.reload({ waitUntil: 'domcontentloaded' })
        await expectRouteReady(page, '/members')
        dialog = await openMember()
        const reloadedRow = dialog.locator('tbody tr').filter({ hasText: ROLE_TYPE_NAME })
        await expect(reloadedRow).toContainText('2 h por semana')
        await expect(reloadedRow).toContainText('Protegido')
        const roles = await apiRequest(page, 'GET', `/teachers/${teacherId}/roles`)
        expect(roles).toEqual([
          expect.objectContaining({
            role_type_name: ROLE_TYPE_NAME,
            annual_minutes: 4800,
            protected: true,
            slots: [expect.objectContaining({ timeslot_id: roleTimeslot.id, week: 1 })],
          }),
        ])
        await dialog.getByRole('button', { name: 'Cancelar', exact: true }).click()
        await expect(dialog).toBeHidden()
      })

      await test.step('chooses the class director and keeps it after reload', async () => {
        await goTo(page, `/courses/${course.id}/classes/${seededClass.id}`)
        await expect(page.getByRole('heading', { name: seededClass.name, exact: true })).toBeVisible({
          timeout: 30_000,
        })
        await page.getByRole('button', { name: 'Editar', exact: true }).click()
        const directorSelect = page.getByLabel('Diretor de turma', { exact: true })
        await expect(directorSelect).toBeVisible()
        await expect(directorSelect.locator(`option[value="${teacherId}"]`)).toHaveCount(1)
        await directorSelect.selectOption(String(teacherId))
        const updatePromise = responseFor(page, {
          method: 'PATCH',
          urlPart: `/courses/${course.id}/classes/${seededClass.id}`,
        })
        await page.getByRole('button', { name: SAVE_CLASS_LABEL, exact: true }).click()
        const classWrite = await updatePromise
        expectOk(classWrite, 'class director update')
        expect(classWrite.request().postDataJSON()).toMatchObject({ director_teacher_id: teacherId })
        await expect(
          page.getByText(`Diretor de turma: ${teacherName}`, { exact: true }),
        ).toBeVisible({ timeout: 30_000 })

        await page.reload({ waitUntil: 'domcontentloaded' })
        await expect(page.getByRole('heading', { name: seededClass.name, exact: true })).toBeVisible({
          timeout: 30_000,
        })
        await expect(
          page.getByText(`Diretor de turma: ${teacherName}`, { exact: true }),
        ).toBeVisible()
      })

      let weekStart
      let lesson
      let remainingLesson

      await test.step('creates a meeting over one published lesson after confirmation', async () => {
        const job = await generateAndApproveThroughUi(page)
        expect(job.status).toBe('SUCCEEDED')
        const week = await firstPublishedWeek(page, teacherId)
        weekStart = week.weekStart
        lesson = week.futureLessons[0]
        remainingLesson = week.futureLessons[1]

        await goTo(page, '/config')
        await expectRouteReady(page, '/config')
        await page.getByRole('tab', { name: 'Cargos e reuniões', exact: true }).click()
        await expect(page.getByRole('heading', { name: 'Reuniões', exact: true })).toBeVisible({
          timeout: 30_000,
        })

        await page.getByLabel('Título', { exact: true }).fill(MEETING_TITLE)
        await page.getByLabel('Data', { exact: true }).fill(formatDateInput(lesson.date))
        await page.getByLabel('Hora de início', { exact: true })
          .fill(normalizeTimeLabel(lesson.timeslot.start_time))
        await page.getByLabel('Hora de fim', { exact: true })
          .fill(normalizeTimeLabel(lesson.timeslot.end_time))
        await page.getByLabel('Participantes', { exact: true }).selectOption({ label: 'Todos' })

        const previewPromise = page.waitForResponse((response) => (
          new URL(response.url()).pathname === '/api/v1/meetings/preview'
          && response.request().method() === 'POST'
        ))
        await page.getByRole('button', { name: 'Pré-visualizar e guardar', exact: true }).click()
        const previewResponse = await previewPromise
        expectOk(previewResponse, 'meeting preview')
        const previewBody = await previewResponse.json()
        expect(previewBody.affected_lessons).toEqual(expect.arrayContaining([
          expect.objectContaining({
            lesson_id: lesson.scheduler_lesson_id,
            class_id: seededClass.id,
            class_name: seededClass.name,
            subject_name: lesson.subject.name,
            date: lesson.date,
          }),
        ]))

        const confirmation = page.getByRole('dialog')
        await expect(confirmation).toBeVisible({ timeout: 30_000 })
        await expect(confirmation.getByText('Confirmar alteração do horário', { exact: true })).toBeVisible()
        const affectedRow = confirmation.getByRole('row').filter({ hasText: lesson.subject.name })
        await expect(affectedRow).toContainText(seededClass.name)
        await expect(affectedRow).toContainText(formatDate(lesson.date))
        expect(await apiRequest(page, 'GET', '/meetings')).toEqual([])

        const createMeetingPromise = page.waitForResponse((response) => (
          new URL(response.url()).pathname === '/api/v1/meetings'
          && response.request().method() === 'POST'
        ))
        await confirmation.getByRole('button', { name: 'Confirmar e guardar', exact: true }).click()
        const createMeetingResponse = await createMeetingPromise
        expect(createMeetingResponse.status()).toBe(201)
        expect(await createMeetingResponse.json()).toMatchObject({
          title: MEETING_TITLE,
          date: lesson.date,
          participant_mode: 'ALL',
        })
        await expect(confirmation).toBeHidden()
        await expectToast(page, 'Reunião criada.')
        const meetingRow = page.getByRole('row').filter({ hasText: MEETING_TITLE })
        await expect(meetingRow).toContainText('Todos')
        expect(await apiRequest(page, 'GET', '/meetings')).toEqual([
          expect.objectContaining({
            title: MEETING_TITLE,
            date: lesson.date,
            participant_mode: 'ALL',
          }),
        ])
      })

      await test.step('shows the protected role, the meeting and the remaining lesson in the teacher timetable', async () => {
        await goTo(page, `/schedules?weekStart=${weekStart}`)
        await expectRouteReady(page, '/schedules')
        await page.getByRole('button', { name: 'Professor', exact: true }).click()
        const teacherSelect = page.getByLabel('Professor', { exact: true })
        await expect(teacherSelect.locator(`option[value="${teacherId}"]`)).toHaveCount(1)
        const weekRolesPromise = page.waitForResponse((response) => {
          const url = new URL(response.url())
          return url.pathname === `/api/v1/teachers/${teacherId}/roles/week`
            && url.searchParams.get('week_start') === weekStart
            && response.request().method() === 'GET'
        })
        await teacherSelect.selectOption(String(teacherId))
        expectOk(await weekRolesPromise, 'teacher role week')
        const lessonSlotRange = `${normalizeTimeLabel(lesson.timeslot.start_time)}–${normalizeTimeLabel(lesson.timeslot.end_time)}`
        const grid = page.getByRole('table', { name: 'Grelha semanal de horários', exact: true })
        await expect(
          grid.getByRole('gridcell', { name: `Cargo ${ROLE_TYPE_NAME} ${roleSlotRange}`, exact: true }),
        ).toBeVisible({ timeout: 30_000 })
        await expect(
          grid.getByRole('gridcell', { name: `Reunião ${MEETING_TITLE} ${lessonSlotRange}`, exact: true }),
        ).toBeVisible()
        await expect(
          grid.getByRole('gridcell', { name: remainingLesson.subject.name }).first(),
        ).toBeVisible()
        await expectNoAppCrash(page)
      })
    } catch (error) {
      primaryError = error
    } finally {
      if (founder) {
        try {
          await cleanupFreshFounder(client, founder)
        } catch (error) {
          cleanupError = error
        }
      }
    }

    if (primaryError) {
      if (cleanupError) console.error('Cleanup failed after the primary E2E error:', cleanupError)
      throw primaryError
    }
    if (cleanupError) throw cleanupError
  })
})
