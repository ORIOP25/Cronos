import { createClerkClient } from '@clerk/backend'
import { setupClerkTestingToken } from '@clerk/testing/playwright'
import { expect, test } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  CLERK_LEGAL_UNSAFE_METADATA,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, completeFoundation, createFreshFounder } from '../utils/fresh-founder.js'
import { publicLinkFor, setPublicLink } from '../utils/public-link.js'
import { createE2eRunKey, E2E_BASE_URL } from '../utils/e2e-config.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => (
  new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10)
)
const weekStartOf = (isoDate) => (
  addDays(isoDate, -((new Date(`${isoDate}T00:00:00Z`).getUTCDay() + 6) % 7))
)
const formatDate = (isoDate) => {
  const [year, month, day] = isoDate.split('-')
  return `${day}/${month}/${year}`
}

const PUBLICATION_ENDPOINT = '/api/v1/scheduler/publication'
const CLASS_NAME = 'E2E Dashboard Class'

test('a direção publica por períodos e os links públicos escondem as semanas por publicar', async ({ page, browser }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the publication journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let teacherUserId
  try {
    founder = await createFreshFounder(page, client, 'Publication')
    const today = new Date().toISOString().slice(0, 10)
    await completeFoundation(page, {
      schoolStartDate: today,
      schoolHardEndDate: addDays(today, 60),
    })
    const teacherEmail = `cronos-pub-teacher-${createE2eRunKey()}+clerk_test@example.com`
    const teacherUser = await client.users.createUser({
      emailAddress: [teacherEmail],
      firstName: 'Cronos',
      lastName: 'Publication Teacher',
      skipPasswordRequirement: true,
      legalAcceptedAt: new Date(),
      unsafeMetadata: CLERK_LEGAL_UNSAFE_METADATA,
    })
    teacherUserId = teacherUser.id
    const teacherMember = await apiRequest(page, 'POST', '/members', {
      organization_display_name: 'E2E Publication Teacher',
      email: teacherEmail,
      capabilities: ['teacher'],
      teacher_access_mode: 'platform',
    })
    if (!teacherMember.teacher_id) {
      throw new Error('The publication teacher has no teacher profile.')
    }
    await seedMinimalSchedulerInputs(page, teacherEmail)
    await generateAndApproveThroughUi(page)

    // Turn the option on in /config.
    await goTo(page, '/config?tab=publication')
    const toggle = page.getByRole('checkbox', { name: 'Publicar por períodos' })
    await expect(toggle).not.toBeChecked()
    const enabling = page.waitForResponse((response) => (
      new URL(response.url()).pathname === `${PUBLICATION_ENDPOINT}/settings`
      && response.request().method() === 'PUT'
    ))
    await toggle.click()
    expect((await enabling).status()).toBe(200)
    await expect(toggle).toBeChecked()

    // Horários shows the bar with the published day.
    await goTo(page, '/schedules')
    await expectRouteReady(page, '/schedules')
    const initial = await apiRequest(page, 'GET', '/scheduler/publication')
    expect(initial.enabled).toBe(true)
    expect(initial.published_until).toBeTruthy()
    await expect(page.getByText(`Publicado até ${formatDate(initial.published_until)}`, { exact: true })).toBeVisible()

    // Publish the next four weeks in one click.
    await page.getByRole('button', {
      name: `Publicar até ${formatDate(initial.proposed_until)}`,
      exact: true,
    }).click()
    const confirmDialog = page.getByRole('dialog')
    await expect(confirmDialog).toContainText(`Publicar até ${formatDate(initial.proposed_until)}`)
    const publishing = page.waitForResponse((response) => (
      new URL(response.url()).pathname === PUBLICATION_ENDPOINT
      && response.request().method() === 'POST'
    ))
    await confirmDialog.getByRole('button', { name: 'Publicar', exact: true }).click()
    const publishedResponse = await publishing
    expect(publishedResponse.status(), await publishedResponse.text()).toBe(200)
    const published = await publishedResponse.json()
    expect(published.published_until).toBe(initial.proposed_until)
    await expect(confirmDialog).toBeHidden()
    await expect(page.getByText(`Publicado até ${formatDate(published.published_until)}`, { exact: true })).toBeVisible()

    // The teacher sees the published week and the cutoff in /my-schedules.
    const teacherContext = await browser.newContext()
    try {
      const teacherPage = await teacherContext.newPage()
      attachRuntimeGuards(teacherPage)
      allowApiFailure(teacherPage, { status: 404, url: '/api/v1/scheduler/drafts/current' })
      const teacherTicket = await client.signInTokens.createSignInToken({
        userId: teacherUserId,
        expiresInSeconds: 300,
      })
      const teacherTicketUrl = new URL(teacherTicket.url)
      teacherTicketUrl.searchParams.set(
        'redirect_url',
        new URL('/my-schedules', E2E_BASE_URL).toString(),
      )
      await setupClerkTestingToken({ page: teacherPage })
      await teacherPage.goto(teacherTicketUrl.toString(), { waitUntil: 'domcontentloaded' })
      await expect(teacherPage).toHaveURL(/\/my-schedules(?:[/?#].*)?$/, { timeout: 30_000 })
      await teacherPage.waitForFunction(
        (organizationId) => window.Clerk?.organization?.id === organizationId,
        founder.organizationId,
        { timeout: 30_000 },
      )
      await expectRouteReady(teacherPage, '/my-schedules')
      await expect(teacherPage.getByRole('region', { name: 'Horário semanal', exact: true })).toBeVisible()

      const teacherHorizon = await apiRequest(teacherPage, 'GET', '/schedule/me/horizon')
      expect(teacherHorizon.publish_by_periods_enabled).toBe(true)
      expect(teacherHorizon.published_until).toBe(published.published_until)
      const blockedWeekHeading = teacherPage.getByRole('heading', {
        name: `Publicado até ${formatDate(published.published_until)}`,
        exact: true,
      })
      await expect(blockedWeekHeading).toHaveCount(0)

      const unpublishedWeekStart = addDays(weekStartOf(published.published_until), 7)
      let visibleWeek = teacherHorizon.week_start_recommended
      while (visibleWeek < unpublishedWeekStart) {
        const nextWeek = addDays(visibleWeek, 7)
        const loadedWeek = teacherPage.waitForResponse((response) => (
          new URL(response.url()).pathname === '/api/v1/schedule/week'
          && new URL(response.url()).searchParams.get('week_start') === nextWeek
        ))
        await teacherPage.getByRole('button', { name: 'Próxima semana', exact: true }).click()
        expect((await loadedWeek).status()).toBe(200)
        visibleWeek = nextWeek
      }
      await expect(blockedWeekHeading).toBeVisible()
    } finally {
      await teacherContext.close()
    }

    // The classes public link shows the published week and the phrase in a later week.
    await setPublicLink(page, {
      tab: 'Horário público',
      toggleLabel: 'Mostrar o horário das turmas num link público',
      endpoint: '/api/v1/school/settings/public-timetable',
      enabled: true,
    })
    const timetableLink = await publicLinkFor(page, '/horario/')
    const visitorContext = await browser.newContext()
    try {
      const visitor = await visitorContext.newPage()
      allowApiFailure(visitor, { status: 404, url: '/api/v1/public/timetables/' })
      attachRuntimeGuards(visitor)
      await visitor.goto(timetableLink)
      await visitor.getByRole('combobox', { name: 'Turma' }).selectOption({ label: CLASS_NAME })
      const drawnWeek = visitor.getByText('Sem aulas nesta semana')
        .or(visitor.getByRole('gridcell'))
        .first()
      await expect(drawnWeek).toBeVisible()
      await expect(visitor.getByText(`Publicado até ${formatDate(published.published_until)}`)).toHaveCount(0)

      const publishedWeekStart = weekStartOf(published.published_until)
      const unpublishedWeekStart = addDays(publishedWeekStart, 7)
      const currentWeekStart = weekStartOf(today)
      for (let week = currentWeekStart; week < unpublishedWeekStart; week = addDays(week, 7)) {
        const loaded = visitor.waitForResponse((response) => (
          new URL(response.url()).pathname.endsWith('/week')
        ))
        await visitor.getByRole('button', { name: 'Próxima semana', exact: true }).click()
        expect((await loaded).status()).toBe(200)
      }
      await expect(visitor.getByRole('heading', {
        name: `Publicado até ${formatDate(published.published_until)}`,
      })).toBeVisible()
    } finally {
      await visitorContext.close()
    }

    // Withdraw back to the current week's Sunday from Outras datas.
    await goTo(page, '/schedules')
    await expectRouteReady(page, '/schedules')
    const withdrawTarget = initial.published_until
    await page.getByRole('button', { name: 'Outras datas', exact: true }).click()
    const otherDialog = page.getByRole('dialog')
    await otherDialog.getByLabel('Último dia publicado').fill(withdrawTarget)
    await otherDialog.getByRole('button', { name: 'Continuar', exact: true }).click()
    await expect(otherDialog).toContainText(`Retirar semanas até ${formatDate(withdrawTarget)}`)
    const withdrawing = page.waitForResponse((response) => (
      new URL(response.url()).pathname === PUBLICATION_ENDPOINT
      && response.request().method() === 'POST'
    ))
    await otherDialog.getByRole('button', { name: 'Retirar', exact: true }).click()
    const withdrawnResponse = await withdrawing
    expect(withdrawnResponse.status(), await withdrawnResponse.text()).toBe(200)
    const withdrawn = await withdrawnResponse.json()
    expect(withdrawn.published_until).toBe(withdrawTarget)
    await expect(otherDialog).toBeHidden()

    // Free rooms on the next Monday (now unpublished) say so and show no rooms.
    await setPublicLink(page, {
      tab: 'Salas livres',
      toggleLabel: 'Mostrar as salas livres num link público',
      endpoint: '/api/v1/school/settings/free-rooms',
      enabled: true,
    })
    const freeRoomsLink = await publicLinkFor(page, '/salas-livres/')
    const unpublishedDay = addDays(withdrawTarget, 1)
    const freeRoomsVisitorContext = await browser.newContext()
    try {
      const visitor = await freeRoomsVisitorContext.newPage()
      allowApiFailure(visitor, { status: 404, url: '/api/v1/public/free-rooms/' })
      attachRuntimeGuards(visitor)
      await visitor.goto(`${freeRoomsLink}?dia=${unpublishedDay}`)
      await expect(visitor.getByRole('heading', {
        name: 'O horário deste dia ainda não foi publicado.',
      })).toBeVisible()
      await expect(visitor.getByRole('heading', { level: 3 })).toHaveCount(0)
    } finally {
      await freeRoomsVisitorContext.close()
    }

    // Turn the option off after confirming.
    await goTo(page, '/config?tab=publication')
    const offToggle = page.getByRole('checkbox', { name: 'Publicar por períodos' })
    await expect(offToggle).toBeChecked()
    await offToggle.click()
    const disableDialog = page.getByRole('dialog')
    await expect(disableDialog).toContainText(
      'O ano inteiro fica visível para professores, alunos e links públicos.',
    )
    const disabling = page.waitForResponse((response) => (
      new URL(response.url()).pathname === `${PUBLICATION_ENDPOINT}/settings`
      && response.request().method() === 'PUT'
    ))
    await disableDialog.getByRole('button', { name: 'Desligar', exact: true }).click()
    expect((await disabling).status()).toBe(200)
    await expect(offToggle).not.toBeChecked()
  } finally {
    try {
      await cleanupFreshFounder(client, founder)
    } finally {
      if (teacherUserId) {
        try {
          await client.users.deleteUser(teacherUserId)
        } catch {
          // The organization cleanup may already have removed the teacher.
        }
      }
    }
  }
})
