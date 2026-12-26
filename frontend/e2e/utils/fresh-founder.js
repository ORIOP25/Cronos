import { createPageObjects } from '@clerk/testing/playwright/unstable'
import { setupClerkTestingToken } from '@clerk/testing/playwright'
import { expect } from '@playwright/test'
import { createE2eRunKey, E2E_BASE_URL } from './e2e-config.js'
import {
  CLERK_LEGAL_UNSAFE_METADATA,
  expectFoundationReady,
  expectRouteReady,
} from './clerk-helpers.js'

export function withTimeout(operation, label, timeoutMs = 30_000) {
  let timeoutId
  const timeout = new Promise((_, reject) => {
    timeoutId = setTimeout(() => reject(new Error(`${label} timed out after ${timeoutMs}ms`)), timeoutMs)
  })
  return Promise.race([Promise.resolve().then(operation), timeout]).finally(() => clearTimeout(timeoutId))
}

async function signInWithTicket(page, client, userId, organizationName) {
  const ticket = await withTimeout(
    () => client.signInTokens.createSignInToken({ userId, expiresInSeconds: 300 }),
    'Clerk E2E sign-in token creation',
  )
  const ticketUrl = new URL(ticket.url)
  ticketUrl.searchParams.set('redirect_url', new URL('/foundation', E2E_BASE_URL).toString())
  await setupClerkTestingToken({ page })
  await page.goto(ticketUrl.toString(), { waitUntil: 'domcontentloaded' })
  await expect.poll(() => page.url(), { timeout: 30_000 }).toMatch(
    /\/(?:foundation|tasks\/choose-organization)(?:[/?#]|$)/,
  )
  if (/\/tasks\/choose-organization(?:[/?#]|$)/.test(page.url())) {
    const clerkPages = createPageObjects({ page, baseURL: E2E_BASE_URL })
    await withTimeout(
      () => clerkPages.sessionTask.resolveForceOrganizationSelectionTask({ name: organizationName }),
      'Clerk E2E organization selection',
    )
  }
  await expect.poll(() => page.url(), { timeout: 30_000 }).toMatch(
    /\/foundation(?:[/?#]|$)/,
  )
  await page.waitForFunction(() => window.Clerk?.user != null, null, { timeout: 30_000 })
}

export async function createFreshFounder(page, client, label) {
  const runKey = createE2eRunKey()
  const emailLabel = label.toLowerCase().replace(/[^a-z0-9]+/g, '-')
  const email = `cronos-${emailLabel.slice(0, 12)}-${runKey}+clerk_test@example.com`
  const organizationName = `Cronos ${label} ${runKey}`
  const user = await withTimeout(
    () => client.users.createUser({
      emailAddress: [email],
      firstName: 'Cronos',
      lastName: 'E2E',
      skipPasswordRequirement: true,
      legalAcceptedAt: new Date(),
      unsafeMetadata: CLERK_LEGAL_UNSAFE_METADATA,
      createOrganizationEnabled: true,
    }),
    'Clerk E2E user creation',
  )

  let organizationId
  try {
    await signInWithTicket(page, client, user.id, organizationName)
    await expectFoundationReady(page)
    await page.waitForFunction(() => window.Clerk?.organization?.id?.startsWith('org_'), null, {
      timeout: 30_000,
    })
    organizationId = await page.evaluate(() => window.Clerk.organization.id)
    await expect(page.locator('#school_start_date')).toBeEnabled({ timeout: 30_000 })
    return { email, userId: user.id, organizationId, organizationName }
  } catch (error) {
    if (organizationId) {
      try { await client.organizations.deleteOrganization(organizationId) } catch { /* best effort */ }
    } else {
      try { await cleanupOrganizationByName(client, organizationName) } catch { /* best effort */ }
    }
    try { await client.users.deleteUser(user.id) } catch { /* best effort */ }
    throw error
  }
}

// Activates the school of a fresh founder, so a journey never touches the shared
// disposable E2E organization.
export async function completeFoundation(page, dates) {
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

export async function cleanupOrganizationByName(client, organizationName) {
  if (!organizationName) return
  const result = await withTimeout(
    () => client.organizations.getOrganizationList({ query: organizationName, limit: 100 }),
    `Clerk E2E organization lookup ${organizationName}`,
  )
  const organization = (result.data ?? []).find((item) => item.name === organizationName)
  if (organization) {
    await withTimeout(
      () => client.organizations.deleteOrganization(organization.id),
      `Clerk E2E organization cleanup ${organization.id}`,
    )
  }
}

export async function signInFreshFounder(page, client, founder) {
  await signInWithTicket(page, client, founder.userId, founder.organizationName)
  await page.evaluate(async (organizationId) => {
    await window.Clerk.setActive({ organization: organizationId })
  }, founder.organizationId)
  await page.waitForFunction(
    (organizationId) => window.Clerk?.organization?.id === organizationId,
    founder.organizationId,
    { timeout: 30_000 },
  )
  await page.goto(`${E2E_BASE_URL}/foundation`, { waitUntil: 'domcontentloaded' })
  await expectFoundationReady(page)
  await expect(page.locator('#school_start_date')).toBeEnabled({ timeout: 30_000 })
}

export async function cleanupFreshFounder(client, founder) {
  const errors = []
  if (founder?.organizationId) {
    try {
      await withTimeout(
        () => client.organizations.deleteOrganization(founder.organizationId),
        `Clerk E2E organization cleanup ${founder.organizationId}`,
      )
    } catch (error) {
      errors.push(error)
    }
  }
  if (founder?.userId) {
    try {
      await withTimeout(
        () => client.users.deleteUser(founder.userId),
        `Clerk E2E user cleanup ${founder.userId}`,
      )
    } catch (error) {
      errors.push(error)
    }
  }
  if (errors.length) throw new Error(`Clerk E2E cleanup failed (${errors.length} operation(s))`)
}
