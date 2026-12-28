import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LessonHistory from '../components/schedules/LessonHistory'
import { formatDateTime } from '../utils/formatUtils'
import { renderWithProviders } from './testUtils'

const mocks = vi.hoisted(() => ({
  result: null,
  enabledCalls: [],
  undo: vi.fn(),
  undoPending: false,
}))

vi.mock('../features/scheduling/data', () => ({
  useLessonEdits: (enabled) => {
    mocks.enabledCalls.push(enabled)
    return mocks.result
  },
  useUndoLessonEdit: () => ({ mutateAsync: mocks.undo, isPending: mocks.undoPending }),
}))

const lesson = (overrides = {}) => ({
  lesson_id: 11,
  starts_at: '2027-03-09T08:30:00+00:00',
  date: '2027-03-09',
  start_time: '08:30:00',
  end_time: '09:30:00',
  room_id: 4,
  room_name: 'Sala 1',
  subject_name: 'Matemática',
  teacher_name: 'Ana Silva',
  class_ids: [5],
  class_names: ['Turma A'],
  credit_minutes: 60,
  recovers_debt: false,
  ...overrides,
})

const moved = lesson({
  starts_at: '2027-03-10T10:30:00+00:00',
  date: '2027-03-10',
  start_time: '10:30:00',
  end_time: '11:30:00',
  room_id: 5,
  room_name: 'Sala 2',
})

const changedAt = '2027-03-08T12:00:00+00:00'
const byLine = `por Ana Silva, ${formatDateTime(changedAt)}`

const edit = (overrides = {}) => ({
  id: 1,
  action: 'MOVE',
  undoes: null,
  changed_at: changedAt,
  changed_by: 'Ana Silva',
  before: lesson(),
  after: moved,
  can_undo: false,
  ...overrides,
})

const loaded = (data) => ({
  data,
  isLoading: false,
  isError: false,
  error: null,
  refetch: vi.fn(),
})

const openSection = () => {
  fireEvent.click(screen.getByText('Mudanças feitas à mão'))
}

