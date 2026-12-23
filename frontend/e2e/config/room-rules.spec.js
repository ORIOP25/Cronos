import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  getNormalRoomTypeId,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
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

test('regras de sala: sala reservada e sala obrigatória com exceção', async ({ page }) => {
  test.setTimeout(120_000)

  attachRuntimeGuards(page)
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the room rules journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'RoomRules')
    const dates = nextSchoolDates()
    await completeFoundation(page, dates)
    const seededClass = await seedMinimalSchedulerInputs(page, founder.email)
    const roomTypeId = await getNormalRoomTypeId(page)
    const reservedRoom = await apiRequest(page, 'POST', '/rooms/', {
      name: 'E2E Sala Reservada', room_type_id: roomTypeId, capacity: 30,
    })
    const requiredRoom = await apiRequest(page, 'POST', '/rooms/', {
      name: 'E2E Sala Obrigatória', room_type_id: roomTypeId, capacity: 30,
    })
    const classes = await apiRequest(page, 'GET', '/classes/')
    const seeded = classes.find((item) => item.id === seededClass.id)
    const startYear = new Date(`${dates.schoolStartDate}T12:00:00`).getFullYear()
    const otherClass = await apiRequest(page, 'POST', `/courses/${seeded.course_id}/classes`, {
      name: 'E2E Sala Outra Turma', size: 20, grade_level: 10, start_year: startYear, end_year: startYear + 3,
    })
    const classSubjects = await apiRequest(page, 'GET', `/classes/${seededClass.id}/subjects`)
    const teachers = await apiRequest(page, 'GET', '/teachers/')
    const teacherName = teachers.find((teacher) => teacher.id === classSubjects.subjects[0].teacher_id).name
    const reservedSentence = `A sala ${reservedRoom.name} está reservada para as aulas na turma ${seeded.name} em todos os dias`
    const requiredSentence = (excepted) => (
      `As aulas com ${teacherName} em todas as turmas exceto ${excepted} são só na sala ${requiredRoom.name} em todos os dias`
    )
    const dialog = page.getByRole('dialog')
    const rules = page.getByRole('list', { name: 'Lista de regras' }).getByRole('listitem')

    await goTo(page, '/school-rules')
    await expectRouteReady(page, '/school-rules')

    await test.step('cria a sala reservada e a sala obrigatória com uma turma exceto', async () => {
      await page.getByRole('button', { name: 'Nova regra', exact: true }).click()
      await dialog.getByLabel('Tipo de regra').selectOption('ROOM_RESERVED')
      await dialog.getByRole('checkbox', { name: reservedRoom.name, exact: true }).check()
      await dialog.getByLabel('Em que turmas').selectOption('ONLY')
      await dialog.getByRole('checkbox', { name: seeded.name, exact: true }).check()
      await dialog.getByRole('button', { name: 'Criar regra', exact: true }).click()
      await expect(dialog).toBeHidden()

      await page.getByRole('button', { name: 'Nova regra', exact: true }).click()
      await dialog.getByLabel('Tipo de regra').selectOption('ROOM_REQUIRED')
      await dialog.getByRole('checkbox', { name: requiredRoom.name, exact: true }).check()
      await dialog.getByRole('checkbox', { name: teacherName, exact: true }).check()
      await dialog.getByLabel('Em que turmas').selectOption('EXCEPT')
      await dialog.getByRole('checkbox', { name: seeded.name, exact: true }).check()
      await dialog.getByRole('button', { name: 'Criar regra', exact: true }).click()
      await expect(dialog).toBeHidden()
    })

    await test.step('recarrega e vê as duas frases', async () => {
      await page.reload()
      await expectRouteReady(page, '/school-rules')
      await expect(rules).toHaveCount(2)
      await expect(rules.filter({ hasText: reservedSentence })).toHaveCount(1)
      await expect(rules.filter({ hasText: requiredSentence(seeded.name) })).toHaveCount(1)
    })

    await test.step('edita a turma exceto da sala obrigatória', async () => {
      const requiredRow = rules.filter({ hasText: requiredSentence(seeded.name) })
      await requiredRow.getByRole('button', { name: /^Editar:/ }).click()
      await dialog.getByRole('checkbox', { name: seeded.name, exact: true }).uncheck()
      await dialog.getByRole('checkbox', { name: otherClass.name, exact: true }).check()
      await dialog.getByRole('button', { name: 'Guardar alterações', exact: true }).click()
      await expect(dialog).toBeHidden()
      await expect(rules.filter({ hasText: requiredSentence(otherClass.name) })).toHaveCount(1)
      await expect(rules.filter({ hasText: requiredSentence(seeded.name) })).toHaveCount(0)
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
    throw new globalThis.AggregateError([primaryError, cleanupError], 'Room rules journey and cleanup failed.')
  }
  if (primaryError) throw primaryError
  if (cleanupError) throw cleanupError
})
