import { createClerkClient } from '@clerk/backend'
import { expect, test } from '@playwright/test'
import {
  allowApiFailure,
  attachRuntimeGuards,
  expectNoAppCrash,
  expectRouteReady,
  goTo,
} from '../utils/clerk-helpers.js'
import { cleanupFreshFounder, createFreshFounder } from '../utils/fresh-founder.js'
import {
  apiRequest,
  getNormalRoomTypeId,
  waitForEnabledOrFail,
  waitForJobToSucceed,
} from '../utils/scheduler-fixtures.js'

const OPERATION_TIMEOUT_MS = 30_000
const TEST_TIMEOUT_MS = 300_000

const FIXTURE = {
  subjectName: 'E2E Partial Subject',
  moduleName: 'E2E Partial Module',
  moduleCode: 'E2E-PART-1',
  courseName: 'E2E Partial Course',
  courseAbbreviation: 'E2EPART',
  className: 'E2E Partial Class',
  roomName: 'E2E Partial Room',
}

function toIsoDate(value) {
  const year = value.getFullYear()
  const month = String(value.getMonth() + 1).padStart(2, '0')
  const day = String(value.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function partialWindowDates() {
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

async function seedPartialScheduleInputs(page, dates) {
  await apiRequest(page, 'POST', '/school/settings/', {
    school_start_date: dates.schoolStartDate,
    school_hard_end_date: dates.schoolHardEndDate,
    preferred_end_date: dates.preferredEndDate,
    repair_stability_window_days: 0,
  })
  // One Monday per week with 4 usable 60-min slots (240 min/week):
  // start -> preferredEnd has 1 Monday (240 min < 360 min required);
  // start -> hardEnd has 5 Mondays (1200 min >= 360 min required).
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
    subject_ids: [subject.id],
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

  return { classId: classroom.id }
}

async function triggerScheduleGeneration(page) {
  const generateButton = page.getByRole('button', { name: /(?:Gerar|Atualizar) Hor.rio/i })
  await waitForEnabledOrFail(page, generateButton, 'generate schedule button should become enabled')

  const generateResponsePromise = page.waitForResponse((response) => (
    response.url().includes('/api/v1/scheduler/generate')
    && response.request().method() === 'POST'
  ), { timeout: OPERATION_TIMEOUT_MS })
  await generateButton.click()
  await page.getByRole('button', { name: /Iniciar gera/i }).click()

  const generateResponse = await generateResponsePromise
  const responseText = await generateResponse.text()
  expect(
    generateResponse.ok(),
    `scheduler generate failed: ${generateResponse.status()} ${responseText}`,
  ).toBeTruthy()
  const { job: { id: jobId } } = JSON.parse(responseText)
  const job = await waitForJobToSucceed(page, jobId)
  return job
}

async function expectPartialProposal(page, classId) {
  const summary = page.getByTestId('partial-proposal-summary')
  await expect(summary).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
  await expect(page.getByText('Horário com horas por colocar').first()).toBeVisible({
    timeout: OPERATION_TIMEOUT_MS,
  })
  await expect(summary).toContainText(FIXTURE.className)
  await expect(summary).toContainText(FIXTURE.subjectName)
  await expect(summary).toContainText(FIXTURE.moduleName)
  await expect(summary).toContainText(/A turma .* precisa de mais/i)
  await expect(page.getByTestId(`authorize-class-${classId}`)).toBeVisible()
  await expect(page.getByRole('button', { name: /^Aprovar com .+ por colocar$/i })).toBeVisible()
}

test('admin generates partial schedule, authorizes and revokes class deadline, and approves partial proposal', async ({
  page,
}) => {
  test.setTimeout(TEST_TIMEOUT_MS)
  const secretKey = process.env.CLERK_SECRET_KEY
  if (!secretKey) throw new Error('CLERK_SECRET_KEY is required for partial schedule E2E.')
  const client = createClerkClient({ secretKey })
  const dates = partialWindowDates()
  let founder
  let primaryError = null
  let cleanupError = null

  attachRuntimeGuards(page)
  allowApiFailure(page, { status: 404, url: '/api/v1/scheduler/drafts/current' })

  try {
    founder = await createFreshFounder(page, client, 'Partial Sched')
    await activateFoundation(page, dates)
    const { classId } = await seedPartialScheduleInputs(page, dates)

    await goTo(page, '/schedules')
    await expectRouteReady(page, '/schedules')

    // 1. Initial generation produces a partial proposal before preferred_end_date.
    const partialJob1 = await triggerScheduleGeneration(page)
    expect(partialJob1.result_code).toBe('PARTIAL')
    await expectPartialProposal(page, classId)

    // 2. Authorize the class past preferred_end_date -> list shows class & authorizer, proposal becomes stale.
    const authorizeResponsePromise = page.waitForResponse((response) => (
      response.url().includes('/api/v1/scheduler/deadline-authorizations')
      && response.request().method() === 'POST'
    ), { timeout: OPERATION_TIMEOUT_MS })
    const statusAfterAuthPromise = page.waitForResponse((response) => (
      response.url().includes('/api/v1/scheduler/status')
      && response.request().method() === 'GET'
      && response.ok()
    ), { timeout: OPERATION_TIMEOUT_MS })
    await page.getByTestId(`authorize-class-${classId}`).click()
    const authorizeResponse = await authorizeResponsePromise
    expect(authorizeResponse.ok()).toBeTruthy()
    const authorizePayload = await authorizeResponse.json()
    await statusAfterAuthPromise

    const authorizedRecord = authorizePayload.items.find((item) => item.class_id === classId)
    expect(authorizedRecord).toBeTruthy()
    const authList = page.getByTestId('deadline-authorizations-list')
    await expect(authList).toBeVisible({ timeout: OPERATION_TIMEOUT_MS })
    await expect(authList).toContainText(FIXTURE.className)
    await expect(authList).toContainText(
      `Autorizado por ${authorizedRecord.authorized_by_name || 'Direção'}`,
    )
    await expect(page.getByTestId('stale-proposal-warning')).toBeVisible({
      timeout: OPERATION_TIMEOUT_MS,
    })

    // 3. Re-generating with authorization produces a complete proposal.
    const completeJob = await triggerScheduleGeneration(page)
    expect(completeJob.result_code).toBe('COMPLETE')
    await expect(page.getByText('Resultado completo').first()).toBeVisible({
      timeout: OPERATION_TIMEOUT_MS,
    })
    await expect(page.getByTestId('partial-proposal-summary')).toHaveCount(0)
    await expect(page.getByTestId('stale-proposal-warning')).toHaveCount(0)

    // 4. Revoke authorization -> list clears and current proposal becomes stale.
    const revokeResponsePromise = page.waitForResponse((response) => (
      response.url().includes(`/api/v1/scheduler/deadline-authorizations/${classId}`)
      && response.request().method() === 'DELETE'
    ), { timeout: OPERATION_TIMEOUT_MS })
    const statusAfterRevokePromise = page.waitForResponse((response) => (
      response.url().includes('/api/v1/scheduler/status')
      && response.request().method() === 'GET'
      && response.ok()
    ), { timeout: OPERATION_TIMEOUT_MS })
    await page.getByTestId(`revoke-authorization-${classId}`).click()
    const revokeResponse = await revokeResponsePromise
    expect(revokeResponse.status()).toBe(204)
    await statusAfterRevokePromise

    await expect(page.getByTestId('deadline-authorizations-list')).toHaveCount(0)
    await expect(page.getByTestId('stale-proposal-warning')).toBeVisible({
      timeout: OPERATION_TIMEOUT_MS,
    })

    // 5. Re-generating without authorization returns partial proposal -> approve explicitly.
    const partialJob2 = await triggerScheduleGeneration(page)
    expect(partialJob2.result_code).toBe('PARTIAL')
    await expectPartialProposal(page, classId)

    const approveButton = page.getByRole('button', { name: /^Aprovar com .+ por colocar$/i })
    await waitForEnabledOrFail(page, approveButton, 'explicit partial approve button should be enabled', {
      includeStaleProposal: true,
    })
    const approvalResponsePromise = page.waitForResponse((response) => (
      response.url().includes('/api/v1/scheduler/drafts/')
      && response.url().endsWith('/approve')
      && response.request().method() === 'POST'
    ), { timeout: OPERATION_TIMEOUT_MS })
    await approveButton.click()
    const approvalResponse = await approvalResponsePromise
    expect(
      approvalResponse.ok(),
      `partial draft approval failed: ${approvalResponse.status()} ${await approvalResponse.text()}`,
    ).toBeTruthy()

    await expect(page.getByTestId('partial-proposal-summary')).toHaveCount(0)
    await expect(page.getByText('Proposta pendente')).toHaveCount(0)
    const finalStatus = await apiRequest(page, 'GET', '/scheduler/status')
    expect(finalStatus.publication_state).toBe('PUBLISHED')
    expect(finalStatus.pending_proposal).toBeNull()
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
