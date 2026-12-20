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

const TEACHER_AVAILABILITY_CAPTION = 'Disponibilidade dos professores por professor'
const ALTERNATION_START = '2031-01-06'
const LUNCH_START = '12:30'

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

function uniqueSuffix() {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`
}

function cellLocator(dialog, day, time, state) {
  const statePattern = state ? `estado guardado: ${state},` : 'estado guardado:'
  return dialog.getByRole('button', { name: new RegExp(`^${day}, ${time}, ${statePattern}`) })
}

async function expectCell(dialog, day, time, state) {
  const cell = cellLocator(dialog, day, time, state)
  await expect(cell).toBeVisible()
  await expect(cell).toHaveText(state)
}

async function clickCell(dialog, day, time) {
  await cellLocator(dialog, day, time).click()
}

function mondayCells(hours, marks) {
  return hours.map((hour) => marks[hour] ?? '').join(';')
}

function teacherAvailabilityCsv({ name, email, hours, cells }) {
  const header = `Nome do professor;Email do professor;Dia;${hours.join(';')}`
  const row = `${name};${email};Segunda;${cells}`
  return `\ufeff${[header, row].join('\r\n')}\r\n`
}

function csvFile(csv) {
  return {
    name: 'Cronos_DisponibilidadeProfessores_Template.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(csv, 'utf8'),
  }
}

function waitForImportValidation(page) {
  return page.waitForResponse((response) => (
    response.url().includes('/api/v1/imports/validate')
    && response.request().method() === 'POST'
  ))
}

function slotIdFor(slotIdByDayHour, day, hour) {
  const id = slotIdByDayHour.get(`${day}:${hour}`)
  if (id === undefined) throw new Error(`Timeslot not found for day ${day} at ${hour}.`)
  return id
}

test.describe.configure({ mode: 'serial' })

test('a direção marca disponibilidade com Aulas, Dia completo, alternância e almoço e importa CSV', async ({ page }) => {
  test.setTimeout(600_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the availability marks journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'Availability Marks')
    await completeFoundation(page, nextSchoolDates())
    await seedMinimalSchedulerInputs(page, founder.email)

    const members = await apiRequest(page, 'GET', '/members')
    const teacherMember = members.items.find((member) => (
      member.email?.toLowerCase() === founder.email.toLowerCase()
    ))
    if (!teacherMember?.teacher_id) {
      throw new Error('The fresh founder has no teacher profile for availability.')
    }
    const teacherId = teacherMember.teacher_id

    const blocks = await apiRequest(page, 'GET', '/timeslots/')
    const hours = [...new Set(blocks.map((block) => block.start_time.slice(0, 5)))].sort()
    expect(hours.length).toBeGreaterThanOrEqual(3)
    const slotIdByDayHour = new Map(blocks.map((block) => [
      `${block.day_of_week}:${block.start_time.slice(0, 5)}`,
      block.id,
    ]))
    const dialog = page.getByRole('dialog').filter({ hasText: /Disponibilidade —/ })

    await test.step('opens the teacher availability modal and shows the school marks', async () => {
      await goTo(page, '/members')
      await expectRouteReady(page, '/members')
      await page.getByRole('button', { name: 'Editar membro', exact: true }).click()
      const availabilityButton = page.getByRole('button', { name: 'Editar disponibilidade', exact: true })
      await expect(availabilityButton).toBeVisible({ timeout: 30_000 })
      await availabilityButton.click()

      await expect(dialog).toBeVisible({ timeout: 30_000 })
      const toolbar = dialog.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
      await expect(toolbar).toBeVisible()

      const toolLabels = (await toolbar.getByRole('button').allTextContents()).map((label) => label.trim())
      expect(toolLabels).toEqual(['Aulas', 'Adicionais', 'Cargos', 'Em branco'])
      await expect(dialog).not.toContainText(/Preferencial|Neutro|Evitar|Impossível/)
      await expect(dialog).toContainText(/Sem proposta: disponível a qualquer hora/)
      await expect(dialog.getByRole('switch', { name: 'Alterna de 15 em 15 dias' })).not.toBeChecked()
    })

    await test.step('edits marks, Dia completo, alternation and lunch and keeps them after reopening', async () => {
      const toolbar = dialog.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
      await toolbar.getByRole('button', { name: 'Aulas', exact: true }).click()

      await clickCell(dialog, 'Segunda', '09:00')
      await expectCell(dialog, 'Segunda', '09:00', 'Aulas')

      await dialog.getByRole('button', { name: 'Dia completo Terça', exact: true }).click()
      await expectCell(dialog, 'Terça', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '13:00', 'Aulas')
      await expectCell(dialog, 'Segunda', '10:00', 'Em branco')
      await expect(dialog.locator('.availability-toolbar__status')).toContainText(/6 blocos alterados/i)

      const alternation = dialog.getByRole('switch', { name: 'Alterna de 15 em 15 dias' })
      await alternation.check()
      await expect(alternation).toBeChecked()
      const alternationStart = dialog.getByLabel('Início da alternância')
      await alternationStart.fill(ALTERNATION_START)
      await expect(alternationStart).toHaveValue(ALTERNATION_START)

      const weekOne = dialog.getByRole('tab', { name: 'Semana 1' })
      const weekTwo = dialog.getByRole('tab', { name: 'Semana 2' })
      await expect(weekOne).toHaveAttribute('aria-selected', 'true')
      await expect(weekTwo).toHaveAttribute('aria-selected', 'false')

      await weekTwo.click()
      await expect(weekTwo).toHaveAttribute('aria-selected', 'true')
      await expectCell(dialog, 'Segunda', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '13:00', 'Aulas')
      await toolbar.getByRole('button', { name: 'Cargos', exact: true }).click()
      await clickCell(dialog, 'Quarta', '10:00')
      await expectCell(dialog, 'Quarta', '10:00', 'Cargos')

      await weekOne.click()
      await expect(weekOne).toHaveAttribute('aria-selected', 'true')
      await expectCell(dialog, 'Quarta', '10:00', 'Em branco')

      await expect(dialog).toContainText(/O almoço dura 60 minutos/)
      const lunch = dialog.getByLabel('Almoço de Quarta')
      await expect(lunch).toBeEnabled()
      await lunch.fill(LUNCH_START)
      await expect(lunch).toHaveValue(LUNCH_START)

      const saveButton = dialog.getByRole('button', { name: 'Guardar disponibilidade', exact: true })
      await expect(saveButton).toBeEnabled()
      const saveResponse = page.waitForResponse((response) => (
        response.url().includes(`/api/v1/teachers/${teacherId}/availability`)
        && response.request().method() === 'PUT'
        && response.status() === 200
      ))
      await saveButton.click()
      const saved = await saveResponse
      expect(saved.ok(), `availability save failed: ${saved.status()}`).toBeTruthy()
      await expect(
        page.locator('[data-rht-toaster]').getByText(
          'Disponibilidade guardada. Recomendações atualizadas.',
          { exact: true },
        ).first(),
      ).toBeVisible()

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expectRouteReady(page, '/members')
      await expect(
        dialog.getByRole('toolbar', { name: /ferramentas de disponibilidade/i }),
      ).toBeVisible({ timeout: 30_000 })

      await expect(dialog.getByRole('switch', { name: 'Alterna de 15 em 15 dias' })).toBeChecked()
      await expect(dialog.getByLabel('Início da alternância')).toHaveValue(ALTERNATION_START)
      await expect(weekOne).toHaveAttribute('aria-selected', 'true')
      await expectCell(dialog, 'Segunda', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '13:00', 'Aulas')
      await expectCell(dialog, 'Segunda', '10:00', 'Em branco')
      await expectCell(dialog, 'Quarta', '10:00', 'Em branco')
      await expect(dialog.getByLabel('Almoço de Quarta')).toHaveValue(LUNCH_START)

      await dialog.getByRole('tab', { name: 'Semana 2' }).click()
      await expect(dialog.getByRole('tab', { name: 'Semana 2' })).toHaveAttribute('aria-selected', 'true')
      await expectCell(dialog, 'Segunda', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '09:00', 'Aulas')
      await expectCell(dialog, 'Terça', '13:00', 'Aulas')
      await expectCell(dialog, 'Quarta', '10:00', 'Cargos')

      await dialog.getByRole('button', { name: 'Fechar', exact: true }).click()
      await expect(dialog).toBeHidden()
    })

    let importTeacher
    let storedImport

    await test.step('imports a teacher availability CSV with the new school marks', async () => {
      const suffix = uniqueSuffix()
      importTeacher = {
        name: 'E2E Importação Disponibilidade',
        email: `e2e-avail-import-${suffix}@example.com`,
      }
      const created = await apiRequest(page, 'POST', '/members', {
        organization_display_name: importTeacher.name,
        email: importTeacher.email,
        capabilities: ['teacher'],
        teacher_access_mode: 'scheduler_only',
        subject_ids: [],
      })
      if (!created.teacher_id) {
        throw new Error(`Scheduler-only teacher ${importTeacher.email} has no teacher_id.`)
      }
      importTeacher.id = created.teacher_id

      const validCsv = teacherAvailabilityCsv({
        name: importTeacher.name,
        email: importTeacher.email,
        hours,
        cells: mondayCells(hours, {
          [hours[0]]: 'Aulas',
          [hours[1]]: 'Adicionais',
          [hours[2]]: 'Cargos',
        }),
      })

      await goTo(page, '/imports')
      await expect(page.getByRole('heading', { name: 'Importar dados' })).toBeVisible({ timeout: 30_000 })
      await page.getByLabel('Selecionar ficheiros CSV ou Excel (.xlsx)').setInputFiles(csvFile(validCsv))

      const validateResponsePromise = waitForImportValidation(page)
      await page.getByRole('button', { name: 'Verificar ficheiros' }).click()
      const validateResponse = await validateResponsePromise
      expect(validateResponse.ok()).toBeTruthy()
      const validation = await validateResponse.json()
      expect(validation.can_commit).toBe(true)
      expect(validation.issues.filter((issue) => issue.severity === 'error')).toEqual([])
      const previewItem = validation.preview.items.find((item) => (
        item.resource === 'teacher_availability' && item.teacher_email === importTeacher.email
      ))
      // Unsubmitted teacher defaults to Aulas on every block: 1 Aulas stays unchanged, the rest change.
      const expectedChangedBlocks = blocks.length - 1
      expect(previewItem).toMatchObject({
        teacher_name: importTeacher.name,
        teacher_email: importTeacher.email,
        changed_blocks: expectedChangedBlocks,
      })

      const table = page.getByRole('table', { name: TEACHER_AVAILABILITY_CAPTION })
      await expect(table).toBeVisible({ timeout: 30_000 })
      const row = table.locator('tbody tr').filter({ hasText: importTeacher.email })
      await expect(row).toHaveCount(1)
      await expect(row.locator('td').nth(0)).toHaveText(importTeacher.name)
      await expect(row.locator('td').nth(1)).toHaveText(importTeacher.email)
      await expect(row.locator('td').nth(2)).toHaveText(String(expectedChangedBlocks))

      const commitResponsePromise = page.waitForResponse((response) => (
        response.url().includes('/api/v1/imports/commit')
        && response.request().method() === 'POST'
      ))
      await page.getByRole('button', { name: 'Confirmar importação' }).click()
      const commitResponse = await commitResponsePromise
      expect(commitResponse.ok(), `import commit failed: ${commitResponse.status()}`).toBeTruthy()
      await expect(
        page.locator('[data-rht-toaster]').getByText('Importação concluída.', { exact: true }).first(),
      ).toBeVisible({ timeout: 60_000 })

      storedImport = await apiRequest(page, 'GET', `/teachers/${importTeacher.id}/availability`)
      expect(storedImport.submitted).toBe(true)
      expect(storedImport.alternation_start).toBeNull()
      expect(storedImport.lunch).toEqual([])
      expect(storedImport.slots).toHaveLength(3)
      expect(storedImport.slots.every((slot) => slot.week === 1)).toBe(true)
      expect(Object.fromEntries(
        storedImport.slots.map((slot) => [slot.timeslot_id, slot.score]),
      )).toEqual({
        [slotIdFor(slotIdByDayHour, 0, hours[0])]: 2,
        [slotIdFor(slotIdByDayHour, 0, hours[1])]: 0,
        [slotIdFor(slotIdByDayHour, 0, hours[2])]: 3,
      })
    })

    await test.step('rejects an old-vocabulary CSV with a clear new-mark message and writes nothing', async () => {
      const oldCsv = teacherAvailabilityCsv({
        name: importTeacher.name,
        email: importTeacher.email,
        hours,
        cells: mondayCells(hours, {
          [hours[0]]: 'Preferencial',
          [hours[1]]: 'Impossível',
        }),
      })

      await goTo(page, '/imports')
      await expect(page.getByRole('heading', { name: 'Importar dados' })).toBeVisible({ timeout: 30_000 })
      await page.getByLabel('Selecionar ficheiros CSV ou Excel (.xlsx)').setInputFiles(csvFile(oldCsv))

      const validateResponsePromise = waitForImportValidation(page)
      await page.getByRole('button', { name: 'Verificar ficheiros' }).click()
      const validateResponse = await validateResponsePromise
      expect(validateResponse.ok()).toBeTruthy()
      const validation = await validateResponse.json()
      expect(validation.can_commit).toBe(false)
      const legacyMessages = validation.issues
        .filter((issue) => issue.code === 'level_invalid')
        .map((issue) => issue.message)
      expect(legacyMessages).toEqual(expect.arrayContaining([
        'Preferencial já não existe. Escreva Aulas.',
        'Impossível já não existe. Deixe a célula em branco.',
      ]))

      await expect(page.getByRole('heading', { name: 'Resultado da verificação' })).toBeVisible({ timeout: 30_000 })
      await expect(page.getByText('Corrija estes problemas antes de importar', { exact: true })).toBeVisible()
      for (const message of [
        'Preferencial já não existe. Escreva Aulas.',
        'Impossível já não existe. Deixe a célula em branco.',
      ]) {
        await expect(page.locator('li').filter({ hasText: message })).toHaveCount(1)
        await expect(page.locator('li').filter({ hasText: message })).toBeVisible()
      }
      await expect(page.getByRole('button', { name: 'Confirmar importação' })).toHaveCount(0)

      const afterRejection = await apiRequest(page, 'GET', `/teachers/${importTeacher.id}/availability`)
      expect(afterRejection).toEqual(storedImport)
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
