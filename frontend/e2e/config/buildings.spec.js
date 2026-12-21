import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import { apiRequest, seedMinimalSchedulerInputs } from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'

const FIRST_BUILDING_NAME = 'Edifício 1'
const SECOND_BUILDING = { name: 'Polo Norte', code: 'PN' }
const FIXTURE_COURSE_NAME = 'E2E Dashboard Course'
const FIXTURE_CLASS_NAME = 'E2E Dashboard Class'
const FIXTURE_ROOM_NAME = 'E2E Dashboard Room'
const SAVE_LABEL = 'Guardar alterações'
const SAVE_AVAILABILITY_LABEL = 'Guardar disponibilidade'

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

function responseFor(page, { method, urlPart }) {
  return page.waitForResponse((response) => (
    response.url().includes(`/api/v1${urlPart}`)
    && response.request().method() === method
  ))
}

function availabilitySaveResponse(page, buildingId) {
  return page.waitForResponse((response) => (
    response.url().includes(`/api/v1/teachers/me/availability?building_id=${buildingId}`)
    && response.request().method() === 'PUT'
  ))
}

function expectOk(response, label) {
  expect(response.ok(), `${label} failed: ${response.status()}`).toBeTruthy()
}

function expectToast(page, text) {
  return expect(
    page.locator('[data-rht-toaster]').getByText(text, { exact: true }).first(),
  ).toBeVisible({ timeout: 30_000 })
}

function cellLocator(page, day, time) {
  return page.getByRole('button', { name: new RegExp(`^${day}, ${time}, estado guardado:`) })
}

async function expectCell(page, day, time, state, timeout = 10_000) {
  const cell = cellLocator(page, day, time)
  await expect(cell).toBeVisible({ timeout })
  await expect(cell).toHaveText(state)
}

test.describe.configure({ mode: 'serial' })

