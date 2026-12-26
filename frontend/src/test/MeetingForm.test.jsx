import { fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders } from './testUtils'
import { server } from './msw.setup'
import MeetingForm from '../features/roles/MeetingForm'

const ROLE_TYPES = [{ id: 1, name: 'Direção de turma', code: 'DT', is_system: true, is_archived: false }]
const BUILDINGS = [
  { id: 1, name: 'Sede', code: 'E1' },
  { id: 2, name: 'Polo', code: 'E2' },
]
const TEACHERS = [
  { id: 5, name: 'Ana Silva' },
  { id: 6, name: 'Rui Costa' },
  { id: 7, name: 'Inês Dias' },
]
const NO_IMPACT = {
  requires_confirmation: false,
  confirmation_fingerprint: null,
  affected_lessons: [],
  participant_teacher_ids: [5],
  message: 'Sem aulas afetadas: o horário publicado não muda.',
}
const LESSON_MATH = {
  lesson_id: 1,
  class_id: 10,
  class_name: '10.º A',
  subject_id: 2,
  subject_name: 'Matemática',
  date: '2026-02-02',
  timeslot_id: 1,
  duration_minutes: 60,
}
const LESSON_PORTUGUESE = {
  lesson_id: 2,
  class_id: 11,
  class_name: '10.º B',
  subject_id: 3,
  subject_name: 'Português',
  date: '2026-02-02',
  timeslot_id: 1,
  duration_minutes: 60,
}
const LESSON_HISTORY = { ...LESSON_PORTUGUESE, lesson_id: 3, subject_name: 'História' }
const GROUP_LESSON = {
  group_id: 9,
  group_name: 'Nível secreto',
  class_names: ['10.º A', '10.º B'],
  teacher_name: 'Ana Silva',
  date: '2026-02-02',
  start_time: '10:00:00',
  end_time: '11:00:00',
}

function setupApi({ previewResponses = [NO_IMPACT], writes = [], writeResponse } = {}) {
  const previews = []
  const writeCalls = []
  const queue = [...previewResponses]
  server.use(
    http.post('*/api/v1/meetings/preview', async ({ request }) => {
      const body = await request.json()
      previews.push(body)
      const next = queue.length > 1 ? queue.shift() : queue[0]
      if (typeof next === 'function') return next(body)
      return HttpResponse.json(next ?? NO_IMPACT)
    }),
    http.post('*/api/v1/meetings', async ({ request }) => {
      const body = await request.json()
      writeCalls.push(body)
      const result = writes.shift() ?? writeResponse
      if (typeof result === 'function') return result(body)
      if (result instanceof Response) return result
      return HttpResponse.json(
        result ?? { id: 31, organization_id: 1, ...body, start_time: `${body.start_time}:00`, end_time: `${body.end_time}:00` },
        { status: result?.status ? 201 : 201 },
      )
    }),
    http.patch('*/api/v1/meetings/:meetingId', async ({ request, params }) => {
      const body = await request.json()
      writeCalls.push({ meetingId: Number(params.meetingId), ...body })
      const result = writes.shift() ?? writeResponse
      if (typeof result === 'function') return result(body)
      if (result instanceof Response) return result
      return HttpResponse.json({ id: Number(params.meetingId), ...body })
    }),
  )
  return { previews, writeCalls }
}

function renderForm(props = {}) {
  return renderWithProviders(
    <MeetingForm roleTypes={ROLE_TYPES} buildings={BUILDINGS} teachers={TEACHERS} {...props} />,
  )
}

function fillBasicForm() {
  fireEvent.change(screen.getByLabelText('Título'), { target: { value: 'Conselho de turma' } })
  fireEvent.change(screen.getByLabelText('Data'), { target: { value: '02/02/2026' } })
  fireEvent.change(screen.getByLabelText('Hora de início'), { target: { value: '10:00' } })
  fireEvent.change(screen.getByLabelText('Hora de fim'), { target: { value: '11:00' } })
}

