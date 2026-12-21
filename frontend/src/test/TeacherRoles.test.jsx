import { fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders } from './testUtils'
import { server } from './msw.setup'
import TeacherRolesSection from '../features/roles/TeacherRolesSection'

const ROLE_TYPE = {
  id: 1,
  organization_id: 1,
  name: 'Direção de turma',
  code: 'DT',
  is_system: true,
  sort_order: 0,
  is_archived: false,
}

const TIMESLOTS = [
  { id: 11, day_of_week: 0, start_time: '08:00:00', end_time: '09:00:00' },
  { id: 12, day_of_week: 1, start_time: '10:00:00', end_time: '11:00:00' },
]

function setupApi({ roles = [], alternationStart = null, onWrite } = {}) {
  let stored = [...roles]
  server.use(
    http.get('*/api/v1/teachers/7/roles', () => HttpResponse.json(stored)),
    http.get('*/api/v1/role-types', () => HttpResponse.json([ROLE_TYPE])),
    http.get('*/api/v1/role-settings', () => HttpResponse.json({ role_weeks_per_year: 40, role_margin_percent: 50 })),
    http.get('*/api/v1/teachers/7/availability', () => HttpResponse.json({
      submitted: false,
      alternation_start: alternationStart,
      slots: [],
      lunch: [],
    })),
    http.get('*/api/v1/classes/', () => HttpResponse.json([{ id: 3, name: '10.º A', is_archived: false }])),
    http.get('*/api/v1/courses/', () => HttpResponse.json([{ id: 4, name: 'Informática', abbreviation: 'TIS' }])),
    http.get('*/api/v1/timeslots/', () => HttpResponse.json(TIMESLOTS)),
    http.post('*/api/v1/teachers/7/roles', async ({ request }) => {
      const body = await request.json()
      onWrite?.(body)
      const created = {
        id: 20 + stored.length,
        organization_id: 1,
        teacher_id: 7,
        role_type_id: body.role_type_id,
        role_type_name: ROLE_TYPE.name,
        role_type_code: ROLE_TYPE.code,
        annual_minutes: body.annual_minutes,
        protected: body.protected,
        class_id: body.class_id ?? null,
        course_id: body.course_id ?? null,
        source: 'manual',
        slots: (body.slots || []).map((slot, index) => ({
          id: 100 + index,
          organization_id: 1,
          teacher_role_id: 21,
          ...slot,
        })),
      }
      stored = [...stored, created]
      return HttpResponse.json(created, { status: 201 })
    }),
  )
}

function renderSection() {
  return renderWithProviders(<TeacherRolesSection teacherId={7} canEdit />)
}

function openRoleForm() {
  fireEvent.click(screen.getByRole('button', { name: 'Adicionar cargo' }))
}

async function fillRoleTypeAndHours(hours) {
  await screen.findByRole('option', { name: 'Direção de turma' })
  fireEvent.change(screen.getByLabelText('Tipo de cargo'), { target: { value: '1' } })
  fireEvent.change(screen.getByLabelText('Horas por ano'), { target: { value: String(hours) } })
}

describe('teacher roles section', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 1 })
    setupApi()
  })

  it('shows 80 hours per year as 2 hours per week and sends annual_minutes 4800', async () => {
    let written
    setupApi({ onWrite: (body) => { written = body } })
    renderSection()

    openRoleForm()
    await fillRoleTypeAndHours(80)
    fireEvent.click(screen.getByRole('button', { name: 'Guardar cargo' }))

    await waitFor(() => expect(written).toBeDefined())
    expect(written).toMatchObject({ role_type_id: 1, annual_minutes: 4800, protected: false, slots: [] })
    expect(await screen.findByText(/80 h por ano/)).toBeInTheDocument()
    expect(screen.getByText(/2 h por semana/)).toBeInTheDocument()
  })

  it('sends a protected role with its selected slots', async () => {
    let written
    setupApi({ onWrite: (body) => { written = body } })
    renderSection()

    openRoleForm()
    await fillRoleTypeAndHours(40)
    fireEvent.click(screen.getByLabelText('Protegido'))
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Segunda 08:00–09:00' }))
    fireEvent.click(screen.getByRole('button', { name: 'Guardar cargo' }))

    await waitFor(() => expect(written).toBeDefined())
    expect(written).toMatchObject({
      protected: true,
      slots: [{ timeslot_id: 11, week: 1 }],
    })
  })

  it('offers week 2 slots only when the teacher alternates between weeks', async () => {
    setupApi({ alternationStart: null })
    const { unmount } = renderSection()
    openRoleForm()
    fireEvent.click(screen.getByLabelText('Protegido'))

    expect(await screen.findByRole('checkbox', { name: 'Segunda 08:00–09:00' })).toBeInTheDocument()
    expect(screen.queryByText('Semana 2')).not.toBeInTheDocument()
    unmount()

    setupApi({ alternationStart: '2026-01-05' })
    renderSection()
    openRoleForm()
    fireEvent.click(screen.getByLabelText('Protegido'))

    expect(await screen.findByRole('checkbox', { name: 'Semana 2 · Segunda 08:00–09:00' })).toBeInTheDocument()
    expect(screen.getByText('Semana 2')).toBeInTheDocument()
  })

  it('shows the server message when a protected role is refused without a timeslot', async () => {
    setupApi()
    server.use(
      http.post('*/api/v1/teachers/7/roles', () => HttpResponse.json(
        { detail: { code: 'validation_error', message: 'Um cargo protegido tem de indicar pelo menos um horário.' } },
        { status: 422 },
      )),
    )
    renderSection()

    openRoleForm()
    await fillRoleTypeAndHours(40)
    fireEvent.click(screen.getByLabelText('Protegido'))
    fireEvent.click(screen.getByRole('button', { name: 'Guardar cargo' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Um cargo protegido tem de indicar pelo menos um horário.',
    )
  })
})
