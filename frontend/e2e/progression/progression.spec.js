import { createClerkClient } from '@clerk/backend'
import { expect, test } from '@playwright/test'
import {
  attachRuntimeGuards,
  clickSidebarRoute,
  expectNoAppCrash,
  expectRouteReady,
} from '../utils/clerk-helpers.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'
import { apiRequest, getNormalRoomTypeId } from '../utils/scheduler-fixtures.js'

const OPERATION_TIMEOUT_MS = 30_000
const TEST_TIMEOUT_MS = 300_000

const FIXTURE = {
  subjectName: 'E2E Progressao Subject',
  moduleName: 'E2E Progressao Module',
  moduleCode: 'E2E-PROG-1',
  unassignedSubjectName: 'E2E Progressao Sem Professor',
  unassignedModuleName: 'E2E Progressao Unassigned Module',
  unassignedModuleCode: 'E2E-PROG-2',
  courseName: 'E2E Progressao Course',
  courseAbbreviation: 'E2EPROG',
  className: 'E2E Progressao Class',
  roomName: 'E2E Progressao Room',
}

function toIsoDate(value) {
  const year = value.getFullYear()
  const month = String(value.getMonth() + 1).padStart(2, '0')
  const day = String(value.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function progressionWindowDates() {
  const start = new Date()
  start.setHours(12, 0, 0, 0)
  const daysSinceMonday = (start.getDay() + 6) % 7
  start.setDate(start.getDate() - daysSinceMonday + 7)
  const preferredEnd = new Date(start)
  preferredEnd.setDate(preferredEnd.getDate() + 2)
  const hardEnd = new Date(start)
  hardEnd.setDate(hardEnd.getDate() + 28)
  return {
    schoolStartDate: toIsoDate(start),
    preferredEndDate: toIsoDate(preferredEnd),
    schoolHardEndDate: toIsoDate(hardEnd),
    startYear: start.getFullYear(),
    endYear: Math.max(hardEnd.getFullYear(), start.getFullYear() + 1),
  }
}

async function activateFoundation(page, dates) {
  await expectRouteReady(page, '/foundation')
  await expect(page.locator('#school_start_date')).toBeEnabled({ timeout: OPERATION_TIMEOUT_MS })
  await page.locator('#school_start_date').fill(dates.schoolStartDate)
  await page.locator('#school_hard_end_date').fill(dates.schoolHardEndDate)
  for (let step = 1; step < 8; step += 1) {
    await page.getByRole('button', { name: /seguinte/i }).click()
  }
  await page.getByRole('button', { name: /ignorar por agora/i }).click()
  await page.getByRole('button', { name: /ignorar por agora/i }).click()
  await page.getByRole('checkbox', { name: /confirmo que revi/i }).check()
  const completeResponse = page.waitForResponse((response) => (
    response.url().includes('/api/v1/foundation/complete')
    && response.request().method() === 'POST'
  ))
  await page.getByRole('button', { name: /^ativar escola$/i }).click()
  expect((await completeResponse).status()).toBe(200)
  await expectRouteReady(page, '/dashboard')
}

async function seedProgressionInputs(page, dates) {
  await apiRequest(page, 'POST', '/school/settings/', {
    school_start_date: dates.schoolStartDate,
    school_hard_end_date: dates.schoolHardEndDate,
    preferred_end_date: dates.preferredEndDate,
    repair_stability_window_days: 0,
  })
  // One Monday per week with 4 usable 60-min slots (240 min/week):
  // start -> preferredEnd has 1 Monday (240 min < 480 min required);
  // start -> hardEnd has 5 Mondays (1200 min >= 480 min required).
  await apiRequest(page, 'POST', '/school/grid-settings/regenerate', {
    grid_settings: {
      lunch_window_start: '12:30',
      lunch_window_end: '14:00',
      lunch_min_duration_minutes: 60,
    },
    timeslots: {
      start_time: '09:00',
      end_time: '14:00',
      slot_duration_minutes: 60,
      break_duration_minutes: 0,
      days_of_week: [0],
    },
  })

  const normalRoomTypeId = await getNormalRoomTypeId(page)
  const subject = await apiRequest(page, 'POST', '/subjects/', {
    name: FIXTURE.subjectName,
    room_type_id: normalRoomTypeId,
    modules: [{
      name: FIXTURE.moduleName,
      code: FIXTURE.moduleCode,
      hours_total: 6,
      order: 0,
    }],
  })
  const unassignedSubject = await apiRequest(page, 'POST', '/subjects/', {
    name: FIXTURE.unassignedSubjectName,
    room_type_id: normalRoomTypeId,
    modules: [{
      name: FIXTURE.unassignedModuleName,
      code: FIXTURE.unassignedModuleCode,
      hours_total: 2,
      order: 0,
    }],
  })

  const members = await apiRequest(page, 'GET', '/members')
  const founderMember = members.items?.[0]
  if (!founderMember) {
    throw new Error('Fresh founder organization member was not found.')
  }
  const teacher = await apiRequest(page, 'PATCH', `/members/${founderMember.id}`, {
    capabilities: Array.from(new Set([...(founderMember.capabilities || []), 'teacher'])),
    teacher_access_mode: 'platform',
    subject_ids: [subject.id],
    lock_version: founderMember.lock_version,
  })
  if (!teacher.teacher_id) {
    throw new Error('Fresh founder did not expose a teacher_id after competency update.')
  }

  await apiRequest(page, 'POST', '/rooms/', {
    name: FIXTURE.roomName,
    room_type_id: normalRoomTypeId,
    capacity: 30,
  })
  const course = await apiRequest(page, 'POST', '/courses/', {
    name: FIXTURE.courseName,
    abbreviation: FIXTURE.courseAbbreviation,
    subject_ids: [subject.id, unassignedSubject.id],
    teacher_assignments: [],
    classes_config: [],
  })
  const classroom = await apiRequest(page, 'POST', `/courses/${course.id}/classes`, {
    name: FIXTURE.className,
    size: 20,
    grade_level: 10,
    start_year: dates.startYear,
    end_year: dates.endYear,
  })
  await apiRequest(page, 'POST', `/classes/${classroom.id}/subjects`, {
    subject_id: subject.id,
  })
  await apiRequest(page, 'PATCH', `/classes/${classroom.id}/subjects/${subject.id}`, {
    teacher_id: teacher.teacher_id,
  })
  await apiRequest(page, 'POST', `/classes/${classroom.id}/subjects`, {
    subject_id: unassignedSubject.id,
  })

  return { classId: classroom.id }
}

test('admin sees the Progressão risk, expands modules, opens teachers, authorizes and revokes more days', async ({
  page,
}) => {
  test.setTimeout(TEST_TIMEOUT_MS)
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for progression E2E.')
  const client = createClerkClient({ secretKey })
  const dates = progressionWindowDates()
  let founder
  let primaryError = null
  let cleanupError = null

  attachRuntimeGuards(page)

  try {
    founder = await createFreshFounder(page, client, 'Progression')
    await activateFoundation(page, dates)
    const { classId } = await seedProgressionInputs(page, dates)

    const report = await apiRequest(page, 'GET', '/progression')
    expect(report.is_estimate).toBe(true)
    const classProgress = report.classes.find((item) => item.class_id === classId)
    expect(classProgress, 'seeded class should appear in the progression report').toBeTruthy()
    expect(classProgress.risk_status).toBe('DOES_NOT_FIT')
    expect(classProgress.risk_causes).toContain('MODULE_WITHOUT_TEACHER')
    const teacher = report.teachers.find((item) => item.class_ids.includes(classId))
    expect(teacher, 'seeded teacher should appear in the progression report').toBeTruthy()

    await clickSidebarRoute(page, '/progression')
    await expectRouteReady(page, '/progression')

    await expect(page.getByText(
      'Ainda não há horário publicado. Estes valores são uma estimativa.',
    )).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(page.getByText(FIXTURE.className)).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(page.getByText('Não cabe').first()).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(page.getByText('Módulo sem professor').first()).toBeVisible({
      timeout: OPERATION_TIMEOUT_MS,
    })

    await page.getByTestId(`expand-class-${classId}`).click()
    await expect(page.getByText(FIXTURE.moduleName)).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(page.getByText(FIXTURE.unassignedModuleName)).toBeVisible({
      timeout: OPERATION_TIMEOUT_MS,
    })

    await page.getByRole('tab', { name: /Professores/i }).click()
    const teacherRow = page.getByTestId(`progression-teacher-${teacher.teacher_id}`)
    await expect(teacherRow).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(teacherRow).toContainText(teacher.teacher_name)

    await page.getByRole('tab', { name: /Turmas/i }).click()
    const authorizeResponsePromise = page.waitForResponse((response) => (
      response.url().includes('/api/v1/scheduler/deadline-authorizations')
      && response.request().method() === 'POST'
    ), { timeout: OPERATION_TIMEOUT_MS })
    await page.getByTestId(`authorize-class-${classId}`).click()
    const authorizeResponse = await authorizeResponsePromise
    expect(authorizeResponse.ok()).toBeTruthy()
    const authorizePayload = await authorizeResponse.json()
    const authorizedRecord = authorizePayload.items.find((item) => item.class_id === classId)
    expect(authorizedRecord).toBeTruthy()

    const authList = page.getByTestId('deadline-authorizations-list')
    await expect(authList).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(authList).toContainText(FIXTURE.className)
    await expect(authList).toContainText(
      `Autorizado por ${authorizedRecord.authorized_by_name || 'Direção'}`,
    )

    const revokeResponsePromise = page.waitForResponse((response) => (
      response.url().includes(`/api/v1/scheduler/deadline-authorizations/${classId}`)
      && response.request().method() === 'DELETE'
    ), { timeout: OPERATION_TIMEOUT_MS })
    await page.getByTestId(`revoke-authorization-${classId}`).click()
    const revokeResponse = await revokeResponsePromise
    expect(revokeResponse.status()).toBe(204)

    await expect(page.getByTestId('deadline-authorizations-list')).toHaveCount(0)
    await expect(page.getByTestId(`authorize-class-${classId}`)).toBeVisible({
      timeout: OPERATION_TIMEOUT_MS,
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

  if (primaryError) throw primaryError
  if (cleanupError) throw cleanupError
})