describe('LessonHistory', () => {
  beforeEach(() => {
    mocks.enabledCalls = []
    mocks.result = loaded([
      edit({ id: 4, action: 'MOVE' }),
      edit({
        id: 3,
        action: 'MOVE',
        before: lesson(),
        after: lesson({ room_id: 5, room_name: 'Sala 2' }),
      }),
      edit({ id: 2, action: 'CREATE', before: null, after: moved }),
      edit({ id: 1, action: 'REMOVE', before: lesson(), after: null, can_undo: true }),
    ])
    mocks.undo.mockReset()
    mocks.undoPending = false
  })

  it('is closed at first, loads only when opened and writes the four sentences', () => {
    const { container } = renderWithProviders(<LessonHistory />)

    const details = container.querySelector('details')
    expect(details).not.toHaveAttribute('open')
    expect(screen.getByText('Mudanças feitas à mão').tagName).toBe('SUMMARY')
    expect(mocks.enabledCalls.every((enabled) => enabled === false)).toBe(true)
    expect(screen.queryByText(/passou de/)).not.toBeInTheDocument()

    openSection()

    expect(details).toHaveAttribute('open')
    expect(mocks.enabledCalls.at(-1)).toBe(true)
    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(4)
    expect(rows[0]).toHaveTextContent('Matemática de Turma A passou de terça, 9 de março, 08:30 para quarta, 10 de março, 10:30')
    expect(rows[1]).toHaveTextContent('Matemática de Turma A mudou da Sala 1 para a Sala 2')
    expect(rows[2]).toHaveTextContent('Matemática de Turma A criada em quarta, 10 de março, 10:30')
    expect(rows[3]).toHaveTextContent('Matemática de Turma A removida de terça, 9 de março, 08:30')
    rows.forEach((row) => expect(row).toHaveTextContent(byLine))
  })

  it('starts an undone move with Mudança desfeita and shows five rows at a time', () => {
    const rows = Array.from({ length: 7 }, (_, index) => edit({
      id: 20 - index,
      action: index === 0 ? 'MOVE' : 'REMOVE',
      undoes: index === 0 ? 9 : null,
      before: index === 0 ? moved : lesson(),
      after: index === 0 ? lesson() : null,
    }))
    mocks.result = loaded(rows)
    renderWithProviders(<LessonHistory />)
    openSection()

    expect(screen.getAllByRole('listitem')).toHaveLength(5)
    expect(screen.getAllByRole('listitem')[0]).toHaveTextContent(
      'Mudança desfeita: Matemática de Turma A voltou a terça, 9 de março, 08:30',
    )

    fireEvent.click(screen.getByRole('button', { name: 'Mostrar mais' }))
    expect(screen.getAllByRole('listitem')).toHaveLength(7)
    expect(screen.queryByRole('button', { name: 'Mostrar mais' })).not.toBeInTheDocument()
  })

  it('names what happened when an undo is itself undone', () => {
    mocks.result = loaded([
      edit({ id: 4, action: 'CREATE', undoes: 3, before: null, after: lesson() }),
      edit({ id: 3, action: 'REMOVE', undoes: 2, before: lesson(), after: null }),
      edit({ id: 2, action: 'CREATE', undoes: 1, before: null, after: lesson() }),
      edit({ id: 1, action: 'REMOVE', before: lesson(), after: null }),
    ])
    renderWithProviders(<LessonHistory />)
    openSection()

    expect(screen.getAllByRole('listitem').map((row) => row.textContent.split(':')[0])).toEqual([
      'Remoção desfeita',
      expect.stringMatching(/^Matemática de Turma A removida de terça/),
      'Remoção desfeita',
      expect.stringMatching(/^Matemática de Turma A removida de terça/),
    ])
  })

  it('says what each undo undid, with the hour of the lesson', () => {
    mocks.result = loaded([
      edit({
        id: 4,
        action: 'MOVE',
        undoes: 13,
        before: moved,
        after: lesson({ subject_name: 'Português 11', class_names: ['REST 11'] }),
      }),
      edit({
        id: 3,
        action: 'CREATE',
        undoes: 12,
        before: null,
        after: lesson({ subject_name: 'Português 11', class_names: ['REST 11'] }),
      }),
      edit({
        id: 2,
        action: 'REMOVE',
        undoes: 11,
        before: lesson({ subject_name: 'Português 11', class_names: ['REST 11'] }),
        after: null,
      }),
    ])
    renderWithProviders(<LessonHistory />)
    openSection()

    const rows = screen.getAllByRole('listitem')
    expect(rows[0]).toHaveTextContent(
      'Mudança desfeita: Português 11 de REST 11 voltou a terça, 9 de março, 08:30',
    )
    expect(rows[1]).toHaveTextContent(
      'Remoção desfeita: Português 11 de REST 11, terça, 9 de março, 08:30',
    )
    expect(rows[2]).toHaveTextContent(
      'Criação desfeita: Português 11 de REST 11, terça, 9 de março, 08:30',
    )
  })

  it('offers Desfazer only when allowed, names the subject and date, and undoes without asking', async () => {
    mocks.undo.mockResolvedValueOnce({ edit_id: 9, lesson: lesson(), notices: [] })
    mocks.result = loaded([
      edit({ id: 4, action: 'REMOVE', before: lesson(), after: null, can_undo: true }),
      edit({ id: 3, action: 'CREATE', before: null, after: lesson({ subject_name: 'Física' }), can_undo: false }),
    ])
    renderWithProviders(<LessonHistory />, { withToaster: true })
    openSection()

    const buttons = screen.getAllByRole('button', { name: /Desfazer/ })
    expect(buttons).toHaveLength(1)
    const undo = screen.getByRole('button', { name: /Desfazer Matemática.*9 de março/ })
    expect(undo).toBe(buttons[0])

    fireEvent.click(undo)

    await waitFor(() => expect(mocks.undo).toHaveBeenCalledWith(4))
    expect(mocks.undo.mock.calls[0]).toHaveLength(1)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText('Mudança desfeita.')).toBeInTheDocument()
    expect(screen.getByText('Mudanças feitas à mão')).toHaveFocus()
  })

  it('keeps the reason in the section when the server refuses to undo', async () => {
    mocks.undo.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'lesson_edit_not_last',
            message: 'Só a última mudança de cada aula do horário atual pode ser desfeita.',
          },
        },
      },
    })
    mocks.result = loaded([edit({ id: 4, action: 'REMOVE', before: lesson(), after: null, can_undo: true })])
    const { container } = renderWithProviders(<LessonHistory />)
    openSection()

    fireEvent.click(screen.getByRole('button', { name: /Desfazer Matemática/ }))

    const banner = await within(container.querySelector('details')).findByRole('alert')
    expect(banner).toHaveTextContent('Só pode desfazer a última mudança de cada aula.')
  })

  it('says that the change could not be undone, with its reason', async () => {
    mocks.undo.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'lesson_edit_refused',
            message: 'The edit breaks: NO_HOURS_LEFT',
            context: { reasons: ['NO_HOURS_LEFT'] },
          },
        },
      },
    })
    mocks.result = loaded([
      edit({ id: 4, action: 'REMOVE', undoes: 3, before: lesson(), after: null, can_undo: true }),
    ])
    const { container } = renderWithProviders(<LessonHistory />)
    openSection()

    fireEvent.click(screen.getByRole('button', { name: /Desfazer Matemática/ }))

    const banner = await within(container.querySelector('details')).findByRole('alert')
    expect(banner).toHaveTextContent(
      'A mudança não pode ser desfeita: sem horas por dar. Nada foi mudado.',
    )
  })

  it('says when there are no changes yet', () => {
    mocks.result = loaded([])
    renderWithProviders(<LessonHistory />)
    openSection()

    expect(screen.getByText('Ainda não há mudanças feitas à mão.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Mostrar mais' })).not.toBeInTheDocument()
  })
})
