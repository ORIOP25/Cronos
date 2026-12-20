import { expect, test } from '@playwright/test'
import {
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
  loginAsTeacherReal,
} from '../utils/clerk-helpers.js'

const SCHOOL_MARKS = ['Aulas', 'Adicionais', 'Cargos', 'Em branco']

function waitForAvailabilitySave(page) {
  return page.waitForResponse((response) => (
    response.url().includes('/api/v1/teachers/me/availability') &&
    response.request().method() === 'PUT' &&
    response.status() === 200
  ))
}

test.describe('Teacher Self-Service — Availability Painting', () => {
  test.beforeEach(async ({ page }) => {
    attachRuntimeGuards(page)
    await loginAsTeacherReal(page)
  })

  test('loads availability matrix with school marks and allows painting them', async ({ page }) => {
    await goTo(page, '/my-availability')
    await expectRouteReady(page, '/my-availability')

    // 1. Availability grid and toolbar are rendered with the school marks.
    const toolbar = page.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
    await expect(toolbar).toBeVisible()
    const toolLabels = (await toolbar.getByRole('button').allTextContents()).map((label) => label.trim())
    expect(toolLabels).toEqual(SCHOOL_MARKS)
    const grid = page.locator('.availability-grid')
    await expect(grid).toBeVisible()
    const hadProposal = !(await page.getByText(/Sem proposta: disponível a qualquer hora/).isVisible())

    // 2. Select a mark different from the persisted value on the first cell.
    const cells = page.locator('button[data-timeslot-id]')
    await expect(cells).not.toHaveCount(0)
    const firstCell = cells.first()
    const originalLabel = await firstCell.getAttribute('aria-label')
    const originalMark = originalLabel?.match(/estado guardado: ([^,]+)/i)?.[1]
    expect(originalMark).toBeTruthy()
    const changedMark = SCHOOL_MARKS.find((name) => name !== originalMark)
    expect(changedMark).toBeTruthy()
    await toolbar.getByRole('button', { name: new RegExp(`^${changedMark}$`, 'i') }).click()

    // 3. Paint, save, reload, and verify the persisted value.
    await firstCell.click()
    await expect(page.locator('.availability-toolbar__status')).toContainText(/1 bloco alterado/i)
    const saveButton = page.getByRole('button', { name: /guardar disponibilidade/i })
    await expect(saveButton).toBeEnabled()
    const saveResponse = waitForAvailabilitySave(page)
    await saveButton.click()
    await saveResponse
    await expect(page.locator('.availability-toolbar__status')).toContainText(/0 blocos alterados/i)

    await page.reload({ waitUntil: 'domcontentloaded' })
    await expectRouteReady(page, '/my-availability')
    await expect(cells.first()).toHaveAttribute('aria-label', new RegExp(`estado guardado: ${changedMark}`, 'i'))

    // Restore the shared E2E teacher fixture. A teacher without a proposal is
    // free everywhere, so restoring it needs Aulas on every block; a saved grid
    // gets its original mark back on the first cell.
    if (hadProposal) {
      await toolbar.getByRole('button', { name: new RegExp(`^${originalMark}$`, 'i') }).click()
      await firstCell.click()
    } else {
      await toolbar.getByRole('button', { name: 'Aulas', exact: true }).click()
      const total = await cells.count()
      for (let index = 0; index < total; index += 1) {
        await cells.nth(index).click()
      }
    }
    const restoreResponse = waitForAvailabilitySave(page)
    await saveButton.click()
    await restoreResponse

    await expectNoAppCrash(page)
  })
})
