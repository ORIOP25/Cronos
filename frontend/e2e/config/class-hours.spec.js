import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'
import { apiRequest, getNormalRoomTypeId, triggerScheduleGeneration } from '../utils/scheduler-fixtures.js'

const CLASS_NAME = 'E2E Hours Class'

function nextSchoolDates() {
  const start = new Date()
  start.setHours(12, 0, 0, 0)
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7) + 7)
  const end = new Date(start)
  end.setDate(end.getDate() + 60)
  const iso = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
  return {
    schoolStartDate: iso(start),
    schoolHardEndDate: iso(end),
    startYear: start.getFullYear(),
    endYear: Math.max(end.getFullYear(), start.getFullYear() + 1),
  }
}

// One class with a single 2 hour module: less than the 3 hour minimum of a day,
// so the proposal has to accept, and show, a short day.
async function seedShortModule(page, dates) {
  await apiRequest(page, 'POST', '/school/settings/', {
    school_start_date: dates.schoolStartDate,
    school_hard_end_date: dates.schoolHardEndDate,
    preferred_end_date: dates.schoolHardEndDate,
    repair_stability_window_days: 0,
  })
  const roomTypeId = await getNormalRoomTypeId(page)
  const subject = await apiRequest(page, 'POST', '/subjects/', {
    name: 'E2E Hours Subject',
    room_type_id: roomTypeId,
    modules: [{ name: 'E2E Hours Module', code: 'E2E-HOURS-1', hours_total: 2, order: 0 }],
  })
  const [founderMember] = (await apiRequest(page, 'GET', '/members')).items
  const teacher = await apiRequest(page, 'PATCH', `/members/${founderMember.id}`, {
    capabilities: Array.from(new Set([...founderMember.capabilities, 'teacher'])),
    teacher_access_mode: 'platform',
    subject_ids: [subject.id],
    lock_version: founderMember.lock_version,
  })
  await apiRequest(page, 'POST', '/rooms/', { name: 'E2E Hours Room', room_type_id: roomTypeId, capacity: 30 })
  const course = await apiRequest(page, 'POST', '/courses/', {
    name: 'E2E Hours Course',
    abbreviation: 'E2EHOURS',
    subject_ids: [subject.id],
    teacher_assignments: [],
    classes_config: [],
  })
  const classroom = await apiRequest(page, 'POST', `/courses/${course.id}/classes`, {
    name: CLASS_NAME,
    size: 20,
    grade_level: 10,
    start_year: dates.startYear,
    end_year: dates.endYear,
  })
  await apiRequest(page, 'POST', `/classes/${classroom.id}/subjects`, { subject_id: subject.id })
  await apiRequest(page, 'PATCH', `/classes/${classroom.id}/subjects/${subject.id}`, {
    teacher_id: teacher.teacher_id,
  })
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

async function openClassHours(page) {
  await goTo(page, '/config')
  await expectRouteReady(page, '/config')
  await page.getByRole('tab', { name: 'Horas das turmas', exact: true }).click()
  await expect(page.getByLabel('Máximo de horas por dia')).toBeVisible({ timeout: 30_000 })
}

test('horas das turmas: limites, turnos de almoço e exceção de dia curto na proposta', async ({ page }, testInfo) => {
  test.setTimeout(300_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the class hours journey.')
  const client = createClerkClient({ secretKey })
  const founder = await createFreshFounder(page, client, 'ClassHours')
  const turns = [['12:25', '13:25'], ['13:25', '14:25']]

  try {
    const dates = nextSchoolDates()
    await completeFoundation(page, dates)
    await openClassHours(page)

    // A new school is born with the recommended limits (F4-D02).
    await expect(page.getByLabel('Máximo de horas por dia')).toHaveValue('7')
    await expect(page.getByLabel('Máximo de horas por semana')).toHaveValue('35')
    await page.getByRole('checkbox', { name: 'Evitar dias curtos' }).check()
    for (const [index, [start, end]] of turns.entries()) {
      await page.getByRole('button', { name: 'Adicionar turno de almoço' }).click()
      await page.getByLabel(`Início do turno ${index + 1}`).fill(start)
      await page.getByLabel(`Fim do turno ${index + 1}`).fill(end)
    }
    await page.getByRole('button', { name: 'Guardar', exact: true }).click()
    await expect(page.getByText('Horas das turmas guardadas.')).toBeVisible()

    await page.reload()
    await openClassHours(page)
    await expect(page.getByRole('checkbox', { name: 'Evitar dias curtos' })).toBeChecked()
    for (const [index, [start, end]] of turns.entries()) {
      await expect(page.getByLabel(`Início do turno ${index + 1}`)).toHaveValue(start)
      await expect(page.getByLabel(`Fim do turno ${index + 1}`)).toHaveValue(end)
    }

    await page.setViewportSize({ width: 375, height: 900 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath('class-hours-375.png') })

    await page.setViewportSize({ width: 1280, height: 900 })
    await seedShortModule(page, dates)
    await goTo(page, '/schedules')
    await expectRouteReady(page, '/schedules')
    await triggerScheduleGeneration(page)

    const exceptions = page.getByTestId('proposal-exceptions')
    await expect(exceptions).toBeVisible({ timeout: 30_000 })
    await exceptions.getByText(/^Exceções/).click()
    await expect(exceptions.getByRole('listitem').first()).toContainText(CLASS_NAME)
    await expect(exceptions.getByRole('listitem').first()).toContainText('Dia curto:')
    await expectNoAppCrash(page)
  } finally {
    await cleanupFreshFounder(client, founder)
  }
})
