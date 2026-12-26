import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithRouter } from './testUtils'
import { server } from './msw.setup'
import SchoolRules from '../pages/SchoolRules'

const rule = (over) => ({
  id: 1,
  kind: 'UNAVAILABLE',
  strength: 'HARD',
  status: 'ACTIVE',
  effective_status: 'ACTIVE',
  state: 'IN_FORCE',
  starts_on: '2030-09-09',
  ends_on: '2030-09-18',
  weekdays: [],
  dates: [],
  repeat_weeks: 1,
  repeat_anchor: null,
  start_time: null,
  end_time: null,
  params: {},
  targets: [{ kind: 'teacher', id: 1, role: 'INCLUDE', name: 'Ana Silva', archived: false }],
  target_count: 1,
  sentence: 'Regra em vigor',
  created_by_name: 'Maria Direção',
  created_at: '2026-12-22T13:00:00Z',
  ...over,
})

const RULES = [
  rule(),
  rule({ id: 2, sentence: 'Regra acabada', state: 'ENDED' }),
  rule({ id: 3, sentence: 'Regra por confirmar', status: 'TO_CONFIRM', effective_status: 'TO_CONFIRM', kind: 'NO_LESSONS' }),
  rule({ id: 4, sentence: 'Regra sem destinatário', effective_status: 'TO_CONFIRM', targets: [], target_count: 1 }),
]

function setupApi({ rules = RULES, fail = false } = {}) {
  const writes = []
  server.use(
    http.get('*/api/v1/school-rules', () => (fail ? HttpResponse.json({}, { status: 500 }) : HttpResponse.json(rules))),
    http.get('*/api/v1/teachers/', () => HttpResponse.json([{ id: 1, name: 'Ana Silva' }, { id: 2, name: 'Só Direção' }])),
    http.get('*/api/v1/members', () => HttpResponse.json({ items: [
      { id: 11, teacher_id: 1, capabilities: ['teacher'] },
      { id: 12, teacher_id: 2, capabilities: ['admin'] },
    ] })),
    http.get('*/api/v1/classes/', () => HttpResponse.json([])),
    http.get('*/api/v1/subjects/', () => HttpResponse.json([])),
    http.get('*/api/v1/courses/', () => HttpResponse.json([])),
    http.get('*/api/v1/rooms/', () => HttpResponse.json([])),
    http.get('*/api/v1/buildings/', () => HttpResponse.json([])),
    http.post('*/api/v1/school-rules/preview', () => HttpResponse.json({ sentence: 'x', affected_lessons: 0, conflicts: [] })),
    http.patch('*/api/v1/school-rules/:id/status', async ({ request, params }) => {
      writes.push({ id: Number(params.id), ...(await request.json()) })
      return HttpResponse.json(rule())
    }),
    http.post('*/api/v1/school-rules', async ({ request }) => {
      writes.push({ created: await request.json() })
      return HttpResponse.json(rule(), { status: 201 })
    }),
    http.delete('*/api/v1/school-rules/:id', ({ params }) => {
      writes.push({ removed: Number(params.id) })
      return HttpResponse.json({ ok: true })
    }),
  )
  return writes
}

const rows = () => within(screen.getByRole('list', { name: 'Lista de regras' })).getAllByRole('listitem')

beforeEach(() => {
  resetClerkState()
  setClerkState({ organization: { id: 'org_1' } })
})

