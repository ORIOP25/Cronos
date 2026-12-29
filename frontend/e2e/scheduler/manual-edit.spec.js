import { createClerkClient } from '@clerk/backend'
import { expect, test } from '@playwright/test'
import { allowApiFailure, attachRuntimeGuards, goTo } from '../utils/clerk-helpers.js'
import {
  apiRequest,
  firstPublishedFutureSlot,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, completeFoundation, createFreshFounder } from '../utils/fresh-founder.js'

const DAY_MS = 86_400_000
const addDays = (isoDate, days) => new Date(Date.parse(`${isoDate}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10)
const weekStartOf = (isoDate) => addDays(isoDate, -((new Date(`${isoDate}T00:00:00Z`).getUTCDay() + 6) % 7))

const answerOf = (page, path, method) => page.waitForResponse((response) => (
  new URL(response.url()).pathname === `/api/v1/lesson-edits${path}` && response.request().method() === method
))

test('a direção move uma aula com o teclado, vê-a na sala, remove-a, desfaz e cria outra', async ({ page }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the manual edit journey.')
  const client = createClerkClient({ secretKey })

  let founder
  try {
    founder = await createFreshFounder(page, client, 'Manual Edit')
    const today = new Date().toISOString().slice(0, 10)
    await completeFoundation(page, { schoolStartDate: today, schoolHardEndDate: addDays(today, 60) })
    const { id: classId } = await seedMinimalSchedulerInputs(page, founder.email)
    await generateAndApproveThroughUi(page)
    const lesson = await firstPublishedFutureSlot(page, classId)
    const monday = weekStartOf(lesson.date)
    const lessonsOfWeek = (week) => apiRequest(
      page, 'GET', `/schedule/week?class_id=${classId}&week_start=${week}`,
    )
    const openLesson = async () => {
      await page.getByRole('button', { name: `Abrir registo de ${lesson.subject.name}` }).first().click()
      return page.getByRole('dialog')
    }

    // Move: a place that is possible, chosen and confirmed with the keyboard.
    await goTo(page, `/schedules?viewMode=class&classId=${classId}&weekStart=${monday}`)
    const places = answerOf(page, '/places', 'GET')
    await (await openLesson()).getByRole('button', { name: 'Mover aula', exact: true }).click()
    const answer = await (await places).json()
    await expect(page.getByRole('heading', { name: 'Mover aula', exact: true })).toBeFocused()
    // The answer is also what the screen must say: at least one time is refused, with a reason.
    expect(answer.places.some((place) => place.reasons.length > 0)).toBe(true)
    const place = page.getByRole('button', { name: /^Mover para / }).first()
    await place.focus()
    await page.keyboard.press('Enter')
    await expect(place).toHaveAttribute('aria-pressed', 'true')
    const moving = answerOf(page, '/move', 'POST')
    await page.getByRole('button', { name: 'Mover aula', exact: true }).focus()
    await page.keyboard.press('Enter')
    const moved = await moving
    expect(moved.status(), await moved.text()).toBe(200)
    const { lesson: placed } = await moved.json()
    await expect(page.getByText(/^Aula movida para /)).toBeVisible()
    const week = weekStartOf(placed.date)
    expect((await lessonsOfWeek(week)).some((slot) => (
      slot.date === placed.date && slot.timeslot.start_time.slice(0, 5) === placed.start_time.slice(0, 5)
    ))).toBe(true)

    // The timetable of its room shows the lesson there, with its class.
    await page.getByRole('button', { name: 'Sala', exact: true }).click()
    await page.getByLabel('Sala', { exact: true }).selectOption(String(placed.room_id))
    await expect(page).toHaveURL(new RegExp(`roomId=${placed.room_id}`))
    await expect(page.getByRole('button', { name: `Abrir registo de ${lesson.subject.name}, ` }).first()).toBeVisible()
    await goTo(page, `/schedules?viewMode=class&classId=${classId}&weekStart=${week}`)

    // Remove, and take it back from the history.
    const before = (await lessonsOfWeek(week)).length
    const dialog = await openLesson()
    await dialog.getByRole('button', { name: 'Remover aula', exact: true }).click()
    const removing = answerOf(page, '/remove', 'POST')
    await dialog.getByRole('button', { name: 'Remover aula', exact: true }).last().click()
    expect((await removing).status()).toBe(200)
    await expect(page.getByText(/^Aula removida\./)).toBeVisible()
    expect(await lessonsOfWeek(week)).toHaveLength(before - 1)
    await page.getByText('Mudanças feitas à mão', { exact: true }).click()
    const undoing = page.waitForResponse((response) => /\/lesson-edits\/\d+\/undo$/.test(new URL(response.url()).pathname))
    await page.getByRole('button', { name: /^Desfazer/ }).first().click()
    expect((await undoing).status()).toBe(200)
    await expect(page.getByText('Mudança desfeita.', { exact: true })).toBeVisible()
    expect(await lessonsOfWeek(week)).toHaveLength(before)

    // Remove again: the hour that it leaves can take its hours back.
    const shown = await lessonsOfWeek(week)
    await goTo(page, `/schedules?viewMode=class&classId=${classId}&weekStart=${week}`)
    const second = await openLesson()
    await second.getByRole('button', { name: 'Remover aula', exact: true }).click()
    const removingAgain = answerOf(page, '/remove', 'POST')
    await second.getByRole('button', { name: 'Remover aula', exact: true }).last().click()
    expect((await removingAgain).status()).toBe(200)
    const left = (await lessonsOfWeek(week)).map((slot) => slot.scheduler_lesson_id)
    const gone = shown.find((slot) => !left.includes(slot.scheduler_lesson_id))
    const goneStart = gone.timeslot.start_time.slice(0, 5)
    // Without pressing Criar aula, empty hours have no create buttons.
    await expect(page.getByRole('button', { name: /^Criar aula, / })).toHaveCount(0)

    const weekOffersAnswer = answerOf(page, '/week-offers', 'GET')
    await page.getByRole('button', { name: 'Criar aula', exact: true }).click()
    const weekOffers = await weekOffersAnswer
    expect(weekOffers.status(), await weekOffers.text()).toBe(200)
    const offeredWeek = await weekOffers.json()
    const offeredHour = offeredWeek.find((slot) => (
      slot.date === gone.date && slot.start_time.slice(0, 5) === goneStart
    ))
    expect(offeredHour.offers.some((offer) => offer.reasons.length === 0)).toBe(true)
    await page.getByRole('button', {
      name: new RegExp(`^Criar aula, \\S+ ${gone.date.slice(8)}, ${goneStart}(,|$)`),
    }).click()
    const creating = answerOf(page, '/create', 'POST')
    await page.getByRole('dialog').getByRole('button', { name: `Criar aula de ${lesson.subject.name}` }).click()
    const created = await creating
    expect(created.status(), await created.text()).toBe(201)
    await expect(page.getByText(`Aula de ${lesson.subject.name} criada.`, { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: /^Criar aula, / })).toHaveCount(0)
    expect(await lessonsOfWeek(week)).toHaveLength(before)
  } finally {
    await cleanupFreshFounder(client, founder)
  }
})
