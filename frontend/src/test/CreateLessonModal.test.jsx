import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import CreateLessonModal from '../components/schedules/CreateLessonModal'
import { renderWithProviders } from './testUtils'

const mocks = vi.hoisted(() => ({
  offersResult: null,
  offersArgs: vi.fn(),
  refetch: vi.fn(),
  create: vi.fn(),
  createPending: false,
}))

vi.mock('../features/scheduling/data', () => ({
  useClassOffers: (args) => {
    mocks.offersArgs(args)
    return mocks.offersResult
  },
  useCreateLesson: () => ({ mutateAsync: mocks.create, isPending: mocks.createPending }),
}))

const offer = (overrides = {}) => ({
  assignment_id: 21,
  subject_id: 7,
  subject_name: 'Matemática',
  teacher_name: 'Ana Silva',
  class_names: ['10.º MKT'],
  missing_minutes: 120,
  credit_minutes: 60,
  room_id: 4,
  room_name: 'Sala A',
  reasons: [],
  notices: [],
  ...overrides,
})

const createdLesson = {
  lesson_id: 30,
  starts_at: '2027-03-08T10:30:00+00:00',
  date: '2027-03-08',
  start_time: '10:30:00',
  end_time: '11:30:00',
  room_id: 4,
  room_name: 'Sala A',
  subject_name: 'Matemática',
  teacher_name: 'Ana Silva',
  class_ids: [5],
  class_names: ['10.º MKT'],
  credit_minutes: 60,
  recovers_debt: false,
}

const loaded = (data) => ({
  data,
  isLoading: false,
  isError: false,
  error: null,
  refetch: mocks.refetch,
})

const first = offer()
const second = offer({
  assignment_id: 22,
  subject_id: 8,
  subject_name: 'Artes gráficas',
  teacher_name: 'Bruno Costa',
  room_id: 6,
  room_name: 'Sala B',
  missing_minutes: 90,
  credit_minutes: 50,
  notices: ['CLASS_GAP'],
  class_names: ['10.º MKT', '10.º MAS'],
})
const impossibleBusy = offer({
  assignment_id: 23,
  subject_id: 9,
  subject_name: 'Matemática',
  teacher_name: 'Carla Dias',
  room_id: null,
  room_name: null,
  credit_minutes: null,
  missing_minutes: 60,
  reasons: ['TEACHER_BUSY'],
})
const impossibleRoom = offer({
  assignment_id: 24,
  subject_id: 10,
  subject_name: 'Artes gráficas',
  teacher_name: 'Diogo Reis',
  room_id: null,
  room_name: null,
  credit_minutes: null,
  missing_minutes: 60,
  reasons: ['NO_ROOM'],
})

function renderModal(props = {}) {
  const onClose = props.onClose ?? vi.fn()
  const view = renderWithProviders(
    <CreateLessonModal
      classId={5}
      className="10.º MKT"
      date="2027-03-08"
      startTime="10:30"
      endTime="11:30"
      onClose={onClose}
      {...props}
    />,
    { withToaster: true },
  )
  return { ...view, onClose }
}

