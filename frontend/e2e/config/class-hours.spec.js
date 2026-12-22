import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import { attachRuntimeGuards, expectNoAppCrash, expectRouteReady, goTo } from '../utils/clerk-helpers.js'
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

test('horas das turmas: limites e dois turnos de almoço ficam guardados', async ({ page }, testInfo) => {
  test.setTimeout(180_000)

  attachRuntimeGuards(page)
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the class hours journey.')
  const client = createClerkClient({ secretKey })
  const founder = await createFreshFounder(page, client, 'ClassHours')
  const turns = [['12:25', '13:25'], ['13:25', '14:25']]

  try {
    await completeFoundation(page, nextSchoolDates())
    await openClassHours(page)

    await page.getByLabel('Máximo de horas por dia').fill('7')
    await page.getByLabel('Máximo de horas por semana').fill('35')
    for (const [index, [start, end]] of turns.entries()) {
      await page.getByRole('button', { name: 'Adicionar turno de almoço' }).click()
      await page.getByLabel(`Início do turno ${index + 1}`).fill(start)
      await page.getByLabel(`Fim do turno ${index + 1}`).fill(end)
    }
    await page.getByRole('button', { name: 'Guardar', exact: true }).click()
    await expect(page.getByText('Horas das turmas guardadas.')).toBeVisible()

    await page.reload()
    await openClassHours(page)
    await expect(page.getByLabel('Máximo de horas por dia')).toHaveValue('7')
    await expect(page.getByLabel('Máximo de horas por semana')).toHaveValue('35')
    for (const [index, [start, end]] of turns.entries()) {
      await expect(page.getByLabel(`Início do turno ${index + 1}`)).toHaveValue(start)
      await expect(page.getByLabel(`Fim do turno ${index + 1}`)).toHaveValue(end)
    }

    await page.setViewportSize({ width: 375, height: 900 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath('class-hours-375.png') })
    await expectNoAppCrash(page)
  } finally {
    await cleanupFreshFounder(client, founder)
  }
})