const staleConflict = () => HttpResponse.json(
  { detail: { code: 'MEETING_STALE', message: 'As aulas afetadas mudaram.' } },
  { status: 409 },
)

describe('meeting form', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 1 })
  })

  it('shows both affected lessons and only writes after confirmation with the fingerprint', async () => {
    const { previews, writeCalls } = setupApi({
      previewResponses: [{
        requires_confirmation: true,
        confirmation_fingerprint: 'fp-1',
        affected_lessons: [LESSON_MATH, LESSON_PORTUGUESE],
        participant_teacher_ids: [5],
        message: '2 aula(s) serão retiradas do horário ativo. As aulas já dadas e os registos existentes são preservados.',
      }],
    })
    renderForm()

    fillBasicForm()
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))

    await waitFor(() => expect(previews).toHaveLength(1))
    expect(previews[0]).toMatchObject({
      operation: 'create',
      meeting_id: null,
      title: 'Conselho de turma',
      date: '2026-02-02',
      start_time: '10:00',
      end_time: '11:00',
      building_id: null,
      role_type_id: null,
      participant_mode: 'LISTED',
      teacher_ids: [],
    })
    expect(await screen.findByText('Matemática')).toBeInTheDocument()
    expect(screen.getByText('Português')).toBeInTheDocument()
    expect(writeCalls).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: 'Confirmar e guardar' }))

    await waitFor(() => expect(writeCalls).toHaveLength(1))
    expect(writeCalls[0]).toMatchObject({
      title: 'Conselho de turma',
      date: '2026-02-02',
      start_time: '10:00',
      end_time: '11:00',
      participant_mode: 'LISTED',
      teacher_ids: [],
      confirmation_fingerprint: 'fp-1',
    })
  })

  it('opens the confirmation with only group lessons and submits after confirming', async () => {
    const { previews, writeCalls } = setupApi({
      previewResponses: [{
        requires_confirmation: false,
        confirmation_fingerprint: null,
        affected_lessons: [],
        affected_group_lessons: [GROUP_LESSON],
        participant_teacher_ids: [5],
        message: 'A reunião coincide com 1 aula(s) de grupo, que continuam no horário.',
      }],
    })
    renderForm()

    fillBasicForm()
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))

    await waitFor(() => expect(previews).toHaveLength(1))
    expect(await screen.findByText('Aulas de grupo à mesma hora')).toBeInTheDocument()
    expect(
      screen.getByText('Nível secreto · 10.º A, 10.º B · 02/02/2026 · 10:00–11:00'),
    ).toBeInTheDocument()
    expect(writeCalls).toHaveLength(0)

    fireEvent.click(screen.getByRole('button', { name: 'Confirmar e guardar' }))

    await waitFor(() => expect(writeCalls).toHaveLength(1))
    expect(writeCalls[0]).toMatchObject({
      title: 'Conselho de turma',
      date: '2026-02-02',
      start_time: '10:00',
      end_time: '11:00',
      participant_mode: 'LISTED',
      teacher_ids: [],
      confirmation_fingerprint: null,
    })
  })

  it('asks again with the new preview after a stale write and writes nothing more by itself', async () => {
    const { previews, writeCalls } = setupApi({
      previewResponses: [
        {
          requires_confirmation: true,
          confirmation_fingerprint: 'fp-1',
          affected_lessons: [LESSON_MATH],
          participant_teacher_ids: [5],
          message: '1 aula(s) serão retiradas do horário ativo.',
        },
        {
          requires_confirmation: true,
          confirmation_fingerprint: 'fp-2',
          affected_lessons: [LESSON_HISTORY],
          participant_teacher_ids: [5],
          message: '1 aula(s) serão retiradas do horário ativo.',
        },
      ],
      writes: [staleConflict],
    })
    renderForm()

    fillBasicForm()
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))
    await screen.findByText('Matemática')
    fireEvent.click(screen.getByRole('button', { name: 'Confirmar e guardar' }))

    await waitFor(() => expect(writeCalls).toHaveLength(1))
    await waitFor(() => expect(previews).toHaveLength(2))
    expect(await screen.findByText('História')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirmar e guardar' })).toBeEnabled()
    expect(writeCalls).toHaveLength(1)

    fireEvent.click(screen.getByRole('button', { name: 'Confirmar e guardar' }))
    await waitFor(() => expect(writeCalls).toHaveLength(2))
    expect(writeCalls[1].confirmation_fingerprint).toBe('fp-2')
  })

  it('sends an empty teacher list when everyone attends', async () => {
    const { previews, writeCalls } = setupApi()
    renderForm()

    fillBasicForm()
    fireEvent.change(screen.getByLabelText('Participantes'), { target: { value: 'ALL' } })
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))

    await waitFor(() => expect(writeCalls).toHaveLength(1))
    expect(previews[0]).toMatchObject({ participant_mode: 'ALL', teacher_ids: [] })
    expect(writeCalls[0]).toMatchObject({ participant_mode: 'ALL', teacher_ids: [], confirmation_fingerprint: null })
  })

  it('sends the excluded teachers when everyone but a few attend', async () => {
    const { previews, writeCalls } = setupApi()
    renderForm()

    fillBasicForm()
    fireEvent.change(screen.getByLabelText('Participantes'), { target: { value: 'ALL_EXCEPT' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Ana Silva' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Inês Dias' }))
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))

    await waitFor(() => expect(writeCalls).toHaveLength(1))
    expect(previews[0]).toMatchObject({ participant_mode: 'ALL_EXCEPT', teacher_ids: [5, 7] })
    expect(writeCalls[0]).toMatchObject({ participant_mode: 'ALL_EXCEPT', teacher_ids: [5, 7] })
  })

  it('hides the building field when the school has a single building', () => {
    renderForm({ buildings: [BUILDINGS[0]] })
    expect(screen.queryByLabelText('Edifício')).not.toBeInTheDocument()

    renderForm()
    expect(screen.getByLabelText('Edifício')).toBeInTheDocument()
  })

  it('disables the two time fields while a preview or write runs', async () => {
    let resolvePreview
    let resolveWrite
    const { previews, writeCalls } = setupApi({
      previewResponses: [
        () => new Promise((resolve) => { resolvePreview = resolve }),
      ],
      writeResponse: () => new Promise((resolve) => { resolveWrite = resolve }),
    })
    renderForm()
    fillBasicForm()

    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))
    await waitFor(() => expect(previews).toHaveLength(1))
    expect(screen.getByLabelText('Hora de início')).toBeDisabled()
    expect(screen.getByLabelText('Hora de fim')).toBeDisabled()

    resolvePreview(HttpResponse.json(NO_IMPACT))
    await waitFor(() => expect(writeCalls).toHaveLength(1))
    expect(screen.getByLabelText('Hora de início')).toBeDisabled()
    expect(screen.getByLabelText('Hora de fim')).toBeDisabled()

    resolveWrite(HttpResponse.json({ id: 31, title: 'Conselho de turma' }))
    await waitFor(() => expect(screen.getByLabelText('Hora de início')).toBeEnabled())
    expect(screen.getByLabelText('Hora de fim')).toBeEnabled()
  })

  it('resets its submit lock when the organization changes during a preview', async () => {
    let resolvePreview
    const { previews } = setupApi({
      previewResponses: [
        () => new Promise((resolve) => { resolvePreview = resolve }),
        NO_IMPACT,
      ],
    })
    const view = renderForm()
    fillBasicForm()

    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))
    await waitFor(() => expect(previews).toHaveLength(1))

    setClerkState({ orgId: 2 })
    view.rerender(
      <MeetingForm roleTypes={ROLE_TYPES} buildings={BUILDINGS} teachers={TEACHERS} />,
    )
    resolvePreview(HttpResponse.json(NO_IMPACT))

    await waitFor(() => expect(screen.getByRole('button', { name: 'Pré-visualizar e guardar' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Pré-visualizar e guardar' }))
    await waitFor(() => expect(previews).toHaveLength(2))
  })
})
