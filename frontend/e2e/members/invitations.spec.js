import { createClerkClient } from '@clerk/backend'
import { setupClerkTestingToken } from '@clerk/testing/playwright'
import { test, expect } from '@playwright/test'
import {
  attachRuntimeGuards,
  expectNoAppCrash,
  goTo,
  loginAsAdminReal,
  expectRouteReady,
} from '../utils/clerk-helpers.js'
import { createE2eRunKey, E2E_BASE_URL } from '../utils/e2e-config.js'
import { apiRequest } from '../utils/scheduler-fixtures.js'
import { revokePendingInvitation } from '../utils/clerk-invitation-cleanup.js'

test.use({ storageState: '.auth/admin.json' })

let createdInvitation

function requiredTestEmail(name) {
  const value = process.env[name]
  if (!value?.toLowerCase().endsWith('+clerk_test@example.com')) {
    throw new Error(`${name} must be a Clerk reserved test email.`)
  }
  return value
}

async function openMemberForm(page) {
  await page.getByRole('button', { name: 'Adicionar membro' }).click()
  await expect(page.getByRole('heading', { name: 'Adicionar membro' })).toBeVisible()
}

async function fillTeacher(page, { name, email, access }) {
  await page.getByLabel('Nome').fill(name)
  await page.getByLabel('Email').fill(email)
  await page.getByLabel('Tipo de membro').selectOption('teacher')
  await page.getByLabel('Acesso do professor').selectOption(access)
}

async function saveAndExpect(page, expectedStatus, submitLabel = 'Adicionar membro') {
  const responsePromise = page.waitForResponse((response) => (
    response.url().includes('/api/v1/members')
      && ['POST', 'PATCH'].includes(response.request().method())
  ))
  await page.getByRole('dialog').getByRole('button', { name: submitLabel, exact: true }).click()
  const response = await responsePromise
  expect(response.status()).toBe(expectedStatus)
  const body = await response.json()
  await expect(page.getByRole('heading', { name: /Adicionar membro|Editar membro/ })).toHaveCount(0)
  await expectNoAppCrash(page)
  return body
}

