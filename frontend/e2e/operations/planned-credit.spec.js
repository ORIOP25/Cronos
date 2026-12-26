import { expect, test } from '@playwright/test'
import { formatDateLong } from '../../src/utils/formatUtils.js'
import { getLessonLogStatus } from '../../src/utils/presentation.js'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
  loginAsAdminReal,
  loginAsTeacherReal,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  deleteJointGroup,
  generateAndApproveThroughUi,
  seedEndedJointLesson,
  seedJointAcceptanceInputs,
} from '../utils/scheduler-fixtures.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10)
const weekStartOf = (isoDate) => addDays(isoDate, -((new Date(`${isoDate}T00:00:00Z`).getUTCDay() + 6) % 7))
const isApi = (response, path, method) => new URL(response.url()).pathname === `/api/v1/${path}`
  && response.request().method() === method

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

async function openPastAutoCountedDialog(page, row) {
  const grid = page.getByRole('table', { name: 'Grelha semanal de horários', exact: true })
  const cells = grid.getByRole('gridcell', { name: /Contada automaticamente/ })
  await expect(cells.first()).toBeVisible({ timeout: 30_000 })
  const interval = `${row.timeslot.start_time} – ${row.timeslot.end_time}`
  for (const cell of await cells.all()) {
    await cell.getByRole('button', { name: `Abrir registo de ${row.subject.name}`, exact: true }).click()
    const dialog = page.getByRole('dialog')
    const text = await dialog.innerText()
    if (text.includes(interval) && text.includes(formatDateLong(row.date))) return dialog
    await dialog.getByRole('button', { name: 'Cancelar', exact: true }).click()
    await expect(dialog).toBeHidden()
  }
  throw new Error(`Auto-counted lesson ${row.scheduler_lesson_id} is not visible in the week grid`)
}

