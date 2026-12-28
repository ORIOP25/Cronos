import { expect, test } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  goTo,
  loginAsAdminReal,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  firstPublishedFutureSlot,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { publicLinkFor, setPublicLink } from '../utils/public-link.js'

const FREE_ROOMS_LINK = {
  tab: 'Salas livres',
  toggleLabel: 'Mostrar as salas livres num link público',
  endpoint: '/api/v1/school/settings/free-rooms',
}

test('as salas livres abrem no telemóvel pelo link público, sem sessão', async ({ page, browser }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  await loginAsAdminReal(page)
  await goTo(page, '/dashboard')
  const classroom = await seedMinimalSchedulerInputs(page)
  await generateAndApproveThroughUi(page)
  const lesson = await firstPublishedFutureSlot(page, classroom.id)

  await setPublicLink(page, { ...FREE_ROOMS_LINK, enabled: true })
  const link = await publicLinkFor(page, '/salas-livres/')
  expect(new URL(link).pathname).toMatch(/^\/salas-livres\/[A-Za-z0-9_-]{22}$/)
  const token = new URL(link).pathname.split('/').pop()
  const answer = await apiRequest(page, 'GET', `/public/free-rooms/${token}`)

  const visitorContext = await browser.newContext({ viewport: { width: 390, height: 844 } })
  try {
    const visitor = await visitorContext.newPage()
    allowApiFailure(visitor, { status: 404, url: '/api/v1/public/free-rooms/' })
    attachRuntimeGuards(visitor)
    const opened = await visitor.goto(link)
    expect(opened.headers()['x-robots-tag']).toBe('noindex, nofollow')
    await expect(visitor.getByRole('heading', { level: 1, name: answer.school_name })).toBeVisible()
    await expect(visitor.getByRole('heading', { level: 2, name: 'Salas livres' })).toBeVisible()
    await expect(visitor.getByText(lesson.teacher.name)).toHaveCount(0)

    const daySelect = visitor.getByRole('combobox', { name: 'Dia' })
    await expect(daySelect).toBeVisible()
    const tomorrow = await daySelect.locator('option').nth(1).getAttribute('value')
    const loaded = visitor.waitForResponse((response) => (
      new URL(response.url()).pathname === `/api/v1/public/free-rooms/${token}`
      && new URL(response.url()).searchParams.get('day') === tomorrow
    ))
    await daySelect.selectOption(tomorrow)
    expect((await loaded).status()).toBe(200)
    await expect(daySelect).toHaveValue(tomorrow)
    await expect(visitor).toHaveURL(new RegExp(`[?&]dia=${tomorrow}`))

    await goTo(page, '/config')
    await page.getByRole('tab', { name: FREE_ROOMS_LINK.tab, exact: true }).click()
    await expect(page.getByRole('button', { name: 'Gerar novo link' })).toBeVisible()
    const regenerated = page.waitForResponse((response) => (
      new URL(response.url()).pathname === `${FREE_ROOMS_LINK.endpoint}/regenerate`
      && response.request().method() === 'POST'
    ))
    await page.getByRole('button', { name: 'Gerar novo link' }).click()
    await page.getByRole('dialog').getByRole('button', { name: 'Gerar novo link' }).click()
    expect((await regenerated).status()).toBe(200)
    await expect.poll(() => publicLinkFor(page, '/salas-livres/')).not.toBe(link)

    await visitor.reload()
    await expect(visitor.getByRole('heading', { name: 'Esta ligação não está disponível.' })).toBeVisible()
  } finally {
    await visitorContext.close()
  }
})