describe('CreateLessonModal', () => {
  beforeEach(() => {
    mocks.offersResult = loaded([first, second, impossibleBusy, impossibleRoom])
    mocks.offersArgs.mockReset()
    mocks.refetch.mockReset()
    mocks.create.mockReset()
    mocks.createPending = false
  })

  it('shows the class, weekday, day and hour below the title and offers the subjects without reasons', () => {
    renderModal()

    expect(mocks.offersArgs).toHaveBeenCalledWith({
      classId: 5,
      date: '2027-03-08',
      startTime: '10:30',
      endTime: '11:30',
    })
    expect(screen.getByRole('heading', { name: 'Criar aula' })).toBeInTheDocument()
    expect(screen.getByText('10.º MKT, segunda, 8 de março, 10:30')).toBeInTheDocument()

    const legend = screen.getByText('Disciplina')
    expect(legend).toHaveClass('visually-hidden')
    const group = screen.getByRole('group', { name: 'Disciplina' })
    const radios = within(group).getAllByRole('radio')
    expect(radios).toHaveLength(2)
    expect(radios[0]).toBeChecked()
    expect(radios[1]).not.toBeChecked()

    const mathRow = within(group).getByText('Matemática').closest('label')
    expect(within(mathRow).getByText('Matemática').tagName).toBe('STRONG')
    expect(mathRow).toHaveTextContent('Ana Silva, Sala A')
    expect(mathRow).toHaveTextContent('2 horas por dar')

    const artsRow = within(group).getByText('Artes gráficas').closest('label')
    expect(artsRow).toHaveTextContent('Bruno Costa, Sala B')
    expect(artsRow).toHaveTextContent('1,5 horas por dar')
    expect(artsRow).toHaveTextContent('Conta 50 minutos')
    expect(artsRow).toHaveTextContent('Com 10.º MAS')
    const notice = within(artsRow).getByText('Abre um tempo livre na turma')
    expect(notice.className).toMatch(/warning/)

    expect(screen.getByText(
      'Não podem agora: Matemática (professor ocupado), Artes gráficas (sem sala livre).',
    )).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Criar aula de Matemática' })).toHaveClass('btn-primary')
    expect(screen.getByRole('button', { name: 'Cancelar' })).toBeInTheDocument()
  })

  it('says one hour in the singular', () => {
    mocks.offersResult = loaded([offer({ missing_minutes: 60 })])
    renderModal()

    expect(screen.getByText('1 hora por dar')).toBeInTheDocument()
  })

  it('chooses another subject, sends the exact body, shows the toast and closes', async () => {
    mocks.create.mockResolvedValueOnce({ edit_id: 9, lesson: createdLesson, notices: [] })
    const { onClose } = renderModal()

    fireEvent.click(screen.getByRole('radio', { name: /Artes gráficas/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Criar aula de Artes gráficas' }))

    await waitFor(() => expect(mocks.create).toHaveBeenCalledWith({
      assignment_id: 22,
      date: '2027-03-08',
      start_time: '10:30',
      end_time: '11:30',
      room_id: 6,
    }))
    const host = document.querySelector('[data-rht-toaster]')
    expect(await within(host).findByText('Aula de Artes gráficas criada.')).toBeInTheDocument()
    expect(onClose).toHaveBeenCalled()
  })

  it('reports a created lesson to the page before closing', async () => {
    mocks.create.mockResolvedValueOnce({ edit_id: 9, lesson: createdLesson, notices: [] })
    const onCreated = vi.fn()
    const { onClose } = renderModal({ onCreated })

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula de Matemática' }))

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('does not report a created lesson when the user cancels', () => {
    const onCreated = vi.fn()
    const { onClose } = renderModal({ onCreated })

    fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))

    expect(onClose).toHaveBeenCalledTimes(1)
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('shows the reason and loads the offers again when the server refuses', async () => {
    mocks.create.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'lesson_edit_refused',
            message: 'A aula não pode ficar aí. Nada foi mudado.',
            context: { reasons: ['NO_HOURS_LEFT'] },
          },
        },
      },
    })
    const { onClose } = renderModal()

    fireEvent.click(screen.getByRole('button', { name: 'Criar aula de Matemática' }))

    expect(await screen.findByText('A aula não pode ficar aí: sem horas por dar. Nada foi mudado.')).toBeInTheDocument()
    expect(mocks.refetch).toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('shows only Fechar when no subject of the class can take the hour', () => {
    mocks.offersResult = loaded([impossibleBusy, impossibleRoom])
    const { onClose } = renderModal()

    expect(screen.getByText('Nenhuma disciplina desta turma pode ficar nesta hora.')).toBeInTheDocument()
    expect(screen.getByText(
      'Não podem agora: Matemática (professor ocupado), Artes gráficas (sem sala livre).',
    )).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancelar' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /criar aula de/i })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Fechar' }))
    expect(onClose).toHaveBeenCalled()
  })

  it('shows a list placeholder while loading, never the empty message', () => {
    mocks.offersResult = { data: undefined, isLoading: true, isError: false, error: null, refetch: mocks.refetch }
    renderModal()

    expect(screen.getByRole('status', { name: 'A carregar as disciplinas' })).toBeInTheDocument()
    expect(screen.queryByText('Nenhuma disciplina desta turma pode ficar nesta hora.')).not.toBeInTheDocument()
  })

  it('shows FailureState with a retry when the offers fail', () => {
    mocks.offersResult = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: { response: { status: 503 } },
      refetch: mocks.refetch,
    }
    renderModal()

    expect(screen.getByRole('alert')).toHaveTextContent('Não foi possível carregar as disciplinas')
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    expect(mocks.refetch).toHaveBeenCalled()
  })

  it.each([
    ['lesson_edit_unavailable', 'O horário publicado não pode ser mudado agora. Reveja a preparação do ano letivo.'],
    ['lesson_edit_no_schedule', 'Ainda não há um horário publicado para mudar.'],
    ['lesson_changed', 'Esta aula mudou entretanto. O horário foi atualizado.'],
  ])('shows the edit error message when the offers fail with %s', (code, message) => {
    mocks.offersResult = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: {
        response: { status: 409, data: { detail: { code, message: 'Conflito.' } } },
      },
      refetch: mocks.refetch,
    }
    renderModal()

    expect(screen.getByRole('alert')).toHaveTextContent(message)
    expect(screen.queryByText('Verifique a ligação e tente novamente.')).not.toBeInTheDocument()
  })

  it('keeps the connection text when the offers fail without a response', () => {
    mocks.offersResult = {
      data: undefined,
      isLoading: false,
      isError: true,
      error: { message: 'Network Error' },
      refetch: mocks.refetch,
    }
    renderModal()

    expect(screen.getByRole('alert')).toHaveTextContent('Verifique a ligação e tente novamente.')
  })
})
