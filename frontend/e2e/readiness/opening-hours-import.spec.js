import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import { apiRequest, getNormalRoomTypeId } from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'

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

const COURSE_ABBREVIATION = 'OHE'
const CLASS_NAME = '10OHE'
const MODULE_NAME = 'Módulo das horas dadas'
const HOURS_GIVEN = '12,5'

// One class with one module of 25 h and a teacher, built through the API so the
// journey tests only the hours import.
async function seedClassWithModule(page) {
  const subject = await apiRequest(page, 'POST', '/subjects/', {
    name: 'Disciplina das horas dadas',
    room_type_id: await getNormalRoomTypeId(page),
    modules: [{ name: MODULE_NAME, code: 'OHE-1', hours_total: 25, order: 0 }],
  })
  const members = await apiRequest(page, 'GET', '/members')
  const member = members.items[0]
  const teacher = await apiRequest(page, 'PATCH', `/members/${member.id}`, {
    capabilities: Array.from(new Set([...member.capabilities, 'teacher'])),
    teacher_access_mode: 'platform',
    subject_ids: [subject.id],
    lock_version: member.lock_version,
  })
  const course = await apiRequest(page, 'POST', '/courses/', {
    name: 'Curso das horas dadas',
    abbreviation: COURSE_ABBREVIATION,
    subject_ids: [subject.id],
    teacher_assignments: [],
    classes_config: [],
  })
  const year = new Date().getFullYear()
  const classroom = await apiRequest(page, 'POST', `/courses/${course.id}/classes`, {
    name: CLASS_NAME, size: 20, grade_level: 10, start_year: year, end_year: year + 3,
  })
  await apiRequest(page, 'POST', `/classes/${classroom.id}/subjects`, { subject_id: subject.id })
  const links = await apiRequest(page, 'GET', `/classes/${classroom.id}/subjects`)
  await apiRequest(page, 'PATCH', `/classes/${classroom.id}/subjects/${subject.id}`, {
    teacher_id: teacher.teacher_id,
    module_ids: links.subjects.find((link) => link.subject_id === subject.id).modules.map((module) => module.id),
  })
  return { course, classroom }
}

async function downloadFilledTemplate(page, hours) {
  await goTo(page, '/imports')
  const step = page.getByRole('region', { name: '3. Horas já dadas' })
  const download = page.waitForEvent('download')
  await step.getByRole('button', { name: 'Descarregar modelo' }).click()
  const template = fs.readFileSync(await (await download).path(), 'utf8')
  const rows = template.split(/\r?\n/)
  const filled = rows.map((row, index) => (index === 0 || !row ? row : row.replace(/;(?:"")?$/, `;${hours}`)))
  expect(filled.some((row, index) => index > 0 && row.endsWith(`;${hours}`))).toBe(true)
  return filled.join('\r\n')
}

async function loadHours(page, csv) {
  await goTo(page, '/imports')
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'cronos-hours-')), 'Cronos_HorasJaDadas_Template.csv')
  fs.writeFileSync(file, csv)
  await page.getByLabel('Selecionar ficheiros CSV ou Excel (.xlsx)').setInputFiles(file)
  await page.getByRole('button', { name: 'Verificar ficheiros' }).click()
  await expect(page.getByText('Resultado da verificação')).toBeVisible({ timeout: 30_000 })
}

test.describe.configure({ mode: 'serial' })

test('an admin loads the hours given before Cronos and sees them on the class page', async ({ page }) => {
  test.setTimeout(600_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the opening hours journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'Opening Hours')
    await completeFoundation(page, nextSchoolDates())
    const { course, classroom } = await seedClassWithModule(page)
    const filled = await downloadFilledTemplate(page, HOURS_GIVEN)

    await test.step('shows the hours before and after of the module', async () => {
      await loadHours(page, filled)
      const table = page.getByRole('table', { name: 'Horas já dadas por módulo' })
      await expect(table).toBeVisible({ timeout: 30_000 })
      await expect(table.getByRole('row', { name: new RegExp(MODULE_NAME) })).toContainText('0 min')
      await expect(table.getByRole('row', { name: new RegExp(MODULE_NAME) })).toContainText('12 h 30 min')
      await page.screenshot({ path: test.info().outputPath('imports-preview.png'), fullPage: true })
      await page.setViewportSize({ width: 375, height: 812 })
      await table.scrollIntoViewIfNeeded()
      await page.screenshot({ path: test.info().outputPath('imports-preview-375.png') })
      await page.setViewportSize({ width: 1280, height: 720 })
    })

    await test.step('confirms and shows the hours on the class page', async () => {
      await page.getByRole('button', { name: 'Confirmar importação' }).click()
      await expect(page.getByText('Importação concluída.')).toBeVisible({ timeout: 60_000 })
      await goTo(page, `/courses/${course.id}/classes/${classroom.id}`)
      await page.locator('summary', { hasText: 'Disciplina das horas dadas' }).click()
      await expect(page.getByText('12 h 30 min antes do Cronos')).toBeVisible({ timeout: 30_000 })
      await page.screenshot({ path: test.info().outputPath('class-page.png'), fullPage: true })
      await page.setViewportSize({ width: 375, height: 812 })
      await page.getByText('12 h 30 min antes do Cronos').scrollIntoViewIfNeeded()
      await page.screenshot({ path: test.info().outputPath('class-page-375.png') })
      await page.setViewportSize({ width: 1280, height: 720 })
    })

    await test.step('loading the same values again says that nothing changed', async () => {
      await loadHours(page, filled)
      await expect(page.getByText('Nada mudou nas horas já dadas.')).toBeVisible({ timeout: 30_000 })
      await expect(page.getByRole('table', { name: 'Horas já dadas por módulo' })).toHaveCount(0)
    })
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