async function completeVisibleInvitationAuth(page, email) {
  await expect(page).toHaveURL(/\/(?:login|register)(?:[/?#].*)?$/, { timeout: 30_000 })
  const emailInput = page.locator('input[type="email"]:visible').first()
  if (await emailInput.isVisible().catch(() => false)) {
    await emailInput.fill(email)
    await expect(emailInput).toHaveValue(email)
    await page.getByRole('button', { name: /continuar|continue|entrar|criar conta/i }).last().click()
  }

  // Clerk can take longer than the attempts below to show the form of the invitation.
  await expect(page.locator('input[name="code"], input[name="firstName"], input[name="password"]').first())
    .toBeVisible({ timeout: 30_000 })
  for (let attempt = 0; attempt < 6; attempt += 1) {
    const codeInput = page.locator('input[name="code"]')
    if (await codeInput.isVisible().catch(() => false)) {
      await codeInput.fill('424242')
      await page.getByRole('button', { name: /continuar|continue|verificar|confirmar/i }).last().click()
    }
    const firstName = page.locator('input[name="firstName"]')
    if (await firstName.isVisible().catch(() => false)) await firstName.fill('Cronos')
    const lastName = page.locator('input[name="lastName"]')
    if (await lastName.isVisible().catch(() => false)) await lastName.fill('Professor')
    const password = page.locator('input[name="password"]')
    if (await password.isVisible().catch(() => false)) await password.fill('Cronos-E2E-Password-123!')
    const consent = page.getByRole('checkbox').first()
    if (await consent.isVisible().catch(() => false) && !(await consent.isChecked())) {
      await consent.click()
      await expect(consent).toBeChecked()
    }
    if (/\/(?:foundation|dashboard|my-availability|my-schedules|my-progress)(?:[/?#]|$)/.test(page.url())) return
    const continueButton = page.getByRole('button', { name: /continuar|continue|verificar|confirmar|entrar|criar conta/i }).last()
    if (await continueButton.isVisible().catch(() => false)) await continueButton.click()
    await page.waitForTimeout(1000)
  }
  await expect(page).toHaveURL(/\/(?:foundation|dashboard|my-availability|my-schedules|my-progress)(?:[/?#]|$)/, { timeout: 30_000 })
}

test.describe.serial('Member invitations — real Clerk', () => {
  test.describe.configure({ retries: 0 })

  test.beforeEach(async ({ page }) => {
    attachRuntimeGuards(page)
    await loginAsAdminReal(page)
    await goTo(page, '/members')
  })

  test('creates a platform teacher with Clerk millisecond expiry', async ({ page }) => {
    const email = `cronos-invite-${createE2eRunKey()}+clerk_test@example.com`
    await openMemberForm(page)
    await fillTeacher(page, {
      name: 'E2E Platform Teacher',
      email,
      access: 'platform',
    })
    createdInvitation = { ...await saveAndExpect(page, 201), email }
    expect(createdInvitation.clerk_invitation_id).toMatch(/^orginv_/)

    const row = page.getByRole('row').filter({ hasText: email })
    await expect(row).toContainText('Convite pendente')
    await expect(row).toContainText('Convite enviado; aguarda aceitação.')
  })

  test('accepts the invitation through the visible Clerk flow and auto-activates the unique organization', async ({ browser, page }) => {
    test.setTimeout(120_000)
    const email = createdInvitation.email
    const secretKey = process.env.CLERK_SECRET_KEY
    if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for invitation E2E.')
    if (!createdInvitation?.clerk_invitation_id) throw new Error('The invitation creation response was not captured.')

    const configuredOrganizationId = process.env.E2E_CLERK_ORG_ID
    if (!configuredOrganizationId) {
      await page.waitForFunction(
        () => Boolean(window.Clerk?.organization?.id),
        null,
        { timeout: 30_000 },
      )
    }
    await page.waitForFunction(
      () => Boolean(window.Clerk?.user?.id),
      null,
      { timeout: 30_000 },
    )
    const { adminUserId } = await page.evaluate(() => ({
      adminUserId: window.Clerk?.user?.id,
    }))
    const organizationId = configuredOrganizationId || await page.evaluate(
      () => window.Clerk?.organization?.id,
    )
    if (!organizationId || !adminUserId) {
      throw new Error('The authenticated Clerk organization and admin user are required.')
    }
    const client = createClerkClient({ secretKey })
    const invitation = await client.organizations.getOrganizationInvitation({
      organizationId,
      invitationId: createdInvitation.clerk_invitation_id,
    })
    expect(invitation.url).toBeTruthy()

    const inviteContext = await browser.newContext({ storageState: { cookies: [], origins: [] } })
    const invitePage = await inviteContext.newPage()
    const failures = []
    try {
      invitePage.on('response', (response) => {
        let url
        try {
          url = new URL(response.url())
        } catch {
          return
        }
        if (
          url.protocol !== 'https:'
          || !url.hostname.endsWith('.clerk.accounts.dev')
          || url.pathname !== '/v1/tickets/accept'
        ) return
        const request = response.request()
        const headers = response.headers()
        const mitigated = headers['cf-mitigated']
        console.log(
          '[invitation] /v1/tickets/accept'
          + ` method=${request.method()} resourceType=${request.resourceType()}`
          + ` navigation=${request.isNavigationRequest()} status=${response.status()}`
          + ` contentType=${headers['content-type']} cf-ray=${headers['cf-ray']}`
          + (mitigated ? ` cf-mitigated=${mitigated}` : '')
          + ` retry-after=${headers['retry-after']}`,
        )
      })
      attachRuntimeGuards(invitePage)
      await setupClerkTestingToken({ page: invitePage })
      await invitePage.goto(invitation.url, { waitUntil: 'domcontentloaded' })
      await completeVisibleInvitationAuth(invitePage, email)
      await invitePage.waitForFunction((id) => window.Clerk?.organization?.id === id, organizationId)
      await expect.poll(
        () => invitePage.evaluate(async () => {
          const token = await window.Clerk.session.getToken()
          const response = await fetch('/api/v1/members/me', { headers: { Authorization: `Bearer ${token}` } })
          return response.ok ? (await response.json()).capabilities : null
        }),
        { timeout: 60_000 },
      ).toContain('teacher')
      await invitePage.goto(`${E2E_BASE_URL}/my-schedules`, { waitUntil: 'domcontentloaded' })
      await expectRouteReady(invitePage, '/my-schedules')

      const invitedUsers = await client.users.getUserList({ emailAddress: [email] })
      expect(invitedUsers.data).toHaveLength(1)
      const invitedUserId = invitedUsers.data[0].id
      await invitePage.evaluate(() => window.Clerk.signOut())
      const signInToken = await client.signInTokens.createSignInToken({
        userId: invitedUserId,
        expiresInSeconds: 300,
      })
      const signInUrl = new URL(signInToken.url)
      signInUrl.searchParams.set('redirect_url', new URL('/my-schedules', E2E_BASE_URL).toString())
      await setupClerkTestingToken({ page: invitePage })
      await invitePage.goto(signInUrl.toString(), { waitUntil: 'domcontentloaded' })
      await expect(invitePage).toHaveURL(/\/my-schedules(?:[/?#].*)?$/, { timeout: 30_000 })
      await invitePage.waitForFunction((id) => window.Clerk?.organization?.id === id, organizationId)
      await invitePage.goto(`${E2E_BASE_URL}/my-schedules`, { waitUntil: 'domcontentloaded' })
      await expectRouteReady(invitePage, '/my-schedules')
    } catch (error) {
      failures.push(error)
    } finally {
      try {
        await inviteContext.close()
      } catch (error) {
        failures.push(error)
      }
      try {
        const users = await client.users.getUserList({ emailAddress: [email] })
        for (const user of users.data ?? []) {
          const memberships = await client.organizations.getOrganizationMembershipList({
            organizationId,
            userId: [user.id],
          })
          for (const membership of memberships.data ?? []) {
            await client.organizations.deleteOrganizationMembership({
              organizationId,
              userId: membership.publicUserData?.userId || user.id,
              requestingUserId: adminUserId,
            })
          }
          await client.users.deleteUser(user.id)
        }
        await revokePendingInvitation(client, {
          organizationId,
          invitationId: createdInvitation.clerk_invitation_id,
          email,
          requestingUserId: adminUserId,
        })
      } catch (error) {
        failures.push(error)
      }
    }
    if (failures.length === 1) throw failures[0]
    if (failures.length > 1) {
      throw new globalThis.AggregateError(failures, 'Invitation E2E cleanup failed', { cause: failures[0] })
    }
  })

  test('links an already existing Clerk user to the organization and verifies teacher access', async ({ browser, page }) => {
    test.setTimeout(120_000)
    const secretKey = process.env.CLERK_SECRET_KEY
    if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for invitation E2E.')
    const email = `cronos-existing-${createE2eRunKey()}+clerk_test@example.com`
    const client = createClerkClient({ secretKey })
    const user = await client.users.createUser({
      emailAddress: [email],
      firstName: 'Cronos',
      lastName: 'Existing',
      skipPasswordRequirement: true,
      legalAcceptedAt: new Date(),
    })
    const configuredOrganizationId = process.env.E2E_CLERK_ORG_ID
    if (!configuredOrganizationId) {
      await page.waitForFunction(
        () => Boolean(window.Clerk?.organization?.id),
        null,
        { timeout: 30_000 },
      )
    }
    await page.waitForFunction(
      () => Boolean(window.Clerk?.user?.id),
      null,
      { timeout: 30_000 },
    )
    const { organizationId: activeOrganizationId, adminUserId } = await page.evaluate(() => ({
      organizationId: window.Clerk?.organization?.id,
      adminUserId: window.Clerk?.user?.id,
    }))
    const organizationId = configuredOrganizationId || activeOrganizationId
    if (!organizationId || !adminUserId) {
      throw new Error('The authenticated Clerk organization and admin user are required.')
    }
    try {
      await openMemberForm(page)
      await fillTeacher(page, { name: 'E2E Existing Teacher', email, access: 'platform' })
      const member = await saveAndExpect(page, 201)
      expect(member.access_status).toBe('active')
      expect(member.clerk_membership_id).toBeTruthy()

      const context = await browser.newContext({ storageState: { cookies: [], origins: [] } })
      const invitedPage = await context.newPage()
      try {
        attachRuntimeGuards(invitedPage)
        const ticket = await client.signInTokens.createSignInToken({ userId: user.id, expiresInSeconds: 300 })
        const ticketUrl = new URL(ticket.url)
        ticketUrl.searchParams.set('redirect_url', new URL('/my-schedules', E2E_BASE_URL).toString())
        await setupClerkTestingToken({ page: invitedPage })
        await invitedPage.goto(ticketUrl.toString(), { waitUntil: 'domcontentloaded' })
        await expect(invitedPage).toHaveURL(/\/my-schedules(?:[/?#].*)?$/, { timeout: 30_000 })
        await invitedPage.waitForFunction((id) => window.Clerk?.organization?.id === id, organizationId)
        await expectRouteReady(invitedPage, '/my-schedules')
      } finally {
        await context.close()
      }
    } finally {
      const memberships = await client.organizations.getOrganizationMembershipList({
        organizationId,
        userId: [user.id],
      })
      for (const membership of memberships.data ?? []) {
        await client.organizations.deleteOrganizationMembership({
          organizationId,
          userId: membership.publicUserData?.userId || user.id,
          requestingUserId: adminUserId,
        })
      }
      await client.users.deleteUser(user.id)
    }
  })

  test('converts a scheduler-only teacher to platform access', async ({ page }) => {
    const email = requiredTestEmail('E2E_CLERK_INVITE_CONVERT_EMAIL')
    await openMemberForm(page)
    await fillTeacher(page, {
      name: 'E2E Converted Teacher',
      email,
      access: 'scheduler_only',
    })
    await saveAndExpect(page, 201)

    const row = page.getByRole('row').filter({ hasText: email })
    await expect(row).toContainText('Sem acesso')
    await row.getByRole('button', { name: 'Editar membro' }).click()
    await expect(page.getByRole('heading', { name: 'Editar membro' })).toBeVisible()
    await page.getByLabel('Acesso do professor').selectOption('platform')
    await saveAndExpect(page, 200, 'Guardar alterações')
    await expect(row).toContainText('Convite pendente')
    await expect(row).toContainText('Convite enviado; aguarda aceitação.')
  })
})

test.describe('Teacher without an email', () => {
  test.beforeEach(async ({ page }) => {
    attachRuntimeGuards(page)
    await loginAsAdminReal(page)
    await goTo(page, '/members')
  })

  test('is created with a process number only and listed as "Sem acesso"', async ({ page }) => {
    const processNumber = `00${createE2eRunKey()}`
    await openMemberForm(page)
    await fillTeacher(page, { name: 'E2E Teacher Without Email', email: '', access: 'scheduler_only' })
    await page.getByLabel('Número de processo').fill(processNumber)
    const created = await saveAndExpect(page, 201)
    try {
      expect(created.email).toBeNull()
      expect(created.process_number).toBe(processNumber)

      const row = page.getByRole('row').filter({ hasText: processNumber })
      await expect(row).toContainText('E2E Teacher Without Email')
      await expect(row).toContainText('Sem acesso')
    } finally {
      await apiRequest(page, 'POST', `/members/${created.id}/remove`)
    }
  })
})
