import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithRouter } from './testUtils'
import { server } from './msw.setup'
import SchoolRules from '../pages/SchoolRules'
import { emptyForm, followUpForm } from '../features/studentGroups/groupModel'

const GROUP = {
  id: 5,
  name: 'Alemão',
  teacher: { id: 1, name: 'Ana Silva', archived: false },
  room: { id: 30, name: 'Sala 1', archived: true },
  subject: { id: 20, name: 'Inglês', archived: false },
  weekly_minutes: 90,
  lessons_per_day: 2,
  starts_on: '2030-09-09',
  ends_on: null,
  classes: [
    { id: 10, name: '10.º A', archived: false, student_count: 5, linked: true },
    { id: 11, name: '10.º B', archived: false, student_count: 1, linked: false },
  ],
  student_total: 6,
  needs_confirmation: true,
  confirmation_reasons: ['room_archived'],
}

function setupApi() {
  const removed = []
  server.use(
    http.get('*/api/v1/student-groups', () => HttpResponse.json([GROUP])),
    http.delete('*/api/v1/student-groups/:id', ({ params }) => {
      removed.push(Number(params.id))
      return new HttpResponse(null, { status: 204 })
    }),
    ...['school-rules', 'teachers/', 'classes/', 'subjects/', 'courses/', 'rooms/', 'buildings/']
      .map((path) => http.get(`*/api/v1/${path}`, () => HttpResponse.json([]))),
    http.get('*/api/v1/members', () => HttpResponse.json({ items: [] })),
  )
  return removed
}

beforeEach(() => {
  resetClerkState()
  setClerkState({ organization: { id: 'org_1' } })
})

describe('SchoolRules groups tab', () => {
  it('opens from the address, lists a group and removes it after confirmation', async () => {
    const removed = setupApi()
    renderWithRouter(<SchoolRules />, { initialEntries: ['/school-rules?tab=grupos'] })
    const list = await screen.findByRole('list', { name: 'Lista de grupos' })
    expect(screen.getByRole('tab', { name: 'Grupos' })).toHaveAttribute('aria-selected', 'true')
    for (const text of [
      'Alemão', 'Ana Silva', 'Sala 1', 'Inglês', '1 h 30 min por semana, em 2 aulas seguidas',
      '10.º A: 5 alunos', '10.º B: 1 aluno (fora da ligação)', 'Desde 09/09/2030', 'Por confirmar',
      'A sala foi arquivada. Edite o grupo e escolha outra sala.',
    ]) expect(list).toHaveTextContent(text)
    fireEvent.click(within(list).getByRole('button', { name: 'Remover: Alemão' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('As aulas publicadas não mudam até atualizar o horário.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))
    await waitFor(() => expect(removed).toEqual([5]))
  })

  it('switches between the two tabs', async () => {
    setupApi()
    renderWithRouter(<SchoolRules />)
    expect(screen.getByRole('button', { name: 'Nova regra' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'Grupos' }))
    expect(await screen.findByRole('button', { name: 'Novo grupo' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Nova regra' })).not.toBeInTheDocument()
  })
})

describe('followUpForm', () => {
  it('keeps the dates of the group for the classes set aside', () => {
    const form = { ...emptyForm(), name: 'Alemão', startsOn: '2030-09-09', endsOn: '2030-12-20' }

    expect(followUpForm(form, [])).toMatchObject({ name: '', startsOn: '2030-09-09', endsOn: '2030-12-20' })
  })
})
