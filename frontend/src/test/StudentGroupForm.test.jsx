import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders } from './testUtils'
import { server } from './msw.setup'
import StudentGroupForm from '../features/studentGroups/StudentGroupForm'
import { emptyForm } from '../features/studentGroups/groupModel'

const LISTS = {
  teachers: { data: [{ id: 1, name: 'Ana Silva' }, { id: 2, name: 'Rui Costa' }] },
  rooms: { data: [{ id: 30, name: 'Sala 1', capacity: 20 }] },
  subjects: { data: [{ id: 20, name: 'Inglês' }] },
  classes: { data: [{ id: 10, name: '10.º A' }, { id: 11, name: '10.º B' }] },
}

const impossible = (teacherId, name) => ({
  detail: {
    code: 'group_impossible',
    context: { teachers: [{ id: teacherId, name, classes: [{ id: 10, name: '10.º A' }, { id: 11, name: '10.º B' }] }] },
  },
})

function setupApi(responses = []) {
  const writes = []
  server.use(http.post('*/api/v1/student-groups', async ({ request }) => {
    writes.push(await request.json())
    const refusal = responses.shift()
    return refusal
      ? HttpResponse.json(refusal, { status: 409 })
      : HttpResponse.json({ id: 1 }, { status: 201 })
  }))
  return writes
}

const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const check = (name) => fireEvent.click(screen.getByRole('checkbox', { name }))
const save = () => fireEvent.click(screen.getByRole('button', { name: 'Criar grupo' }))

function renderForm(props = {}) {
  const onSaved = vi.fn()
  renderWithProviders(<StudentGroupForm {...LISTS} onSaved={onSaved} onCancel={() => {}} {...props} />)
  return onSaved
}

function fill() {
  type('Nome do grupo', 'Alemão')
  type('Professor', '1')
  type('Sala', '30')
  type('Disciplina ligada', '20')
  type('Horas por semana', '1')
  type('Minutos', '30')
  check('10.º A')
  check('10.º B')
  type('Alunos de 10.º A', '5')
  type('Alunos de 10.º B', '7')
}

const BODY = {
  name: 'Alemão',
  teacher_id: 1,
  room_id: 30,
  subject_id: 20,
  weekly_minutes: 90,
  lessons_per_day: 1,
  starts_on: null,
  ends_on: null,
  classes: [{ class_id: 10, student_count: 5, linked: true }, { class_id: 11, student_count: 7, linked: true }],
}

beforeEach(() => {
  resetClerkState()
  setClerkState({ organization: { id: 'org_1' } })
})

describe('StudentGroupForm', () => {
  it('sends the group and shows the total against the room', async () => {
    const writes = setupApi()
    const onSaved = renderForm()
    fill()
    expect(screen.getByText('12 alunos no grupo. A sala tem 20 lugares.')).toBeInTheDocument()
    save()
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(null))
    expect(writes).toEqual([BODY])
  })

  it('sends no linked class without a subject', async () => {
    const writes = setupApi()
    renderForm()
    fill()
    type('Disciplina ligada', '')
    expect(screen.queryByRole('checkbox', { name: /mesma hora/ })).not.toBeInTheDocument()
    save()
    await waitFor(() => expect(writes).toHaveLength(1))
    expect(writes[0].subject_id).toBeNull()
    expect(writes[0].classes.map((row) => row.linked)).toEqual([false, false])
  })

  it('says what is missing and saves nothing', () => {
    const writes = setupApi()
    renderForm()
    save()
    expect(screen.getByText('Escreva o nome do grupo.')).toBeInTheDocument()
    expect(screen.getByText('Escolha o professor.')).toBeInTheDocument()
    expect(screen.getByText('Escolha a sala.')).toBeInTheDocument()
    expect(screen.getByText('Escolha pelo menos uma turma.')).toBeInTheDocument()
    expect(screen.getByText(/Indique um tempo por semana/)).toBeInTheDocument()
    expect(screen.getByLabelText('Nome do grupo')).toHaveAccessibleDescription('Escreva o nome do grupo.')
    expect(screen.getByLabelText('Nome do grupo')).toHaveFocus()
    expect(writes).toHaveLength(0)
  })

  it('shows a small room next to the room', async () => {
    setupApi([{ detail: { code: 'group_room_too_small', context: { room_capacity: 20, student_total: 22 } } }])
    renderForm()
    fill()
    save()
    await waitFor(() => expect(screen.getByLabelText('Sala')).toHaveAccessibleDescription(
      'A sala tem 20 lugares e o grupo tem 22 alunos.',
    ))
  })

  it('takes a class out of the link and keeps the rest', async () => {
    const writes = setupApi([impossible(2, 'Rui Costa')])
    renderForm()
    fill()
    save()
    const panel = await screen.findByRole('alert', { name: 'Grupo impossível' })
    expect(panel).toHaveTextContent('Rui Costa')
    expect(panel).toHaveTextContent('10.º A e 10.º B')
    fireEvent.click(within(panel).getByRole('button', { name: 'Tirar da ligação: 10.º A' }))
    expect(screen.getByRole('checkbox', { name: '10.º A tem a disciplina à mesma hora' })).not.toBeChecked()
    expect(screen.getByLabelText('Nome do grupo')).toHaveValue('Alemão')
    expect(writes).toHaveLength(1)
    save()
    await waitFor(() => expect(writes).toHaveLength(2))
    expect(writes[1]).toEqual({ ...BODY, classes: [{ ...BODY.classes[0], linked: false }, BODY.classes[1]] })
  })

  it('moves a class to another group and opens it after saving', async () => {
    const writes = setupApi([impossible(2, 'Rui Costa')])
    const onSaved = renderForm()
    fill()
    save()
    fireEvent.click(await screen.findByRole('button', { name: 'Criar outro grupo: 10.º B' }))
    expect(screen.queryByLabelText('Alunos de 10.º B')).not.toBeInTheDocument()
    expect(screen.getByText('Depois de guardar, abre-se outro grupo com: 10.º B.')).toBeInTheDocument()
    save()
    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    expect(writes[1].classes).toEqual([BODY.classes[0]])
    expect(onSaved).toHaveBeenCalledWith({
      ...emptyForm(),
      teacherId: '1',
      roomId: '30',
      subjectId: '20',
      hours: '1',
      minutes: '30',
      classes: [{ classId: 11, count: '7', linked: true }],
    })
  })

  it('offers only to leave the link when the teacher of the group teaches the classes', async () => {
    setupApi([impossible(1, 'Ana Silva')])
    renderForm()
    fill()
    save()
    const panel = await screen.findByRole('alert', { name: 'Grupo impossível' })
    expect(panel).toHaveTextContent('Ana Silva é o professor deste grupo')
    expect(within(panel).queryByRole('button', { name: /Criar outro grupo/ })).not.toBeInTheDocument()
  })
})