test('criar um segundo edifício e configurar grelha, sala, turma e disponibilidade', async ({ page }) => {
  test.setTimeout(600_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the multi-building journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'Buildings')
    await completeFoundation(page, nextSchoolDates())
    const seededClass = await seedMinimalSchedulerInputs(page, founder.email)

    await test.step('one building keeps building controls hidden on config and rooms', async () => {
      await goTo(page, '/config')
      await expectRouteReady(page, '/config')
      await page.getByRole('tab', { name: 'Grelha horária', exact: true }).click()
      await expect(page.getByRole('button', { name: 'Criar edifício', exact: true })).toBeVisible({ timeout: 30_000 })
      await expect(page.getByRole('tablist', { name: 'Edifícios' })).toHaveCount(0)
      await expect(page.locator('#travelMinutes')).toHaveCount(0)

      await goTo(page, '/rooms')
      await expectRouteReady(page, '/rooms')
      await expect(page.getByText(FIXTURE_ROOM_NAME, { exact: true }).first()).toBeVisible({ timeout: 30_000 })
      await expect(page.getByRole('columnheader', { name: 'Edifício', exact: true })).toHaveCount(0)
    })

    let firstBuilding
    let secondBuilding

    await test.step('creates a second building with its own grid and saves the travel time', async () => {
      await goTo(page, '/config')
      await expectRouteReady(page, '/config')
      await page.getByRole('tab', { name: 'Grelha horária', exact: true }).click()
      await page.getByRole('button', { name: 'Criar edifício', exact: true }).click()

      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible()
      await expect(dialog.getByLabel('Tem grelha horária própria')).toBeChecked()
      await dialog.getByLabel('Nome').fill(SECOND_BUILDING.name)
      await dialog.getByLabel('Código').fill(SECOND_BUILDING.code)
      const createResponsePromise = responseFor(page, { method: 'POST', urlPart: '/buildings/' })
      await dialog.getByRole('button', { name: 'Criar edifício', exact: true }).click()
      expectOk(await createResponsePromise, 'building create')
      await expectToast(page, 'Edifício criado.')
      await expect(dialog).toBeHidden()

      const buildings = await apiRequest(page, 'GET', '/buildings/')
      expect(buildings.map((building) => building.name)).toEqual([FIRST_BUILDING_NAME, SECOND_BUILDING.name])
      firstBuilding = buildings[0]
      secondBuilding = buildings[1]

      const tablist = page.getByRole('tablist', { name: 'Edifícios' })
      await expect(tablist).toBeVisible({ timeout: 30_000 })
      await expect(tablist.getByRole('tab', { name: FIRST_BUILDING_NAME, exact: true })).toBeVisible()
      const secondTab = tablist.getByRole('tab', { name: SECOND_BUILDING.name, exact: true })
      await expect(secondTab).toBeVisible()
      await secondTab.click()
      await expect(secondTab).toHaveAttribute('aria-selected', 'true')

      const gridStart = page.locator('#gridStart')
      await expect(gridStart).toBeVisible({ timeout: 30_000 })
      await expect(gridStart).toHaveValue('8:00')
      await gridStart.fill('09:00')
      await page.locator('#gridEnd').fill('16:00')
      await page.locator('#slotDuration').fill('60')
      await page.locator('#breakDuration').fill('0')
      await expect(page.locator('#travelMinutes')).toBeVisible()

      const regeneratePromise = responseFor(page, {
        method: 'POST',
        urlPart: '/school/grid-settings/regenerate',
      })
      await page.getByRole('button', { name: /guardar e regenerar grelha/i }).click()
      const regenerateResponse = await regeneratePromise
      expectOk(regenerateResponse, 'grid regenerate')
      expect(regenerateResponse.url()).toContain(`building_id=${secondBuilding.id}`)
      expect((await regenerateResponse.json()).grid_regenerated).toBe(true)
      await expectToast(page, 'Grelha configurada e regenerada com sucesso.')

      const secondBuildingBlocks = await apiRequest(page, 'GET', `/timeslots/?building_id=${secondBuilding.id}`)
      expect(secondBuildingBlocks).toHaveLength(35)
      expect([...new Set(secondBuildingBlocks.map((block) => block.start_time.slice(0, 5)))].sort()).toEqual([
        '09:00', '10:00', '11:00', '12:00', '13:00', '14:00', '15:00',
      ])

      await page.locator('#travelMinutes').fill('20')
      const travelPromise = responseFor(page, { method: 'POST', urlPart: '/school/grid-settings/' })
      await page.getByRole('button', { name: 'Guardar tempo de viagem', exact: true }).click()
      expectOk(await travelPromise, 'travel minutes save')
      await expectToast(page, 'Tempo de viagem guardado.')

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expectRouteReady(page, '/config')
      await page.getByRole('tab', { name: 'Grelha horária', exact: true }).click()
      await expect(page.locator('#travelMinutes')).toHaveValue('20', { timeout: 30_000 })
    })

    await test.step('moves a room to the second building and keeps it after reload', async () => {
      await goTo(page, '/rooms')
      await expectRouteReady(page, '/rooms')
      await expect(page.getByRole('columnheader', { name: 'Edifício', exact: true })).toBeVisible({ timeout: 30_000 })
      const roomRow = page.locator('tbody tr').filter({ hasText: FIXTURE_ROOM_NAME })
      await expect(roomRow).toContainText(FIRST_BUILDING_NAME)

      await page.getByRole('button', { name: `Editar ${FIXTURE_ROOM_NAME}`, exact: true }).click()
      const dialog = page.getByRole('dialog')
      await expect(dialog).toBeVisible()
      await dialog.getByLabel('Edifício').selectOption(String(secondBuilding.id))
      const updatePromise = responseFor(page, { method: 'PATCH', urlPart: '/rooms/' })
      await dialog.getByRole('button', { name: SAVE_LABEL, exact: true }).click()
      expectOk(await updatePromise, 'room update')
      await expect(dialog).toBeHidden()
      await expectToast(page, 'Sala atualizada.')
      await expect(roomRow).toContainText(SECOND_BUILDING.name)

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expectRouteReady(page, '/rooms')
      await expect(page.getByRole('columnheader', { name: 'Edifício', exact: true })).toBeVisible({ timeout: 30_000 })
      await expect(page.locator('tbody tr').filter({ hasText: FIXTURE_ROOM_NAME })).toContainText(SECOND_BUILDING.name)
    })

    await test.step('moves the class and adds a day in the other building', async () => {
      const courses = await apiRequest(page, 'GET', '/courses/')
      const course = courses.find((item) => item.name === FIXTURE_COURSE_NAME)
      if (!course) throw new Error('Fixture course was not found for the multi-building journey.')

      await goTo(page, `/courses/${course.id}/classes/${seededClass.id}`)
      await expect(page.getByRole('heading', { name: FIXTURE_CLASS_NAME, exact: true })).toBeVisible({ timeout: 30_000 })
      await expect(page.getByText(`Edifício: ${FIRST_BUILDING_NAME}`, { exact: true })).toBeVisible()

      await page.getByRole('button', { name: 'Editar', exact: true }).click()
      const headerBuilding = page.locator('#header-building')
      await expect(headerBuilding).toBeVisible()
      await headerBuilding.selectOption(String(secondBuilding.id))
      const classUpdatePromise = responseFor(page, {
        method: 'PATCH',
        urlPart: `/courses/${course.id}/classes/${seededClass.id}`,
      })
      await page.getByRole('button', { name: SAVE_LABEL, exact: true }).click()
      expectOk(await classUpdatePromise, 'class building update')
      await expect(page.getByText(`Edifício: ${SECOND_BUILDING.name}`, { exact: true })).toBeVisible({ timeout: 30_000 })

      const daysCard = page.locator('.card').filter({ hasText: 'Dias noutro edifício' }).first()
      await expect(daysCard).toBeVisible()
      await expect(daysCard.getByText('Esta turma está sempre no seu edifício.')).toBeVisible()
      await daysCard.locator('#class-building-day-building').selectOption(String(firstBuilding.id))
      await daysCard.locator('#class-building-day-weekday').selectOption('2')
      const dayCreatePromise = responseFor(page, {
        method: 'POST',
        urlPart: `/classes/${seededClass.id}/building-days/`,
      })
      await daysCard.getByRole('button', { name: 'Adicionar dia', exact: true }).click()
      expectOk(await dayCreatePromise, 'building day create')
      await expectToast(page, 'Dia noutro edifício adicionado.')
      await expect(daysCard.locator('li').filter({ hasText: 'Quarta' })).toContainText(FIRST_BUILDING_NAME)

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(page.getByRole('heading', { name: FIXTURE_CLASS_NAME, exact: true })).toBeVisible({ timeout: 30_000 })
      await expect(page.getByText(`Edifício: ${SECOND_BUILDING.name}`, { exact: true })).toBeVisible()
      const reloadedDaysCard = page.locator('.card').filter({ hasText: 'Dias noutro edifício' }).first()
      await expect(reloadedDaysCard.locator('li').filter({ hasText: 'Quarta' })).toContainText(FIRST_BUILDING_NAME)

      const buildingDays = await apiRequest(page, 'GET', `/classes/${seededClass.id}/building-days/`)
      expect(buildingDays).toEqual([
        expect.objectContaining({
          building_id: firstBuilding.id,
          weekday: 2,
          valid_from: null,
          valid_until: null,
        }),
      ])
    })

    await test.step('marks availability per building without wiping the other building', async () => {
      await goTo(page, '/my-availability')
      await expectRouteReady(page, '/my-availability')
      const gridRegion = page.getByRole('region', { name: 'Grelha de disponibilidade' })
      await expect(gridRegion).toBeVisible({ timeout: 30_000 })
      const tablist = page.getByRole('tablist', { name: 'Edifícios' })
      await expect(tablist).toBeVisible()
      const firstTab = tablist.getByRole('tab', { name: FIRST_BUILDING_NAME, exact: true })
      const secondTab = tablist.getByRole('tab', { name: SECOND_BUILDING.name, exact: true })
      await expect(firstTab).toHaveAttribute('aria-selected', 'true')
      await expect(secondTab).toBeVisible()

      const toolbar = page.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
      await toolbar.getByRole('button', { name: 'Aulas', exact: true }).click()
      await expectCell(page, 'Segunda', '09:00', 'Em branco', 30_000)
      await cellLocator(page, 'Segunda', '09:00').click()
      await expectCell(page, 'Segunda', '09:00', 'Aulas')
      const firstSavePromise = availabilitySaveResponse(page, firstBuilding.id)
      await page.getByRole('button', { name: SAVE_AVAILABILITY_LABEL, exact: true }).click()
      expectOk(await firstSavePromise, 'first building availability save')
      await expectToast(page, 'Disponibilidade guardada.')

      await secondTab.click()
      await expect(secondTab).toHaveAttribute('aria-selected', 'true')
      await expect(gridRegion).toBeVisible({ timeout: 30_000 })
      await toolbar.getByRole('button', { name: 'Aulas', exact: true }).click()
      await expectCell(page, 'Segunda', '09:00', 'Em branco', 30_000)
      await cellLocator(page, 'Segunda', '09:00').click()
      await expectCell(page, 'Segunda', '09:00', 'Aulas')
      const secondSavePromise = availabilitySaveResponse(page, secondBuilding.id)
      await page.getByRole('button', { name: SAVE_AVAILABILITY_LABEL, exact: true }).click()
      expectOk(await secondSavePromise, 'second building availability save')
      await expectToast(page, 'Disponibilidade guardada.')

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expectRouteReady(page, '/my-availability')
      await expect(gridRegion).toBeVisible({ timeout: 30_000 })
      const tabsAfterReload = page.getByRole('tablist', { name: 'Edifícios' })
      await expect(
        tabsAfterReload.getByRole('tab', { name: FIRST_BUILDING_NAME, exact: true }),
      ).toHaveAttribute('aria-selected', 'true')
      await expectCell(page, 'Segunda', '09:00', 'Aulas', 30_000)
      await tabsAfterReload.getByRole('tab', { name: SECOND_BUILDING.name, exact: true }).click()
      await expect(
        tabsAfterReload.getByRole('tab', { name: SECOND_BUILDING.name, exact: true }),
      ).toHaveAttribute('aria-selected', 'true')
      await expectCell(page, 'Segunda', '09:00', 'Aulas', 30_000)

      const [firstBlocks, secondBlocks] = await Promise.all([
        apiRequest(page, 'GET', `/timeslots/?building_id=${firstBuilding.id}`),
        apiRequest(page, 'GET', `/timeslots/?building_id=${secondBuilding.id}`),
      ])
      const mondayNine = (blocks) => blocks.find((block) => (
        block.day_of_week === 0 && block.start_time.startsWith('09:00')
      ))
      const firstSlot = mondayNine(firstBlocks)
      const secondSlot = mondayNine(secondBlocks)
      if (!firstSlot || !secondSlot) throw new Error('Monday 09:00 block was not found in both buildings.')
      expect(firstSlot.id).not.toBe(secondSlot.id)

      const [firstAvailability, secondAvailability] = await Promise.all([
        apiRequest(page, 'GET', `/teachers/me/availability?building_id=${firstBuilding.id}`),
        apiRequest(page, 'GET', `/teachers/me/availability?building_id=${secondBuilding.id}`),
      ])
      expect(firstAvailability.submitted).toBe(true)
      expect(secondAvailability.submitted).toBe(true)
      expect(firstAvailability.slots).toEqual(expect.arrayContaining([
        expect.objectContaining({ timeslot_id: firstSlot.id, week: 1, score: 2 }),
      ]))
      expect(secondAvailability.slots).toEqual(expect.arrayContaining([
        expect.objectContaining({ timeslot_id: secondSlot.id, week: 1, score: 2 }),
      ]))
      expect(firstAvailability.slots.map((slot) => slot.timeslot_id)).not.toContain(secondSlot.id)
      expect(secondAvailability.slots.map((slot) => slot.timeslot_id)).not.toContain(firstSlot.id)
    })

    await expectNoAppCrash(page)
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
