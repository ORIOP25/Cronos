import { createClerkClient } from '@clerk/backend'
import { expect, test } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  goTo,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, completeFoundation, createFreshFounder } from '../utils/fresh-founder.js'
import { formatDateInput } from '../../src/utils/formatUtils.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS)
  .toISOString()
  .slice(0, 10)

test('exportar horários em PDF e ZIP com registo e aviso de semana não publicada', async ({ page }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the export journey.')
  const client = createClerkClient({ secretKey })

  let founder
  try {
    founder = await createFreshFounder(page, client, 'Exports')
    const today = new Date().toISOString().slice(0, 10)
    await completeFoundation(page, {
      schoolStartDate: today,
      schoolHardEndDate: addDays(today, 60),
    })
    await seedMinimalSchedulerInputs(page, founder.email)
    await generateAndApproveThroughUi(page)

    await goTo(page, '/exports')
    await expect(page.getByRole('heading', { name: 'Exportar', exact: true })).toBeVisible()
    const initialDate = page.getByLabel('Data inicial', { exact: true })
    const finalDate = page.getByLabel('Data final', { exact: true })
    await expect(initialDate).toHaveValue(/\d{2}\/\d{2}\/\d{4}/)
    await expect(finalDate).toHaveValue(/\d{2}\/\d{2}\/\d{4}/)

    const context = await apiRequest(page, 'GET', '/exports/context')
    expect(context.unpublished_warning).toBe(false)

    const exportsTable = page.getByRole('table', { name: 'Registo de exportações' })
    const downloads = [
      {
        button: 'Horários das turmas (PDF)',
        file: `turmas-${context.date_from}-${context.date_to}.pdf`,
        type: 'Turmas (PDF)',
      },
      {
        button: 'Horários dos professores (PDF)',
        file: `professores-${context.date_from}-${context.date_to}.pdf`,
        type: 'Professores (PDF)',
      },
      {
        button: 'Um PDF para cada (ZIP)',
        file: `horarios-${context.date_from}-${context.date_to}.zip`,
        type: 'ZIP',
      },
    ]
    for (const [index, item] of downloads.entries()) {
      const downloadPromise = page.waitForEvent('download')
      await page.getByRole('button', { name: item.button, exact: true }).click()
      const download = await downloadPromise
      expect(await download.failure()).toBeNull()
      expect(download.suggestedFilename()).toBe(item.file)
      await expect(exportsTable).toBeVisible()
      await expect(exportsTable.getByRole('row')).toHaveCount(index + 2)
      await expect(exportsTable.getByRole('cell', { name: item.type, exact: true })).toBeVisible()
    }

    const publication = await apiRequest(page, 'PUT', '/scheduler/publication/settings', {
      enabled: true,
    })
    expect(publication.published_until).toBeTruthy()

    // With the default range ending on the published day there is no warning.
    await goTo(page, '/exports')
    await expect(page.getByRole('heading', { name: 'Exportar', exact: true })).toBeVisible()
    const publishedContext = await apiRequest(page, 'GET', '/exports/context')
    expect(publishedContext.publish_by_periods_enabled).toBe(true)
    expect(publishedContext.unpublished_warning).toBe(false)
    await expect(page.getByText('Estas semanas ainda não estão publicadas', { exact: true })).toHaveCount(0)

    // Moving the end date into the following, unpublished week raises the warning.
    const unpublishedEnd = addDays(publishedContext.date_to, 7)
    await page.getByLabel('Data final', { exact: true }).fill(formatDateInput(unpublishedEnd))
    await expect(page.getByText('Estas semanas ainda não estão publicadas', { exact: true })).toBeVisible()
  } finally {
    await cleanupFreshFounder(client, founder)
  }
})
