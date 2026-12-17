import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import { apiRequest } from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'

// An invented workbook with two classes of one course that share a joint
// module. It carries only the sheets the import reads (DSD, Matrizes,
// Abreviaturas) and no real school data.
const WORKBOOK = path.join(path.dirname(fileURLToPath(import.meta.url)), '../fixtures/school-plan-example.xlsx')
const FIRST_CLASS = '10EXA-A'
const SECOND_CLASS = '10EXA-B'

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

async function loadWorkbook(page) {
  await goTo(page, '/imports')
  await page.getByLabel('Selecionar ficheiros CSV ou Excel (.xlsx)').setInputFiles(WORKBOOK)
  await expect(page.getByText('Resultado da verificação')).toBeVisible({ timeout: 30_000 })
}

test.describe.configure({ mode: 'serial' })

test('an admin loads the school plan workbook, types the pupils and sees the new classes', async ({ page }) => {
  test.setTimeout(600_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the school plan import journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'School Plan Import')
    await completeFoundation(page, nextSchoolDates())

    await test.step('validates the workbook and asks the pupils of each new class', async () => {
      await loadWorkbook(page)
      await expect(page.getByRole('table', { name: 'Turmas novas' })).toBeVisible()
      await expect(page.getByRole('button', { name: 'Confirmar importação' })).toBeDisabled()
      await page.getByLabel(`Alunos da turma ${FIRST_CLASS}`).fill('24')
      await page.getByLabel(`Alunos da turma ${SECOND_CLASS}`).fill('22')
      await page.getByRole('button', { name: 'Verificar de novo' }).click()
      await expect(page.getByRole('button', { name: 'Confirmar importação' })).toBeEnabled({ timeout: 30_000 })
    })

    await test.step('confirms and finds the new class through the API and the page', async () => {
      await page.getByRole('button', { name: 'Confirmar importação' }).click()
      await expect(page.getByText('Importação concluída.')).toBeVisible({ timeout: 60_000 })
      const classes = await apiRequest(page, 'GET', '/classes/')
      expect(classes.map((item) => item.name)).toEqual(expect.arrayContaining([FIRST_CLASS, SECOND_CLASS]))
      await goTo(page, '/courses')
      await expectRouteReady(page, '/courses')
    })

    await test.step('loading the same file again says that nothing changed', async () => {
      await loadWorkbook(page)
      await expect(page.getByText('Nada mudou').first()).toBeVisible({ timeout: 30_000 })
      await expect(page.getByRole('button', { name: 'Confirmar importação' })).toHaveCount(0)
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