describe('SchoolRules page', () => {
  it('keeps ended rules in the history and puts rules to confirm first with a notice', async () => {
    setupApi()
    renderWithRouter(<SchoolRules />)
    await screen.findByText('Regra em vigor')
    expect(screen.queryByText('Regra acabada')).not.toBeInTheDocument()
    expect(screen.getByText('Há 2 regras por confirmar. Não se aplicam até as confirmar.')).toBeInTheDocument()
    const items = rows()
    expect(items[0]).toHaveTextContent('Regra por confirmar')
    expect(items[1]).toHaveTextContent('Regra sem destinatário')
    expect(items[1]).toHaveTextContent('Esta regra perdeu um destinatário. Edite-a ou desligue-a.')
    expect(within(items[1]).getByRole('button', { name: /^Editar/ })).toBeInTheDocument()
    expect(within(items[1]).getByRole('button', { name: /^Desligar/ })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: 'Histórico' }))
    expect(screen.getByText('Regra acabada')).toBeInTheDocument()
    expect(screen.queryByText('Regra em vigor')).not.toBeInTheDocument()
  })

  it('filters by text and kind', async () => {
    setupApi()
    renderWithRouter(<SchoolRules />)
    await screen.findByText('Regra em vigor')
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: 'vigor' } })
    expect(rows()).toHaveLength(1)
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: '' } })
    fireEvent.change(screen.getByLabelText('Tipo'), { target: { value: 'NO_LESSONS' } })
    expect(rows()).toHaveLength(1)
    expect(screen.getByText('Regra por confirmar')).toBeInTheDocument()
  })

  it('filters the new room kinds and finds them by room or subject name', async () => {
    setupApi({ rules: [
      rule({
        id: 1,
        kind: 'ROOM_REQUIRED',
        sentence: 'As aulas de Matemática são só na sala Sala 1 em todos os dias',
        target_count: 2,
        targets: [
          { kind: 'room', id: 40, role: 'INCLUDE', name: 'Sala 1', archived: false },
          { kind: 'subject', id: 20, role: 'INCLUDE', name: 'Matemática', archived: false },
        ],
      }),
      rule({
        id: 2,
        kind: 'ROOM_RESERVED',
        sentence: 'A sala Sala 2 está reservada para as aulas na turma 10.º A em todos os dias',
        target_count: 2,
        targets: [
          { kind: 'room', id: 41, role: 'INCLUDE', name: 'Sala 2', archived: false },
          { kind: 'class', id: 10, role: 'INCLUDE', name: '10.º A', archived: false },
        ],
      }),
    ] })
    renderWithRouter(<SchoolRules />)
    await screen.findByText(/As aulas de Matemática/)
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: 'Sala 2' } })
    expect(rows()).toHaveLength(1)
    expect(screen.getByText(/A sala Sala 2 está reservada/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: 'Matemática' } })
    expect(rows()).toHaveLength(1)
    expect(screen.getByText(/As aulas de Matemática/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: '' } })
    fireEvent.change(screen.getByLabelText('Tipo'), { target: { value: 'ROOM_REQUIRED' } })
    expect(rows()).toHaveLength(1)
    expect(screen.getByText(/As aulas de Matemática/)).toBeInTheDocument()
  })

  it('turns a rule off', async () => {
    const writes = setupApi()
    renderWithRouter(<SchoolRules />)
    fireEvent.click(await screen.findByRole('button', { name: 'Desligar: Regra em vigor' }))
    await waitFor(() => expect(writes).toEqual([{ id: 1, status: 'OFF' }]))
  })

  it('copies a rule into a new one with the same data and no id', async () => {
    const writes = setupApi()
    renderWithRouter(<SchoolRules />)
    fireEvent.click(await screen.findByRole('button', { name: 'Copiar: Regra em vigor' }))
    expect(await screen.findByLabelText('Desde')).toHaveValue('09/09/2030')
    await screen.findByRole('checkbox', { name: 'Ana Silva' })
    fireEvent.click(screen.getByRole('button', { name: 'Criar regra' }))
    await waitFor(() => expect(writes).toHaveLength(1))
    expect(writes[0].created).toEqual({
      kind: 'UNAVAILABLE',
      status: 'ACTIVE',
      starts_on: '2030-09-09',
      ends_on: '2030-09-18',
      weekdays: [],
      dates: [],
      repeat_weeks: 1,
      repeat_anchor: null,
      start_time: null,
      end_time: null,
      params: {},
      targets: [{ kind: 'teacher', id: 1, role: 'INCLUDE' }],
    })
  })

  it('names the current tab and shows the time state only where it makes sense', async () => {
    setupApi({ rules: [rule(), rule({ id: 2, sentence: 'Regra desligada', status: 'OFF', effective_status: 'OFF' })] })
    renderWithRouter(<SchoolRules />)
    await screen.findByText('Regra em vigor')
    expect(screen.getByRole('tab', { name: 'Atuais' })).toHaveAttribute('aria-selected', 'true')
    expect(rows()[0]).toHaveTextContent('Em vigor')
    expect(within(rows()[1]).queryByText('Em vigor')).not.toBeInTheDocument()
  })

  it('removes a rule only after confirmation, in a named dialog', async () => {
    const writes = setupApi({ rules: [rule()] })
    renderWithRouter(<SchoolRules />)
    fireEvent.click(await screen.findByRole('button', { name: 'Remover: Regra em vigor' }))
    expect(writes).toEqual([])
    const dialog = await screen.findByRole('dialog', { name: 'Remover regra' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))
    await waitFor(() => expect(writes).toEqual([{ removed: 1 }]))
  })

  it('gives the editor dialog an accessible name', async () => {
    setupApi()
    renderWithRouter(<SchoolRules />)
    fireEvent.click(await screen.findByRole('button', { name: 'Nova regra' }))
    expect(await screen.findByRole('dialog', { name: 'Nova regra' })).toBeInTheDocument()
  })

  it('does not offer people who no longer teach', async () => {
    setupApi()
    renderWithRouter(<SchoolRules />)
    fireEvent.click(await screen.findByRole('button', { name: 'Nova regra' }))
    fireEvent.change(await screen.findByLabelText('Tipo de regra'), { target: { value: 'UNAVAILABLE' } })
    await screen.findByRole('checkbox', { name: 'Ana Silva' })
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'Só Direção' })).not.toBeInTheDocument())
  })

  it('says in the empty state what rules are for', async () => {
    setupApi({ rules: [] })
    renderWithRouter(<SchoolRules />)
    expect(await screen.findByText('Crie uma regra para pausas, limites ou exceções do horário.')).toBeInTheDocument()
  })

  it('labels both stacked tablists distinctly for assistive tech', async () => {
    setupApi()
    renderWithRouter(<SchoolRules />)
    await screen.findByText('Regra em vigor')
    expect(screen.getByRole('tablist', { name: 'Tipo de regras' })).toBeInTheDocument()
    expect(screen.getByRole('tablist', { name: 'Estado das regras' })).toBeInTheDocument()
  })

  it('keeps the delete confirmation open when removal fails', async () => {
    setupApi({ rules: [rule()] })
    server.use(http.delete('*/api/v1/school-rules/:id', () => HttpResponse.json({ detail: 'Falha' }, { status: 500 })))
    renderWithRouter(<SchoolRules />)

    fireEvent.click(await screen.findByRole('button', { name: 'Remover: Regra em vigor' }))
    const dialog = await screen.findByRole('dialog', { name: 'Remover regra' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))

    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Remover regra' })).toBeInTheDocument())
  })

  it('shows the error state with a retry', async () => {
    setupApi({ fail: true })
    renderWithRouter(<SchoolRules />)
    expect(await screen.findByRole('button', { name: 'Tentar novamente' })).toBeInTheDocument()
  })
})
