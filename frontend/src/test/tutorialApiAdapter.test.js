import { describe, expect, it } from 'vitest'
import { TUTORIAL_ACTIONS } from '../features/tutorial/tutorialContent'
import { applyTutorialDemoAction, createTutorialScenario } from '../features/tutorial/tutorialScenario'
import { createTutorialApiAdapter } from '../features/tutorial/tutorialApiAdapter'

function makeRuntime(stepId, readOnly = false) {
  let scenario = createTutorialScenario(stepId)
  const adapter = createTutorialApiAdapter({
    stepId,
    readOnly,
    getScenario: () => scenario,
    applyAction: (action) => {
      scenario = applyTutorialDemoAction(scenario, action)
      return scenario
    },
  })
  return {
    request: (url, config = {}) => adapter({ url, ...config }),
    getScenario: () => scenario,
  }
}

describe('tutorial v3 local API adapter', () => {
  it('serves the deterministic catalog and class plan through the normal API shapes', async () => {
    const runtime = makeRuntime('class_plan')
    const subjects = (await runtime.request('/subjects/')).data
    expect(subjects).toHaveLength(2)
    expect(subjects[0]).toMatchObject({ id: 1, name: 'Programação', room_type: { id: 2, name: 'Laboratório', is_normal: false } })
    expect(subjects[0].modules[0]).toMatchObject({ hours_total: 2 })

    const course = (await runtime.request('/courses/1')).data
    expect(course).toMatchObject({ id: 1, name: 'Curso de Informática', abbreviation: 'TIS' })
    expect(course.classes).toEqual([expect.objectContaining({ id: 1, name: '10.º TIS', course_id: 1 })])

    const classSubjects = (await runtime.request('/classes/1/subjects')).data
    expect(classSubjects.subjects).toEqual(expect.arrayContaining([
      expect.objectContaining({ subject_id: 1, teacher_id: 1 }),
    ]))
    const programming = classSubjects.subjects.find((subject) => subject.subject_id === 1)
    expect(programming.room_type).toEqual({ id: 2, name: 'Laboratório', is_normal: false })
    expect(programming.modules.length).toBeGreaterThan(0)
    expect(programming.modules.every((module) => module.selected === true)).toBe(true)
    expect(programming.joint_group).toBeNull()
    expect(programming.modules[0]).toMatchObject({
      id: expect.any(Number),
      name: expect.any(String),
      hours_total: expect.any(Number),
      order: expect.any(Number),
      selected: true,
      catalogue_hours_total: expect.any(Number),
      catalogue_order: expect.any(Number),
      teacher_id: 1,
      teacher_is_active: true,
      own_teacher_id: null,
      own_required_minutes: null,
      own_order: null,
    })
    const unchanged = await runtime.request('/classes/1/subjects/1', { method: 'patch', data: { modules: [{ module_id: 1, required_minutes: 60 }] } })
    expect(unchanged.data.subjects.find((subject) => subject.subject_id === 1).teacher_id).toBe(1)
    expect((await runtime.request('/classes/1/available-subjects')).data).toEqual([])
    expect((await runtime.request('/classes/subjects/1/eligible-teachers')).data).toEqual([
      expect.objectContaining({ id: 1, subject_ids: [1] }),
    ])
  })

  it('serves the roles and meetings screens without network requests', async () => {
    const runtime = makeRuntime('team')
    const roleTypes = (await runtime.request('/role-types')).data
    expect(roleTypes).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: 1, name: 'Direção de turma', code: 'DT', is_system: true }),
      expect.objectContaining({ id: 4, name: 'Outros', code: 'OUTROS', is_system: true }),
    ]))
    expect((await runtime.request('/role-settings')).data).toEqual({
      role_weeks_per_year: 40,
      role_margin_percent: 50,
    })
    expect((await runtime.request('/teachers/1/roles')).data).toEqual([])
    expect((await runtime.request('/teachers/1/roles/week', {
      params: { week_start: '2025-09-15' },
    })).data).toMatchObject({
      teacher_id: 1,
      week_start: '2025-09-15',
      week: 1,
      entries: [],
    })
    expect((await runtime.request('/meetings')).data).toEqual([])
  })

  it('serves an empty calendar events collection without a network request', async () => {
    const runtime = makeRuntime('schedule')
    expect((await runtime.request('/school/calendar-events/')).data).toEqual([])
    expect((await runtime.request('/school/calendar-events')).data).toEqual([])
  })

  it('serves per-date weekly blocks through the range endpoint', async () => {
    const runtime = makeRuntime('schedule')
    const response = await runtime.request('/timeslots/range', {
      params: { from_date: '2026-04-20', to_date: '2026-04-26' },
    })

    expect(response.status).toBe(200)
    expect(response.data.days).toHaveLength(7)
    expect(response.data.transition_date).toBeNull()
    const monday = response.data.days[0]
    expect(monday.date).toBe('2026-04-20')
    expect(monday.blocks.length).toBeGreaterThan(0)
    expect(monday.blocks[0]).toMatchObject({ day_of_week: 0 })
    expect(monday.blocks[0]).toHaveProperty('start_time')
  })

  it('applies a declared catalog mutation in-memory before returning its response', async () => {
    const runtime = makeRuntime('rooms')
    const response = await runtime.request('/rooms/1', {
      method: 'patch',
      data: JSON.stringify({ name: 'Laboratório atualizado', room_type_id: 2, capacity: 30 }),
    })
    expect(response.status).toBe(200)
    expect(response.data).toMatchObject({ name: 'Laboratório atualizado', room_type: { id: 2, name: 'Laboratório', is_normal: false }, capacity: 30 })
    expect((await runtime.request('/rooms/')).data[0]).toMatchObject({ name: 'Laboratório atualizado', room_type: { id: 2, name: 'Laboratório', is_normal: false }, capacity: 30 })
  })

  it.each([
    ['rooms', '/rooms/1', '/rooms/', { external_code: ' SALA1 ' }, 'SALA1'],
    ['curriculum', '/subjects/1', '/subjects/', { external_code: 'PRG' }, 'PRG'],
    ['courses_classes', '/courses/1/classes/1', '/classes/', { name: '10.º TIS', size: 20, grade_level: 10, start_year: 2025, end_year: 2028, external_code: '10TIS' }, '10TIS'],
  ])('keeps the external code it edits in step %s', async (step, url, listUrl, body, code) => {
    const runtime = makeRuntime(step)
    const saved = await runtime.request(url, { method: 'patch', data: JSON.stringify(body) })

    expect(saved.data.external_code).toBe(code)
    expect((await runtime.request(listUrl)).data[0].external_code).toBe(code)
  })

  it('serves the school room types through the room type collection route', async () => {
    const runtime = makeRuntime('rooms')
    const response = await runtime.request('/room-types/')

    expect(response.data).toEqual(expect.arrayContaining([
      expect.objectContaining({ id: 1, name: 'Normal', is_normal: true }),
      expect.objectContaining({ id: 2, name: 'Laboratório', is_normal: false }),
    ]))
  })

  it('updates a tutorial subject using the room type id contract', async () => {
    const runtime = makeRuntime('curriculum')
    const response = await runtime.request('/subjects/1', {
      method: 'patch',
      data: JSON.stringify({ room_type_id: 5 }),
    })

    expect(response.data.room_type).toEqual({ id: 5, name: 'Oficina', is_normal: false })
  })

  it('serves a teacher with no proposal, then the marks written with the live page body', async () => {
    const runtime = makeRuntime('availability')
    expect((await runtime.request('/teachers/me/availability')).data)
      .toEqual({
        submitted: false,
        alternation_start: null,
        slots: [],
        lunch: [],
        lunch_window_start: null,
        lunch_window_end: null,
        lunch_min_duration_minutes: null,
      })

    const response = await runtime.request('/teachers/me/availability', {
      method: 'put',
      data: JSON.stringify({
        alternation_start: null,
        slots: [{ timeslot_id: 1, week: 1, score: 0 }, { timeslot_id: 2, week: 1, score: 2 }],
        lunch: [],
      }),
    })
    const expected = {
      submitted: true,
      alternation_start: null,
      slots: [{ timeslot_id: 1, week: 1, score: 0 }, { timeslot_id: 2, week: 1, score: 2 }],
      lunch: [],
      lunch_window_start: null,
      lunch_window_end: null,
      lunch_min_duration_minutes: null,
    }
    expect(response.data).toEqual(expected)
    expect((await runtime.request('/teachers/me/availability')).data).toEqual(expected)
  })

  it('serves no student groups', async () => {
    const runtime = makeRuntime('class_plan')
    expect((await runtime.request('/student-groups')).data).toEqual([])
  })

  it('serves a safe default presence rule for the teacher page', async () => {
    const runtime = makeRuntime('availability')
    const response = await runtime.request('/teachers/me/presence')

    expect(response.status).toBe(200)
    expect(response.data).toEqual({ lunch_required: true, minimum_hours: null, max_gap_hours: null })
  })

  it('serves an empty progression estimate for the Progressão page', async () => {
    const runtime = makeRuntime('schedule')
    const response = await runtime.request('/progression')

    expect(response.status).toBe(200)
    expect(response.data).toMatchObject({ is_estimate: true, classes: [], teachers: [] })
  })

  it('shows only the lessons of the chosen room', async () => {
    const runtime = makeRuntime('schedule')
    const week = (params) => runtime
      .request('/schedule/week', { params: { week_start: '2025-09-15', ...params } })
      .then(({ data }) => data)
    const all = await week({})
    const roomIds = [...new Set(all.map((slot) => slot.room.id))]

    for (const roomId of roomIds) {
      expect(await week({ room_id: roomId })).toEqual(all.filter((slot) => slot.room.id === roomId))
    }
    expect(await week({ room_id: 999 })).toEqual([])
  })

  it('supports complete schedule generation and approval without network requests', async () => {
    const runtime = makeRuntime('schedule')
    expect((await runtime.request('/scheduler/status')).data).toMatchObject({
      eligibility: { can_generate: true },
      pending_proposal: null,
      default_strategy: 'COMPLETE_GENERATION',
    })
    const generated = await runtime.request('/scheduler/generate', { method: 'post', data: '{}' })
    expect(generated.data.job).toMatchObject({ id: 81, status: 'SUCCEEDED', result_code: 'COMPLETE' })
    expect((await runtime.request('/scheduler/drafts/current')).data).toMatchObject({
      proposal_id: 71,
      status: 'PENDING',
      strategy: 'COMPLETE_GENERATION',
    })
    expect((await runtime.request('/scheduler/drafts/71/diff')).data).toMatchObject({
      is_first_generation: true,
      counts: { moved: 1 },
      total_changes: 1,
    })
    const approved = await runtime.request('/scheduler/drafts/71/approve', { method: 'post' })
    expect(approved.data).toMatchObject({ proposal_id: 71, status: 'APPROVED' })
    expect((await runtime.request('/scheduler/drafts/current')).data).toBeNull()
  })

  it('starts recovery with a pending partial draft and only publishes it on approval', async () => {
    const runtime = makeRuntime('recovery')
    expect((await runtime.request('/scheduler/drafts/current')).data).toMatchObject({
      proposal_id: 72,
      status: 'PENDING',
      strategy: 'ADAPTIVE_REPAIR',
      metrics: { disruption_cost: 2, excess_days: 1 },
    })
    const response = await runtime.request('/scheduler/drafts/72/approve', { method: 'post' })
    expect(response.data).toMatchObject({ proposal_id: 72, status: 'APPROVED' })
    expect((await runtime.request('/scheduler/drafts/current')).data).toBeNull()
    expect(runtime.getScenario().publishedRecoveryBlockIds).toEqual(['demo-block-recovery-1'])

    const baseWeek = (await runtime.request('/schedule/week', { params: { week_start: '2025-09-15' } })).data
    expect(baseWeek.some((slot) => slot.is_draft)).toBe(false)

    const recoveryWeek = (await runtime.request('/schedule/week', { params: { week_start: '2025-09-22' } })).data
    expect(recoveryWeek).toEqual([
      expect.objectContaining({
        date: '2025-09-23',
        is_draft: false,
        timeslot: expect.objectContaining({ day_of_week: 1 }),
      }),
    ])
  })

  it('creates an occurrence and then decides the prepared substitution', async () => {
    const occurrenceRuntime = makeRuntime('occurrences')
    await occurrenceRuntime.request('/schedule/lessons/1/log', {
      method: 'put',
      data: JSON.stringify({ status: 'OCCURRENCE', summary: '', notes: '' }),
    })
    expect((await occurrenceRuntime.request('/occurrences')).data.items[0]).toMatchObject({
      operational_state: 'OPEN_PENDING',
      status: 'GAP',
    })

    const substitutionRuntime = makeRuntime('substitutions')
    expect((await substitutionRuntime.request('/occurrences/1/substitutes/recommendations')).data[0]).toMatchObject({
      teacher_id: 2,
      subject_id: 2,
    })
    const decided = await substitutionRuntime.request('/occurrences/1', {
      method: 'patch',
      data: JSON.stringify({ status: 'SUBSTITUTED', substitute_teacher_id: 2, substitute_subject_id: 2 }),
    })
    expect(decided.data).toMatchObject({ operational_state: 'DECIDED_SUBSTITUTED', substitute_teacher_id: 2 })
  })

  it('returns the fixed debts and read-only operational pages', async () => {
    const debts = makeRuntime('hour_debts')
    expect((await debts.request('/occurrences/debts')).data).toMatchObject({
      total_gaps: 2,
      total_hours_owed: 2,
    })

    const readOnly = makeRuntime('recovery', true)
    await expect(readOnly.request('/scheduler/drafts/72/approve', { method: 'post' })).rejects.toMatchObject({
      response: { status: 403, data: { detail: { code: 'DEMO_READ_ONLY' } } },
    })

    const lessonApprovals = makeRuntime('weekly_close')
    const pending = (await lessonApprovals.request('/lesson-approvals/')).data
    expect(pending).toHaveLength(2)
    expect(pending).toEqual(expect.arrayContaining([
      expect.objectContaining({ kind: 'lesson', teacher_id: 1, subject_name: 'Programação', class_names: ['10.º TIS'] }),
    ]))
    const slots = (await lessonApprovals.request('/schedule/week', { params: { week_start: '2025-09-15', teacher_id: 1 } })).data
    expect(slots.length).toBeGreaterThan(0)
    expect(slots.every((slot) => !('week_timesheet_status' in slot) && !('timesheet_id' in slot))).toBe(true)
  })

  it('rejects routes and actions outside the current step contract', async () => {
    const runtime = makeRuntime('weekly_close')
    await expect(runtime.request('/scheduler/generate', { method: 'post' })).rejects.toMatchObject({
      response: { status: 403, data: { detail: { code: 'DEMO_ACTION_NOT_ALLOWED' } } },
    })
    await expect(runtime.request('/not-a-tutorial-route')).rejects.toMatchObject({
      response: { status: 400, data: { detail: { code: 'TUTORIAL_ROUTE_NOT_DECLARED' } } },
    })
    await expect(runtime.request('/scheduler/drafts/71/diff')).rejects.toMatchObject({
      response: { status: 404, data: { detail: { code: 'DRAFT_NOT_FOUND' } } },
    })
    await expect(runtime.request('/scheduler/jobs/999')).rejects.toMatchObject({
      response: { status: 404, data: { detail: { code: 'JOB_NOT_FOUND' } } },
    })
    expect(TUTORIAL_ACTIONS.GENERATE_SCHEDULE).toBe('GENERATE_SCHEDULE')
  })

  it('validates the substitution decision before resolving substitute entities', async () => {
    const runtime = makeRuntime('substitutions')
    await expect(runtime.request('/occurrences/1', {
      method: 'patch',
      data: JSON.stringify({ status: 'GAP' }),
    })).rejects.toMatchObject({
      response: { status: 400, data: { detail: { message: expect.stringContaining('SUBSTITUTED') } } },
    })
  })
})

