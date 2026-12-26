import { expect, test } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  goTo,
  loginAsAdminReal,
} from '../utils/clerk-helpers.js'
import {
  firstPublishedFutureSlot,
  generateAndApproveThroughUi,
  seedMinimalSchedulerInputs,
} from '../utils/scheduler-fixtures.js'

const CLASS_NAME = 'E2E Dashboard Class'
const MAX_WEEKS = 10

async function setPublicLink(page, enabled) {
  await goTo(page, '/config')
  await page.getByRole('tab', { name: 'Horário público', exact: true }).click()
  const toggle = page.getByRole('checkbox', { name: 'Mostrar o horário das turmas num link público' })
  if ((await toggle.isChecked()) !== enabled) {
    const saved = page.waitForResponse((response) => new URL(response.url()).pathname === '/api/v1/school/settings/public-timetable'
      && response.request().method() === 'PUT')
    await toggle.click()
    expect((await saved).status()).toBe(200)
  }
  await expect(toggle).toBeChecked({ checked: enabled })
}

test('o aluno vê o horário da turma pelo link público, sem professores', async ({ page, browser }) => {
  test.setTimeout(300_000)
  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })
  await loginAsAdminReal(page)
  await goTo(page, '/dashboard')
  await seedMinimalSchedulerInputs(page)
  await generateAndApproveThroughUi(page)

  await setPublicLink(page, true)
  const link = (await page.locator('code').filter({ hasText: '/horario/' }).innerText()).trim()
  expect(new URL(link).pathname).toMatch(/^\/horario\/[A-Za-z0-9_-]{22}$/)

  const visitorContext = await browser.newContext()
  try {
    const visitor = await visitorContext.newPage()
    allowApiFailure(visitor, { status: 404, url: '/api/v1/public/timetables/' })
    attachRuntimeGuards(visitor)
    const opened = await visitor.goto(link)
    expect(opened.headers()['x-robots-tag']).toBe('noindex, nofollow')

    const classSelect = visitor.getByRole('combobox', { name: 'Turma' })
    await classSelect.selectOption({ label: CLASS_NAME })
    const classId = await classSelect.inputValue()
    const lesson = await firstPublishedFutureSlot(page, classId)

    const cells = visitor.getByRole('gridcell', { name: new RegExp(lesson.subject.name) })
    // The response arrives before the grid is drawn: count only a drawn week.
    const drawnWeek = cells.or(visitor.getByText('Sem aulas nesta semana')).first()
    await expect(drawnWeek).toBeVisible()
    for (let week = 0; week < MAX_WEEKS && !(await cells.count()); week += 1) {
      const loaded = visitor.waitForResponse((response) => new URL(response.url()).pathname.endsWith('/week'))
      await visitor.getByRole('button', { name: 'Próxima semana', exact: true }).click()
      expect((await loaded).status()).toBe(200)
      await expect(drawnWeek).toBeVisible()
    }
    await expect(cells.first()).toBeVisible()
    await expect(cells.first()).toContainText(lesson.room.name)
    await expect(visitor.getByText(lesson.teacher.name)).toHaveCount(0)

    await setPublicLink(page, false)
    await visitor.reload()
    await expect(visitor.getByRole('heading', { name: 'Esta ligação não está disponível.' })).toBeVisible()
  } finally {
    await visitorContext.close()
  }
})