test('turning lesson logs off confirms and counts past lessons, then a late absence reverses the credit', async ({ page, browser }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  // Turning lesson logs off with unsettled past lessons first answers 409 lesson_credit_confirmation_required.
  allowApiFailure(page, { status: 409, url: '/api/v1/school/settings/' })

  await loginAsAdminReal(page)
  await goTo(page, '/dashboard')

  // Ensure lesson logs start ON before seeding and publishing.
  await apiRequest(page, 'POST', '/school/settings/', {
    lesson_logs_enabled: true,
    lesson_approval_enabled: true,
  })

  const joint = await seedJointAcceptanceInputs(page)
  const [classA, classB] = joint.classes
  await deleteJointGroup(page, classA.id)
  const classSubjects = await apiRequest(page, 'GET', `/classes/${classA.id}/subjects`)
  const teacherId = classSubjects.subjects.find((item) => item.subject_id === joint.subjectId)?.teacher_id
  expect(teacherId).toBeTruthy()
  try {
    await apiRequest(page, 'POST', '/joint-lesson-groups', {
      subject_id: joint.subjectId,
      class_ids: [classA.id, classB.id],
      module_ids: joint.sharedModuleIds,
      teacher_id: teacherId,
    })
    await generateAndApproveThroughUi(page)
    const history = await seedEndedJointLesson(page)
    const historyWeek = weekStartOf(history.school_date)

    const teacherContext = await browser.newContext({ storageState: { cookies: [], origins: [] } })
    try {
      const teacherPage = await teacherContext.newPage()
      attachRuntimeGuards(teacherPage)
      await loginAsTeacherReal(teacherPage)

      await test.step('toggle lesson logs off, review confirmation count and hours, and confirm', async () => {
        await goTo(page, '/config')
        await expectRouteReady(page, '/config')
        await page.getByRole('tab', { name: 'Sumários e aprovação', exact: true }).click()

        const logsSwitch = page.getByLabel('Sumários no Cronos', { exact: true })
        await expect(logsSwitch).toBeChecked()

        const refused = page.waitForResponse((response) => isApi(response, 'school/settings/', 'POST'))
        await logsSwitch.click()
        expect((await refused).status()).toBe(409)

        const dialog = page.getByRole('dialog')
        await expect(dialog.getByText('Contar as aulas passadas como dadas?', { exact: true })).toBeVisible()
        await expect(dialog.getByText('2 aulas passadas vão contar como dadas, num total de 2 h.', { exact: true })).toBeVisible()

        const confirmed = page.waitForResponse((response) => isApi(response, 'school/settings/', 'POST'))
        await dialog.getByRole('button', { name: 'Desligar e contar as aulas', exact: true }).click()
        const confirmResponse = await confirmed
        expect(confirmResponse.status()).toBe(200)
        expect(confirmResponse.request().postDataJSON()).toEqual({
          lesson_logs_enabled: false,
          confirm_lesson_credit: true,
        })
        await expect(dialog).toBeHidden()
        await expect(logsSwitch).not.toBeChecked()
      })

      await test.step('counted hours appear on the class page', async () => {
        await goTo(page, `/courses/${joint.courseId}/classes/${classA.id}`)
        const subjectProgress = page.locator('details').filter({ hasText: 'E2E Joint Subject' })
        await expect(subjectProgress).toBeVisible({ timeout: 30_000 })
        await expect(subjectProgress.getByText('1/10h', { exact: true })).toBeVisible({ timeout: 30_000 })
        await expectNoAppCrash(page)
      })

      let pastRow
      await test.step('past lesson shows Contada automaticamente in /my-schedules and teacher reports an absence', async () => {
        const horizon = await apiRequest(teacherPage, 'GET', '/schedule/me/horizon')
        const weekRows = await apiRequest(teacherPage, 'GET', `/schedule/week?week_start=${historyWeek}`)
        pastRow = weekRows.find((row) => history.lesson_ids.includes(row.scheduler_lesson_id))
        expect(pastRow).toBeTruthy()
        expect(pastRow).toMatchObject({ lesson_log_status: 'COMPLETED', counted_automatically: true })

        await openTeacherWeek(teacherPage, horizon, historyWeek)
        const dialog = await openPastAutoCountedDialog(teacherPage, pastRow)
        await expect(dialog.getByText('Contada automaticamente. Nenhum professor registou esta aula.', { exact: true })).toBeVisible()

        await dialog.getByRole('button', { name: 'Criar ocorrência', exact: true }).click()
        await expect(dialog.getByText('Criar ocorrência?', { exact: true })).toBeVisible()

        const saved = teacherPage.waitForResponse((response) => isApi(response, `schedule/lessons/${pastRow.scheduler_lesson_id}/log`, 'PUT'))
        await dialog.getByRole('button', { name: 'Sim, criar ocorrência', exact: true }).click()
        const savedResponse = await saved
        expect(savedResponse.status()).toBe(200)
        expect(savedResponse.request().postDataJSON()).toMatchObject({ status: 'OCCURRENCE' })
        await expect(teacherPage.getByText('Registo guardado.', { exact: true })).toBeVisible()
        await expect(dialog).toBeHidden()

        const updatedRows = await apiRequest(teacherPage, 'GET', `/schedule/week?week_start=${historyWeek}`)
        const updatedRow = updatedRows.find((row) => row.scheduler_lesson_id === pastRow.scheduler_lesson_id)
        expect(updatedRow).toMatchObject({ lesson_log_status: 'OCCURRENCE', counted_automatically: false })

        const grid = teacherPage.getByRole('table', { name: 'Grelha semanal de horários', exact: true })
        await expect(grid.getByRole('gridcell', { name: /Contada automaticamente/ })).toHaveCount(0)
        await expect(grid.getByRole('gridcell', {
          name: new RegExp(`${getLessonLogStatus('OCCURRENCE').label}$`),
        }).first()).toBeVisible()
        await expectNoAppCrash(teacherPage)
      })

      await test.step('class page reflects the reversed hours after the late absence', async () => {
        await goTo(page, `/courses/${joint.courseId}/classes/${classA.id}`)
        const subjectProgress = page.locator('details').filter({ hasText: 'E2E Joint Subject' })
        await expect(subjectProgress).toBeVisible({ timeout: 30_000 })
        await expect(subjectProgress.getByText('0/10h', { exact: true })).toBeVisible({ timeout: 30_000 })
        await expectNoAppCrash(page)
      })
    } finally {
      await teacherContext.close()
    }
  } finally {
    await apiRequest(page, 'POST', '/school/settings/', {
      lesson_logs_enabled: true,
      lesson_approval_enabled: true,
    })
    await apiRequest(page, 'POST', '/school/settings/soft-reset', { confirm_phrase: 'Confirmo' })
    await deleteJointGroup(page, classA.id)
  }
})