describe('tutorial adapter subject blocks', () => {
  it('keeps the block settings of one and of several subjects', async () => {
    const runtime = makeRuntime('curriculum')
    await runtime.request('/subjects/1', { method: 'patch', data: { block_min: 2, block_max: 3 } })
    await runtime.request('/subjects/block-settings', { method: 'patch', data: { subject_ids: [1, 2], is_concentrated: true } })

    expect((await runtime.request('/subjects/')).data).toEqual([
      expect.objectContaining({ id: 1, block_min: 2, block_max: 3, is_concentrated: true }),
      expect.objectContaining({ id: 2, is_concentrated: true }),
    ])
  })

  it('answers requires_computers false by default and keeps the mark', async () => {
    const runtime = makeRuntime('curriculum')
    expect((await runtime.request('/subjects/')).data[0]).toMatchObject({ requires_computers: false })

    const updated = await runtime.request('/subjects/1', {
      method: 'patch',
      data: JSON.stringify({ requires_computers: true }),
    })
    expect(updated.data).toMatchObject({ requires_computers: true })
    expect((await runtime.request('/subjects/1')).data).toMatchObject({ requires_computers: true })
  })
})

describe('tutorial adapter room fields', () => {
  it('keeps the computers and preferred courses of a room', async () => {
    const runtime = makeRuntime('rooms')
    expect((await runtime.request('/rooms/')).data[0]).toMatchObject({ computers: 0, course_ids: [] })

    const updated = await runtime.request('/rooms/1', {
      method: 'patch',
      data: JSON.stringify({ computers: 12, course_ids: [1] }),
    })
    expect(updated.data).toMatchObject({ computers: 12, course_ids: [1] })
    expect((await runtime.request('/rooms/1')).data).toMatchObject({ computers: 12, course_ids: [1] })
    expect((await runtime.request('/rooms/')).data[0]).toMatchObject({ computers: 12, course_ids: [1] })
  })
})
