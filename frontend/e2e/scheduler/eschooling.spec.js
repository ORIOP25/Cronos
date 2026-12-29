import { createClerkClient } from '@clerk/backend'
import { expect, test } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  goTo,
} from '../utils/clerk-helpers.js'
import {
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, completeFoundation, createFreshFounder } from '../utils/fresh-founder.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS)
  .toISOString()
  .slice(0, 10)

const NOTICE = 'O ficheiro fica disponível quando a escola entregar o modelo oficial.'

test('passar horários para o eSchooling, preencher códigos e registar a passagem', async ({ page }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the eSchooling journey.')
  const client = createClerkClient({ secretKey })

  let founder
  try {
    founder = await createFreshFounder(page, client, 'eSchooling')
    const today = new Date().toISOString().slice(0, 10)
    await completeFoundation(page, {
      schoolStartDate: today,
      schoolHardEndDate: addDays(today, 60),
    })
    await seedMinimalSchedulerInputs(page, founder.email)
    await generateAndApproveThroughUi(page)

    await goTo(page, '/config?tab=eschooling')
    const toggle = page.getByRole('checkbox', { name: 'Passar horários para o eSchooling' })
    await expect(toggle).not.toBeChecked()
    const enabling = page.waitForResponse((response) => (
      new URL(response.url()).pathname === '/api/v1/exports/eschooling/settings'
      && response.request().method() === 'PUT'
    ))
    await toggle.click()
    expect((await enabling).status()).toBe(200)
    await expect(toggle).toBeChecked()

    await goTo(page, '/exports')
    await expect(page.getByRole('heading', { name: 'Exportar', exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'eSchooling', exact: true })).toBeVisible()
    await expect(page.getByText(NOTICE, { exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Códigos em falta' })).toBeVisible()

    const markPassed = page.getByRole('button', { name: 'Marcar como passado', exact: true })
    await expect(markPassed).toBeDisabled()

    let codeCounter = 1
    for (let attempt = 0; attempt < 8; attempt += 1) {
      const inputs = page.locator('.eschooling-code input')
      const remaining = await inputs.count()
      if (remaining === 0) break
      const row = page.locator('.eschooling-code').filter({ has: page.locator('input') }).first()
      const input = row.locator('input')
      await input.fill(`ES${codeCounter}`)
      codeCounter += 1
      const saved = page.waitForResponse((response) => (
        new URL(response.url()).pathname === '/api/v1/exports/eschooling/verify'
        && response.request().method() === 'GET'
      ))
      await row.getByRole('button', { name: 'Guardar', exact: true }).click()
      expect((await saved).status()).toBe(200)
      await expect(inputs).toHaveCount(remaining - 1)
    }

    await expect(page.locator('.eschooling-code input')).toHaveCount(0)
    await expect(markPassed).toBeEnabled()
    const marking = page.waitForResponse((response) => (
      new URL(response.url()).pathname === '/api/v1/exports/eschooling/mark-passed'
      && response.request().method() === 'POST'
    ))
    await markPassed.click()
    const marked = await marking
    expect(marked.status(), await marked.text()).toBe(200)

    await expect(page.getByText(/Última passagem:/)).toBeVisible()
    const historyTable = page.getByRole('table', { name: 'Registo de exportações' })
    await expect(historyTable.getByRole('cell', { name: 'eSchooling', exact: true })).toBeVisible()
  } finally {
    await cleanupFreshFounder(client, founder)
  }
})
