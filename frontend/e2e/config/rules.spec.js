import { createClerkClient } from '@clerk/backend'
import { test, expect } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import {
  apiRequest,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'
import { formatDateInput } from '../../src/utils/formatUtils.js'

function nextSchoolDates() {
  const start = new Date()
  start.setHours(12, 0, 0, 0)
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7) + 7)
  const end = new Date(start)
  end.setDate(end.getDate() + 60)
  return { schoolStartDate: isoDate(start), schoolHardEndDate: isoDate(end) }
}

function isoDate(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`
}

function addDaysIso(iso, days) {
  const date = new Date(`${iso}T12:00:00`)
  date.setDate(date.getDate() + days)
  return isoDate(date)
}

function weekStartOf(iso) {
  const date = new Date(`${iso}T12:00:00`)
  return addDaysIso(iso, -((date.getDay() + 6) % 7))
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

// The engine never publishes into periods that already started, so only the
// lessons of the coming days count.
async function futureLessonDates(page, teacherId) {
  const today = isoDate(new Date())
  const dates = []
  for (let week = 0; week < 12; week += 1) {
    const weekStart = addDaysIso(weekStartOf(today), week * 7)
    const rows = await apiRequest(page, 'GET', `/schedule/week?teacher_id=${teacherId}&week_start=${weekStart}`)
    dates.push(...rows.filter((row) => row.scheduler_lesson_id && row.date > today).map((row) => row.date))
  }
  return dates.sort()
}

async function fillDate(dialog, label, iso) {
  const input = dialog.getByRole('textbox', { name: label, exact: true })
  await input.fill(formatDateInput(iso))
  await input.press('Tab')
}

async function expectFits(page, testInfo, name) {
  for (const width of [375, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    // A fixed dialog never widens the document: measure inside it too.
    for (const body of await page.locator('.modal.show .modal-body').all()) {
      expect(await body.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
    }
    await page.screenshot({ path: testInfo.outputPath(`${name}-${width}.png`) })
  }
  await page.setViewportSize({ width: 1280, height: 720 })
}

test('regras: férias de um professor com aulas publicadas, copiar para outro período e desligar', async ({ page }, testInfo) => {
  test.setTimeout(300_000)

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the school rules journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'Rules')
    const schoolDates = nextSchoolDates()
    await completeFoundation(page, schoolDates)
    const seededClass = await seedMinimalSchedulerInputs(page, founder.email)
    // The shared seed starts the school two weeks ago, so before 9:00 the engine
    // plans both lessons for today. Move the year to the next Monday first.
    await apiRequest(page, 'POST', '/school/settings/', {
      school_start_date: schoolDates.schoolStartDate,
      school_hard_end_date: schoolDates.schoolHardEndDate,
      preferred_end_date: schoolDates.schoolHardEndDate,
      repair_stability_window_days: 0,
    })
    await generateAndApproveThroughUi(page)

    const classSubjects = await apiRequest(page, 'GET', `/classes/${seededClass.id}/subjects`)
    const teacherId = classSubjects.subjects[0].teacher_id
    const teachers = await apiRequest(page, 'GET', '/teachers/')
    const teacherName = teachers.find((teacher) => teacher.id === teacherId).name
    const lessonDates = await futureLessonDates(page, teacherId)
    expect(lessonDates.length).toBeGreaterThan(0)
    const [from, to] = [lessonDates[0], lessonDates.at(-1)]
    const lessons = lessonDates.length === 1
      ? '1 aula publicada fica'
      : `${lessonDates.length} aulas publicadas ficam`
    const dialog = page.getByRole('dialog')
    const rules = page.getByRole('list', { name: 'Lista de regras' }).getByRole('listitem')

    await test.step('cria as férias e vê quantas aulas ficam contra', async () => {
      await goTo(page, '/school-rules')
      await expectRouteReady(page, '/school-rules')
      await page.getByRole('button', { name: 'Nova regra', exact: true }).click()
      await dialog.getByLabel('Tipo de regra').selectOption('UNAVAILABLE')
      await dialog.getByRole('checkbox', { name: teacherName, exact: true }).check()
      await dialog.getByLabel('Quando').selectOption('range')
      await fillDate(dialog, 'Desde', from)
      await fillDate(dialog, 'Até', to)
      await expect(dialog.getByText(`${lessons} contra esta regra. Nada muda até atualizar o horário.`, { exact: true }))
        .toBeVisible({ timeout: 30_000 })
      await expectFits(page, testInfo, 'rule-form')
      await dialog.getByRole('button', { name: 'Criar regra', exact: true }).click()
      await expect(dialog).toBeHidden()
      await expect(rules).toHaveCount(1)
      await expect(rules.first()).toContainText(`${teacherName} não está disponível de ${formatDateInput(from)} a ${formatDateInput(to)}`)
    })

    const nextFrom = addDaysIso(to, 100)

    await test.step('copia a regra para outro período', async () => {
      await rules.first().getByRole('button', { name: /^Copiar:/ }).click()
      await expect(dialog.getByRole('checkbox', { name: teacherName, exact: true })).toBeChecked()
      await fillDate(dialog, 'Até', addDaysIso(nextFrom, 4))
      await fillDate(dialog, 'Desde', nextFrom)
      await expect(dialog.getByText('Nenhuma aula publicada fica contra esta regra.', { exact: true })).toBeVisible({ timeout: 30_000 })
      await dialog.getByRole('button', { name: 'Criar regra', exact: true }).click()
      await expect(dialog).toBeHidden()
      await expect(rules).toHaveCount(2)
    })

    await test.step('desliga a cópia', async () => {
      const copy = rules.filter({ hasText: formatDateInput(nextFrom) })
      await copy.getByRole('button', { name: /^Desligar:/ }).click()
      await expect(copy).toContainText('Desligada')
      await expect(copy.getByRole('button', { name: /^Ligar:/ })).toBeVisible()
      await expectFits(page, testInfo, 'rule-list')
      await expectNoAppCrash(page)
    })
  } catch (error) {
    primaryError = error
  } finally {
    try {
      if (founder) await cleanupFreshFounder(client, founder)
    } catch (error) {
      cleanupError = error
    }
  }

  if (primaryError && cleanupError) {
    throw new globalThis.AggregateError([primaryError, cleanupError], 'School rules journey and cleanup failed.')
  }
  if (primaryError) throw primaryError
  if (cleanupError) throw cleanupError
})

test('regras: blocos de aulas em várias disciplinas de uma vez', async ({ page }, testInfo) => {
  test.setTimeout(300_000)

  attachRuntimeGuards(page)
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the subject blocks journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, 'Blocks')
    await completeFoundation(page, nextSchoolDates())
    for (const name of ['Redes', 'Sistemas', 'Português']) {
      await apiRequest(page, 'POST', '/subjects/', { name, modules: [] })
    }
    const row = (name) => page.getByRole('row').filter({ has: page.getByRole('checkbox', { name: `Selecionar ${name}`, exact: true }) })
    const dialog = page.getByRole('dialog')

    await test.step('marca duas disciplinas como tecnológicas de uma vez', async () => {
      await goTo(page, '/subjects')
      await expectRouteReady(page, '/subjects')
      await page.getByRole('checkbox', { name: 'Selecionar Redes', exact: true }).check()
      await page.getByRole('checkbox', { name: 'Selecionar Sistemas', exact: true }).check()
      await page.getByRole('button', { name: 'Marcar', exact: true }).click()
      await page.getByRole('button', { name: 'Marcar como tecnológicas', exact: true }).click()
      await expect(dialog).toContainText('Vai mudar 2 disciplinas.')
      await dialog.getByRole('button', { name: 'Aplicar', exact: true }).click()
      await expect(dialog).toBeHidden()
    })

    await test.step('recarrega, vê as marcas e os valores 2, 4, 4', async () => {
      await page.reload()
      await expectRouteReady(page, '/subjects')
      await expect(row('Redes')).toContainText('Tecnológica')
      await expect(row('Sistemas')).toContainText('Tecnológica')
      await expect(row('Português')).not.toContainText('Tecnológica')
      await expectFits(page, testInfo, 'subjects-list')
      await page.getByRole('button', { name: 'Editar Redes', exact: true }).click()
      await expect(dialog.getByRole('checkbox', { name: 'Disciplina tecnológica', exact: true })).toBeChecked()
      await expect(dialog.getByLabel('Mínimo de horas seguidas')).toHaveValue('2')
      await expect(dialog.getByLabel('Máximo de horas seguidas')).toHaveValue('4')
      await expect(dialog.getByLabel('Máximo de horas por dia')).toHaveValue('4')
      await expectFits(page, testInfo, 'subject-form')
      await expectNoAppCrash(page)
    })
  } catch (error) {
    primaryError = error
  } finally {
    try {
      if (founder) await cleanupFreshFounder(client, founder)
    } catch (error) {
      cleanupError = error
    }
  }

  if (primaryError && cleanupError) {
    throw new globalThis.AggregateError([primaryError, cleanupError], 'Subject blocks journey and cleanup failed.')
  }
  if (primaryError) throw primaryError
  if (cleanupError) throw cleanupError
})

// A school of its own with one class, one teacher and a Monday to Friday grid of one-hour lessons.
async function withTeachingSchool(page, label, run) {
  attachRuntimeGuards(page)
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for the school rules journey.')
  const client = createClerkClient({ secretKey })

  let founder
  let primaryError = null
  let cleanupError = null

  try {
    founder = await createFreshFounder(page, client, label)
    await completeFoundation(page, nextSchoolDates())
    const seededClass = await seedMinimalSchedulerInputs(page, founder.email)
    const classSubjects = await apiRequest(page, 'GET', `/classes/${seededClass.id}/subjects`)
    const teachers = await apiRequest(page, 'GET', '/teachers/')
    await run(teachers.find((teacher) => teacher.id === classSubjects.subjects[0].teacher_id).name)
  } catch (error) {
    primaryError = error
  } finally {
    try {
      if (founder) await cleanupFreshFounder(client, founder)
    } catch (error) {
      cleanupError = error
    }
  }

  if (primaryError && cleanupError) {
    throw new globalThis.AggregateError([primaryError, cleanupError], 'School rules journey and cleanup failed.')
  }
  if (primaryError) throw primaryError
  if (cleanupError) throw cleanupError
}

async function openNewRule(page, kind) {
  await goTo(page, '/school-rules')
  await expectRouteReady(page, '/school-rules')
  await page.getByRole('button', { name: 'Nova regra', exact: true }).click()
  await page.getByRole('dialog').getByLabel('Tipo de regra').selectOption(kind)
}

test('regras: exatamente 12 horas de um professor, proporcional nas semanas incompletas', async ({ page }, testInfo) => {
  test.setTimeout(300_000)

  await withTeachingSchool(page, 'Hours', async (teacherName) => {
    // From a Wednesday to the Friday of the week after: the first week is always short.
    const from = addDaysIso(weekStartOf(isoDate(new Date())), 16)
    const to = addDaysIso(from, 9)
    const dialog = page.getByRole('dialog')
    const rules = page.getByRole('list', { name: 'Lista de regras' }).getByRole('listitem')
    const sentence = `${teacherName} tem exatamente 12 horas por semana de ${formatDateInput(from)} a ${formatDateInput(to)}, proporcional nas semanas incompletas`

    await test.step('cria a regra e vê a frase e as semanas incompletas antes de guardar', async () => {
      await openNewRule(page, 'TEACHER_HOURS')
      await dialog.getByLabel('Professor', { exact: true }).selectOption({ label: teacherName })
      await dialog.getByLabel('Que limite').selectOption('exactly')
      await dialog.getByLabel('Horas por semana').fill('12')
      await dialog.getByRole('checkbox', { name: 'Nas semanas com menos dias de aulas, pedir só a parte proporcional' }).check()
      await dialog.getByLabel('Quando').selectOption('range')
      await fillDate(dialog, 'Desde', from)
      await fillDate(dialog, 'Até', to)
      await expect(dialog.getByText(sentence, { exact: true })).toBeVisible({ timeout: 30_000 })
      const weeks = dialog.getByRole('region', { name: 'Semanas com menos dias de aulas' }).getByRole('listitem')
      await expect(weeks.first()).toHaveText(/^Semana de .+: [1-3] dias? de aulas, .+ horas?$/)
      await expectFits(page, testInfo, 'rule-hours-form')
      await dialog.getByRole('button', { name: 'Criar regra', exact: true }).click()
      await expect(dialog).toBeHidden()
    })

    await test.step('recarrega e vê a regra na lista', async () => {
      await page.reload()
      await expectRouteReady(page, '/school-rules')
      await expect(rules).toHaveCount(1)
      await expect(rules.first()).toContainText(sentence)
      await expectFits(page, testInfo, 'rule-hours-list')
      await expectNoAppCrash(page)
    })
  })
})

test('regras: exceção aos blocos de um professor', async ({ page }, testInfo) => {
  test.setTimeout(300_000)

  await withTeachingSchool(page, 'Exception', async (teacherName) => {
    const dialog = page.getByRole('dialog')
    const rules = page.getByRole('list', { name: 'Lista de regras' }).getByRole('listitem')

    await openNewRule(page, 'BLOCK_EXCEPTION')
    await dialog.getByRole('checkbox', { name: teacherName, exact: true }).check()
    await dialog.getByLabel('Máximo de horas por dia').fill('6')
    await expectFits(page, testInfo, 'rule-exception-form')
    await dialog.getByRole('button', { name: 'Criar regra', exact: true }).click()
    await expect(dialog).toBeHidden()
    await page.reload()
    await expectRouteReady(page, '/school-rules')
    await expect(rules).toHaveCount(1)
    await expect(rules.first()).toContainText(teacherName)
    await expectNoAppCrash(page)
  })
})
