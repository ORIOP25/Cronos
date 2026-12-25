import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import { apiRequest, seedMinimalSchedulerInputs } from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'

function nextSchoolDates() {
  const start = new Date()
  start.setHours(12, 0, 0, 0)
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7) + 7)
  const end = new Date(start)
  end.setDate(end.getDate() + 60)
  const iso = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
  return { schoolStartDate: iso(start), schoolHardEndDate: iso(end) }
}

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

async function expectFits(page, testInfo, name) {
  for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    // A fixed dialog never widens the document: measure inside it too.
    for (const body of await page.locator('.modal.show .modal-body').all()) {
      expect(await body.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
    }
    await page.screenshot({ path: testInfo.outputPath(`${name}-${width}.png`) })
  }
  await page.setViewportSize({ width: 1280, height: 720 })
}

// Two classes with the same teacher in the subject, and a second teacher for the group.
async function seedImpossibleGroup(page, founderEmail) {
  const first = await seedMinimalSchedulerInputs(page, founderEmail)
  const { subjects } = await apiRequest(page, 'GET', `/classes/${first.id}/subjects`)
  const { subject_id: subjectId, teacher_id: teacherId } = subjects[0]
  const second = await apiRequest(page, 'POST', `/courses/${first.course_id}/classes`, {
    name: 'E2E Turma Ligada',
    size: 20,
    grade_level: first.grade_level,
    start_year: first.start_year,
    end_year: first.end_year,
  })
  const secondSubjects = await apiRequest(page, 'GET', `/classes/${second.id}/subjects`)
  if (!secondSubjects.subjects.some((subject) => subject.subject_id === subjectId)) {
    await apiRequest(page, 'POST', `/classes/${second.id}/subjects`, { subject_id: subjectId })
  }
  await apiRequest(page, 'PATCH', `/classes/${second.id}/subjects/${subjectId}`, { teacher_id: teacherId })
  await apiRequest(page, 'POST', '/members', {
    organization_display_name: 'E2E Professor de Grupo',
    email: `e2e-group-${Date.now()}@example.com`,
    capabilities: ['teacher'],
    teacher_access_mode: 'scheduler_only',
    subject_ids: [],
  })
  const teachers = await apiRequest(page, 'GET', '/teachers/')
  return {
    classNames: [first.name, second.name],
    subjectId,
    classTeacher: teachers.find((teacher) => teacher.id === teacherId).name,
  }
}

test('grupos: um grupo impossível sai da ligação, é criado e removido', async ({ page }, testInfo) => {
  test.setTimeout(180_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 409, url: '/api/v1/student-groups' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the student groups journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'Groups')
    await completeFoundation(page, nextSchoolDates())
    const { classNames, subjectId, classTeacher } = await seedImpossibleGroup(page, founder.email)
    const [firstClass, secondClass] = classNames
    const dialog = page.getByRole('dialog')
    const groups = page.getByRole('list', { name: 'Lista de grupos' }).getByRole('listitem')

    await test.step('cria um grupo impossível e vê o professor e as turmas', async () => {
      await goTo(page, '/school-rules')
      await expectRouteReady(page, '/school-rules')
      await page.getByRole('tab', { name: 'Grupos', exact: true }).click()
      await page.getByRole('button', { name: 'Novo grupo', exact: true }).click()
      await dialog.getByLabel('Nome do grupo').fill('Grupo E2E')
      await dialog.getByLabel('Professor', { exact: true }).selectOption({ label: 'E2E Professor de Grupo' })
      await dialog.getByLabel('Sala', { exact: true }).selectOption({ index: 1 })
      await dialog.getByLabel('Disciplina ligada').selectOption(String(subjectId))
      await dialog.getByLabel('Horas por semana').fill('2')
      for (const name of classNames) {
        await dialog.getByRole('checkbox', { name, exact: true }).check()
        await dialog.getByLabel(`Alunos de ${name}`).fill('8')
      }
      await dialog.getByRole('button', { name: 'Criar grupo', exact: true }).click()
      await expect(dialog.getByText('Grupo impossível', { exact: true })).toBeVisible()
      await expect(dialog.getByText(new RegExp(`^${classTeacher} teria de estar ao mesmo tempo em `))).toContainText(firstClass)
      await expectFits(page, testInfo, 'group-impossible')
    })

    await test.step('tira uma turma da ligação, guarda e remove o grupo', async () => {
      await dialog.getByRole('button', { name: `Tirar da ligação: ${secondClass}`, exact: true }).click()
      await dialog.getByRole('button', { name: 'Criar grupo', exact: true }).click()
      await expect(dialog).toBeHidden()
      await expect(groups).toHaveCount(1)
      await expect(groups.first()).toContainText(`${secondClass}: 8 alunos (fora da ligação)`)
      await expectFits(page, testInfo, 'group-list')
      await groups.first().getByRole('button', { name: 'Remover: Grupo E2E', exact: true }).click()
      await dialog.getByRole('button', { name: 'Remover', exact: true }).click()
      await expect(page.getByText('Sem grupos', { exact: true })).toBeVisible()
      await expectNoAppCrash(page)
    })
  } catch (error) {
    primaryError = error
  } finally {
    try {
      if (founder) await cleanupFreshFounder(client, founder)
    } catch (error) {
      cleanupError = error
    }
  }

  if (primaryError && cleanupError) {
    throw new globalThis.AggregateError([primaryError, cleanupError], 'Student groups journey and cleanup failed.')
  }
  if (primaryError) throw primaryError
  if (cleanupError) throw cleanupError
})
