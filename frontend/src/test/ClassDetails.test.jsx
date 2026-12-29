import { fireEvent, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { Route, Routes } from 'react-router-dom'
import ClassDetails from '../pages/ClassDetails'
import { renderWithRouter } from './testUtils'

const hooks = vi.hoisted(() => ({
  classDetails: vi.fn(),
  classSubjects: vi.fn(),
  updateClass: vi.fn(),
  updateProgress: vi.fn(),
  classAvailability: vi.fn(),
  rooms: vi.fn(),
  teachers: vi.fn(),
}))

vi.mock('../features/members/data', () => ({
  useTeachers: () => hooks.teachers(),
}))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: [] }),
  useClassBuildingDays: () => ({ data: [], isLoading: false }),
  useCreateClassBuildingDay: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteClassBuildingDay: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useClassDetails: (classId) => hooks.classDetails(classId),
  useClassSubjects: (classId) => hooks.classSubjects(classId),
  useUpdateCourseClass: () => hooks.updateClass(),
  useUpdateClassProgress: () => hooks.updateProgress(),
  useClassAvailability: () => hooks.classAvailability(),
  useRooms: () => hooks.rooms(),
  useTimeslots: () => ({ data: [], isLoading: false, error: null }),
  useSaveClassAvailability: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCopyClassAvailability: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useClasses: () => ({ data: [], isLoading: false, error: null }),
  useCourses: () => ({ data: [], isLoading: false, error: null }),
}))

const createMutationState = () => ({
  error: null,
  isError: false,
  isPending: false,
  mutate: vi.fn(),
  reset: vi.fn(),
})

const createClassData = ({ subjects } = {}) => ({
  name: '10.º A',
  size: 24,
  start_year: 2025,
  end_year: 2028,
  grade_level: 10,
  course: {
    name: 'Técnico de Informática',
    abbreviation: 'TIS',
  },
  subjects: subjects ?? [
    {
      id: 2,
      name: 'Zeta',
      room_type: { id: 1, name: 'Normal', is_normal: true },
      total_hours: 50,
      completed_hours: 25,
      overall_percentage: 50,
      modules: [
        { id: 22, code: 'M2', name: 'Módulo 2', hours_total: 25, hours_completed: 25, is_completed: true, order: 2 },
        { id: 21, code: 'M1', name: 'Módulo 1', hours_total: 25, hours_completed: 0, is_completed: false, order: 1 },
      ],
    },
    {
      id: 1,
      name: 'Algoritmos',
      room_type: { id: 2, name: 'Oficina', is_normal: false },
      total_hours: 10,
      completed_hours: 0,
      overall_percentage: 0,
      modules: [
        { id: 11, code: 'A1', name: 'Introdução', hours_total: 10, hours_completed: 0, is_completed: false, order: 1 },
      ],
    },
  ],
})

const renderClassDetails = () => renderWithRouter(
  <Routes>
    <Route path="/courses/:courseId/classes/:classId" element={<ClassDetails />} />
  </Routes>,
  { initialEntries: ['/courses/7/classes/11'] },
)

describe('ClassDetails composition', () => {
  beforeEach(() => {
    hooks.classDetails.mockReset().mockReturnValue({
      data: createClassData(),
      isLoading: false,
      error: null,
    })
    hooks.classSubjects.mockReset().mockReturnValue({
      data: {
        subjects: [
          { id: 1, subject_name: 'Algoritmos', teacher_id: null, teacher_name: null, modules: [{ id: 11, selected: true }, { id: 12, selected: false }] },
          { id: 2, subject_name: 'Zeta', teacher_id: 5, teacher_name: 'Ana Silva', modules: [{ id: 21, selected: true }] },
        ],
      },
    })
    hooks.updateClass.mockReset().mockReturnValue(createMutationState())
    hooks.updateProgress.mockReset().mockReturnValue(createMutationState())
    hooks.classAvailability.mockReset().mockReturnValue({ data: [], isLoading: false, error: null })
    hooks.rooms.mockReset().mockReturnValue({ data: [], isLoading: false, error: null })
    hooks.teachers.mockReset().mockReturnValue({
      data: [
        { id: 5, name: 'Ana Silva', is_active: true },
        { id: 6, name: 'Rui Costa', is_active: false },
        { id: 7, name: 'Inês Dias', is_active: true },
        { id: 8, name: 'Bruno Inativo', is_active: false },
      ],
    })
  })

  it('orders the page and keeps global progress inside the discipline section', () => {
    renderClassDetails()

    expect(screen.getByText('Oficina')).toBeInTheDocument()
    const header = screen.getByRole('heading', { name: '10.º A' }).closest('.card')
    const subjectsTitle = screen.getByText('Disciplinas & Professores')
    const progressTitle = screen.getByText('Progresso por Disciplina')
    const subjectsHeader = subjectsTitle.closest('.card-header')
    const progressHeader = progressTitle.closest('.card-header')
    const progressCard = progressTitle.closest('.card')

    expect(header).toHaveTextContent('Técnico de Informática')
    expect(header).toHaveTextContent('2025/2028')
    expect(header).toHaveTextContent('10.º ano')
    expect(header).toHaveTextContent('24 alunos')
    expect(header).not.toHaveTextContent('25/60h')
    expect(header).not.toHaveTextContent('1/3 módulos')

    expect(header.compareDocumentPosition(subjectsTitle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(subjectsTitle.compareDocumentPosition(progressTitle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(subjectsHeader.querySelector('.badge')).toBeNull()
    expect(progressHeader.querySelector('.badge')).toBeNull()

    expect(progressCard).toHaveTextContent('Progresso Global')
    expect(progressCard).toHaveTextContent('25 de 60 horas · 1 de 3 módulos concluídos')
    expect(progressCard).toHaveTextContent('42%')
    expect(within(progressCard).getByRole('progressbar', { name: 'Progresso global da turma' })).toHaveAttribute('aria-valuenow', '42')
    expect(progressCard).toHaveTextContent('25/50h')
    expect(progressCard).not.toHaveTextContent('Módulo 1')
    const zeta = within(progressCard).getByText('Zeta').closest('details')
    fireEvent.click(zeta.querySelector('summary'))
    expect(progressCard).toHaveTextContent('Módulo 1')
    expect(screen.getByText('Sem professor')).toBeInTheDocument()
  })

  it('keeps module details collapsed until requested and opens them while editing progress', () => {
    const mutation = createMutationState()
    hooks.updateProgress.mockReturnValue(mutation)
    renderClassDetails()
    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const zeta = within(progressCard).getByText('Zeta').closest('details')
    expect(zeta).not.toBeNull()
    expect(zeta).not.toHaveAttribute('open')
    expect(within(zeta).queryByText('Módulo 1')).not.toBeInTheDocument()
    fireEvent.click(zeta.querySelector('summary'))
    expect(within(zeta).getByText('Módulo 1')).toBeVisible()
    fireEvent.click(zeta.querySelector('summary'))
    expect(zeta).not.toHaveAttribute('open')
    expect(within(zeta).getByText('Módulo 1')).not.toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: 'Editar progresso' }))
    expect(zeta).toHaveAttribute('open')
    const hours = within(zeta).getAllByRole('spinbutton')
    expect(hours).toHaveLength(2)
    expect(hours[0]).toHaveAccessibleDescription(/Inclua as aulas que ainda não têm sumário/)
    expect(hours[0]).toHaveValue(null)
    expect(hours[1]).toHaveValue(25)
    fireEvent.change(hours[0], { target: { value: '10' } })
    fireEvent.click(within(progressCard).getByRole('button', { name: 'Guardar alterações' }))
    expect(mutation.mutate).toHaveBeenCalledWith({ classId: 11, progress: [{ module_id: 21, hours_completed: 10 }] }, expect.any(Object))
  })

  it('mounts module rows only when opened and renders every subject immediately while editing progress', () => {
    renderClassDetails()
    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const zeta = within(progressCard).getByText('Zeta').closest('details')
    const algoritmos = within(progressCard).getByText('Algoritmos').closest('details')

    expect(within(progressCard).queryByText('Módulo 1')).not.toBeInTheDocument()
    expect(within(progressCard).queryByText('Introdução')).not.toBeInTheDocument()
    expect(within(progressCard).queryAllByRole('spinbutton')).toHaveLength(0)

    fireEvent.click(zeta.querySelector('summary'))
    expect(within(zeta).getByText('Módulo 1')).toBeVisible()
    expect(within(zeta).queryByRole('spinbutton')).not.toBeInTheDocument()
    expect(within(algoritmos).queryByText('Introdução')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Editar progresso' }))
    expect(within(zeta).getAllByRole('spinbutton')).toHaveLength(2)
    expect(within(algoritmos).getAllByRole('spinbutton')).toHaveLength(1)
    expect(within(algoritmos).getByRole('spinbutton', { name: 'Horas de Introdução' })).toHaveValue(null)
  })

  it('keeps other disciplines and module values intact while editing a module', () => {
    renderClassDetails()
    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const algoritmos = within(progressCard).getByText('Algoritmos').closest('details')
    fireEvent.click(algoritmos.querySelector('summary'))
    expect(algoritmos).toHaveAttribute('open')

    fireEvent.click(screen.getByRole('button', { name: 'Editar progresso' }))
    const zeta = within(progressCard).getByText('Zeta').closest('details')
    const zetaInputs = within(zeta).getAllByRole('spinbutton')
    fireEvent.change(zetaInputs[0], { target: { value: '10' } })

    expect(zetaInputs[0]).toHaveValue(10)
    expect(zetaInputs[1]).toHaveValue(25)
    expect(algoritmos).toHaveAttribute('open')
    expect(within(algoritmos).getByRole('spinbutton', { name: /Horas de Introdução/ })).toHaveValue(null)
  })

  it('names each module hours input and lets the header stats wrap on narrow screens', () => {
    renderClassDetails()
    const header = screen.getByRole('heading', { name: '10.º A' }).closest('.card')
    expect(header.querySelector('.gap-4')).toHaveClass('flex-wrap')

    fireEvent.click(screen.getByRole('button', { name: 'Editar progresso' }))
    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const zeta = within(progressCard).getByText('Zeta').closest('details')
    expect(within(zeta).getByRole('spinbutton', { name: /Horas de Módulo 2/ })).toHaveValue(25)
    expect(within(zeta).getByRole('spinbutton', { name: /Horas de Módulo 1/ })).toHaveValue(null)
  })

  it('shows inline validation instead of silently ignoring an invalid header', () => {
    const mutation = createMutationState()
    hooks.updateClass.mockReturnValue(mutation)
    renderClassDetails()

    fireEvent.click(screen.getByTitle('Editar nome, capacidade e diretor'))
    expect(screen.getByRole('button', { name: 'Cancelar' })).toHaveAttribute('type', 'button')
    expect(screen.getByRole('button', { name: 'Guardar alterações' })).toHaveAttribute('type', 'button')
    fireEvent.change(screen.getByLabelText('Nome da turma'), { target: { value: '   ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    expect(mutation.mutate).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent(/nome da turma/i)

    fireEvent.change(screen.getByLabelText('Nome da turma'), { target: { value: '10.º B' } })
    fireEvent.change(screen.getByLabelText('Capacidade (alunos)'), { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    expect(mutation.mutate).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent(/capacidade/i)
  })

  it('shows the teacher of each module, and flags an archived or missing one', () => {
    const classData = createClassData()
    const subjects = classData.subjects.map((subject) => (subject.name === 'Zeta'
      ? {
        ...subject,
        modules: [
          { ...subject.modules[0], teacher_id: 6, teacher_name: 'Rui Costa', teacher_is_active: true },
          { ...subject.modules[1], teacher_id: 9, teacher_name: 'Eva Dias', teacher_is_active: false },
        ],
      }
      : subject))
    hooks.classDetails.mockReturnValue({ data: { ...classData, subjects }, isLoading: false, error: null })
    renderClassDetails()
    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const zeta = within(progressCard).getByText('Zeta').closest('details')
    fireEvent.click(zeta.querySelector('summary'))

    expect(within(zeta).getByText('Rui Costa')).toBeInTheDocument()
    expect(within(zeta).getByText('Sem professor ativo')).toBeInTheDocument()
  })

  it('saves the header with the course and class from the route', () => {
    const mutation = createMutationState()
    hooks.updateClass.mockReturnValue(mutation)
    renderClassDetails()

    fireEvent.click(screen.getByTitle('Editar nome, capacidade e diretor'))
    fireEvent.change(screen.getByLabelText('Nome da turma'), { target: { value: ' 10.º B ' } })
    fireEvent.change(screen.getByLabelText('Capacidade (alunos)'), { target: { value: '25' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    expect(mutation.mutate).toHaveBeenCalledWith({
      courseId: 7,
      classId: 11,
      data: { name: '10.º B', size: 25 },
    }, expect.any(Object))
  })

  describe('class director', () => {
    it('shows the director of the class in the header or Sem diretor', () => {
      hooks.classDetails.mockReturnValue({
        data: { ...createClassData(), director_teacher_id: 5 },
        isLoading: false,
        error: null,
      })
      const { unmount } = renderClassDetails()
      expect(screen.getByText('Diretor de turma: Ana Silva')).toBeInTheDocument()
      unmount()

      hooks.classDetails.mockReturnValue({
        data: { ...createClassData(), director_teacher_id: null },
        isLoading: false,
        error: null,
      })
      renderClassDetails()
      expect(screen.getByText('Diretor de turma: Sem diretor')).toBeInTheDocument()
    })

    it('sends director_teacher_id when a director is chosen', () => {
      const mutation = createMutationState()
      hooks.updateClass.mockReturnValue(mutation)
      renderClassDetails()

      fireEvent.click(screen.getByTitle('Editar nome, capacidade e diretor'))
      fireEvent.change(screen.getByLabelText('Diretor de turma'), { target: { value: '5' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(mutation.mutate).toHaveBeenCalledWith({
        courseId: 7,
        classId: 11,
        data: { name: '10.º A', size: 24, director_teacher_id: 5 },
      }, expect.any(Object))
    })

    it('sends null when Sem diretor is chosen', () => {
      const mutation = createMutationState()
      hooks.updateClass.mockReturnValue(mutation)
      hooks.classDetails.mockReturnValue({
        data: { ...createClassData(), director_teacher_id: 5 },
        isLoading: false,
        error: null,
      })
      renderClassDetails()

      fireEvent.click(screen.getByTitle('Editar nome, capacidade e diretor'))
      expect(screen.getByLabelText('Diretor de turma')).toHaveValue('5')
      fireEvent.change(screen.getByLabelText('Diretor de turma'), { target: { value: '' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(mutation.mutate).toHaveBeenCalledWith({
        courseId: 7,
        classId: 11,
        data: { name: '10.º A', size: 24, director_teacher_id: null },
      }, expect.any(Object))
    })

    it('offers only active teachers and keeps an inactive current director by name', () => {
      hooks.classDetails.mockReturnValue({
        data: { ...createClassData(), director_teacher_id: 6 },
        isLoading: false,
        error: null,
      })
      renderClassDetails()

      expect(screen.getByText('Diretor de turma: Rui Costa')).toBeInTheDocument()
      fireEvent.click(screen.getByTitle('Editar nome, capacidade e diretor'))
      const select = screen.getByLabelText('Diretor de turma')
      expect(select).toHaveValue('6')
      expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual([
        'Sem diretor',
        'Ana Silva',
        'Inês Dias',
        'Rui Costa',
      ])
    })

    it('mentions the director in the header edit button title and description', () => {
      renderClassDetails()
      const button = screen.getByTitle('Editar nome, capacidade e diretor')
      expect(button).toHaveAccessibleDescription('Altera o nome, a capacidade e o diretor de turma.')
    })
  })

  describe('class home room (S13)', () => {
    const normalType = { id: 1, name: 'Normal', is_normal: true }
    const labType = { id: 3, name: 'Laboratório', is_normal: false }
    const createRooms = () => [
      { id: 31, name: 'N1', capacity: 30, is_archived: false, room_type: normalType, home_classes: [] },
      { id: 32, name: 'P2', capacity: 20, is_archived: false, room_type: normalType, home_classes: [] },
      {
        id: 33,
        name: 'Lab Química',
        capacity: 26,
        is_archived: false,
        room_type: labType,
        home_classes: [{ id: 11, name: '10.º A' }, { id: 12, name: '10.º B' }],
      },
      { id: 34, name: 'Sala Antiga', capacity: 40, is_archived: true, room_type: normalType, home_classes: [] },
    ]
    const withHomeRoom = (room) => ({ ...createClassData(), home_room: room })
    const apiError = (status, detail) => Object.assign(new Error('Falha da API'), {
      response: { status, data: { detail } },
    })

    const openEditHeader = () => fireEvent.click(screen.getByTitle('Editar nome, capacidade e diretor'))

    it('offers only active rooms with enough seats and names the other home classes', () => {
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()

      const options = within(screen.getByLabelText('Sala da turma')).getAllByRole('option').map(option => option.textContent)
      expect(options).toEqual([
        'Automática (o Cronos escolhe)',
        'N1 · Normal · 30 lugares',
        'Lab Química · Laboratório · 26 lugares · também é sala da turma 10.º B',
      ])
    })

    it('sends null when Automática is chosen', () => {
      const mutation = createMutationState()
      hooks.updateClass.mockReturnValue(mutation)
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 31, name: 'N1', capacity: 30, room_type: normalType }), isLoading: false, error: null })
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(mutation.mutate).toHaveBeenCalledWith({
        courseId: 7,
        classId: 11,
        data: { name: '10.º A', size: 24, home_room_id: null },
      }, expect.any(Object))
    })

    it('sends the chosen room id', () => {
      const mutation = createMutationState()
      hooks.updateClass.mockReturnValue(mutation)
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '33' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(mutation.mutate).toHaveBeenCalledWith({
        courseId: 7,
        classId: 11,
        data: { name: '10.º A', size: 24, home_room_id: 33 },
      }, expect.any(Object))
    })

    it('sends the new room id when the class moves from one room to another', () => {
      const mutation = createMutationState()
      hooks.updateClass.mockReturnValue(mutation)
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 31, name: 'N1', capacity: 30, room_type: normalType }), isLoading: false, error: null })
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '33' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(mutation.mutate.mock.calls[0][0].data).toStrictEqual({ name: '10.º A', size: 24, home_room_id: 33 })
    })

    it('does not resend an unchanged home room when the size grows above its seats', () => {
      const mutation = createMutationState()
      hooks.updateClass.mockReturnValue(mutation)
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 31, name: 'N1', capacity: 30, room_type: normalType }), isLoading: false, error: null })
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Capacidade (alunos)'), { target: { value: '31' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(mutation.mutate.mock.calls[0][0].data).toStrictEqual({ name: '10.º A', size: 31 })
    })

    it('filters the rooms by the size typed in the form', () => {
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Capacidade (alunos)'), { target: { value: '27' } })

      const options = within(screen.getByLabelText('Sala da turma')).getAllByRole('option').map(option => option.textContent)
      expect(options).toEqual(['Automática (o Cronos escolhe)', 'N1 · Normal · 30 lugares'])
    })

    it('falls back to the saved size when the typed size is empty', () => {
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Capacidade (alunos)'), { target: { value: '' } })

      const options = within(screen.getByLabelText('Sala da turma')).getAllByRole('option').map(option => option.textContent)
      expect(options).toEqual([
        'Automática (o Cronos escolhe)',
        'N1 · Normal · 30 lugares',
        'Lab Química · Laboratório · 26 lugares · também é sala da turma 10.º B',
      ])
    })

    it('says when the rooms are loading', () => {
      hooks.rooms.mockReturnValue({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() })
      renderClassDetails()

      openEditHeader()

      expect(screen.getByRole('status')).toHaveTextContent('A carregar salas…')
    })

    it('offers a retry when the rooms fail to load and keeps the current room selectable', () => {
      const refetch = vi.fn()
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 31, name: 'N1', capacity: 30, room_type: normalType }), isLoading: false, error: null })
      hooks.rooms.mockReturnValue({ data: undefined, isLoading: false, isError: true, refetch })
      renderClassDetails()

      openEditHeader()

      expect(screen.getByText('Não foi possível carregar as salas.')).toHaveAttribute('role', 'alert')
      const select = screen.getByLabelText('Sala da turma')
      expect(select).toHaveValue('31')
      const options = within(select).getAllByRole('option').map(option => option.textContent)
      expect(options).toEqual(['Automática (o Cronos escolhe)', 'N1 · Normal · 30 lugares'])
      fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
      expect(refetch).toHaveBeenCalledTimes(1)
    })

    it('shows the home room in the header and Automática without one', () => {
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 31, name: 'N1', capacity: 30, room_type: normalType }), isLoading: false, error: null })
      const { unmount } = renderClassDetails()
      expect(screen.getByText('Sala N1')).toBeInTheDocument()
      unmount()

      hooks.classDetails.mockReturnValue({ data: createClassData(), isLoading: false, error: null })
      renderClassDetails()
      expect(screen.getByText('Sala automática')).toBeInTheDocument()
    })

    it('warns when the class has more students than its home room seats', () => {
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 32, name: 'P2', capacity: 20, room_type: normalType }), isLoading: false, error: null })
      renderClassDetails()

      expect(screen.getByText('A sala P2 tem 20 lugares e a turma tem 24 alunos. Até corrigir, o Cronos escolhe a sala.')).toBeInTheDocument()
    })

    it.each([
      ['Sala 101', 'Sala 101', 'A Sala 101 tem 20 lugares e a turma tem 24 alunos. Até corrigir, o Cronos escolhe a sala.'],
      ['L-03', 'Sala L-03', 'A sala L-03 tem 20 lugares e a turma tem 24 alunos. Até corrigir, o Cronos escolhe a sala.'],
    ])('does not double the Sala prefix for room "%s"', (roomName, heading, warning) => {
      hooks.classDetails.mockReturnValue({ data: withHomeRoom({ id: 32, name: roomName, capacity: 20, room_type: normalType }), isLoading: false, error: null })
      renderClassDetails()

      expect(screen.getByText(heading)).toBeInTheDocument()
      expect(screen.queryByText(`Sala ${heading}`)).toBeNull()
      expect(screen.getByText(warning)).toBeInTheDocument()
    })

    it('keeps the capacity message natural for a room named Sala 101', () => {
      const mutation = createMutationState()
      mutation.mutate.mockImplementation((_variables, options) => options.onError(apiError(422, {
        code: 'home_room_capacity',
        context: { room_name: 'Sala 101', room_capacity: 20, class_size: 24 },
      })))
      hooks.updateClass.mockReturnValue(mutation)
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '31' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(screen.getByText('A Sala 101 tem 20 lugares e a turma tem 24 alunos.')).toBeInTheDocument()
    })

    it('shows the exact capacity message when the server refuses the home room', () => {
      const mutation = createMutationState()
      mutation.mutate.mockImplementation((_variables, options) => options.onError(apiError(422, {
        code: 'home_room_capacity',
        context: { room_name: 'P2', room_capacity: 20, class_size: 24 },
      })))
      hooks.updateClass.mockReturnValue(mutation)
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '31' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(screen.getByText('A sala P2 tem 20 lugares e a turma tem 24 alunos.')).toBeInTheDocument()
    })

    it('shows the exact not-found message when the chosen room no longer exists', () => {
      const mutation = createMutationState()
      mutation.mutate.mockImplementation((_variables, options) => options.onError(apiError(404, {
        code: 'resource_not_found',
        context: { resource: 'room' },
      })))
      hooks.updateClass.mockReturnValue(mutation)
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '31' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(screen.getByText('Sala não encontrada.')).toBeInTheDocument()
    })

    it('does not blame the room when the class itself is missing', () => {
      const mutation = createMutationState()
      mutation.mutate.mockImplementation((_variables, options) => options.onError(apiError(404, {
        code: 'resource_not_found',
        context: {},
      })))
      hooks.updateClass.mockReturnValue(mutation)
      hooks.rooms.mockReturnValue({ data: createRooms(), isLoading: false, error: null })
      renderClassDetails()

      openEditHeader()
      fireEvent.change(screen.getByLabelText('Sala da turma'), { target: { value: '31' } })
      fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

      expect(screen.queryByText('Sala não encontrada.')).toBeNull()
      expect(screen.queryByRole('alert')).toBeNull()
    })
  })

  it('does not mutate the React Query subject order while rendering', () => {
    const classData = createClassData()
    hooks.classDetails.mockReturnValue({ data: classData, isLoading: false, error: null })

    renderClassDetails()

    expect(classData.subjects.map(subject => subject.name)).toEqual(['Zeta', 'Algoritmos'])
    expect(classData.subjects[0].modules.map(module => module.name)).toEqual(['Módulo 2', 'Módulo 1'])
    expect(screen.getAllByText('Algoritmos').length).toBeGreaterThan(0)
  })

  it('shows zero-valued global progress when a discipline exists', () => {
    hooks.classDetails.mockReturnValue({
      data: createClassData({
        subjects: [{
          id: 9,
          name: 'Sem módulos',
          room_type: { id: 1, name: 'Normal', is_normal: true },
          total_hours: 0,
          completed_hours: 0,
          overall_percentage: 0,
          modules: [],
        }],
      }),
      isLoading: false,
      error: null,
    })

    renderClassDetails()

    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    expect(progressCard).toHaveTextContent('0 de 0 horas · 0 de 0 módulos concluídos')
    expect(progressCard).toHaveTextContent('0%')
    expect(within(progressCard).getByRole('progressbar', { name: 'Progresso global da turma' })).toHaveAttribute('aria-valuenow', '0')
  })

  it('shows only the empty state when the class has no disciplines', () => {
    hooks.classDetails.mockReturnValue({
      data: createClassData({ subjects: [] }),
      isLoading: false,
      error: null,
    })

    renderClassDetails()

    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    expect(screen.getByText('Nenhuma disciplina associada ao curso desta turma.')).toBeInTheDocument()
    expect(progressCard).not.toHaveTextContent('Progresso Global')
    expect(within(progressCard).queryByRole('progressbar', { name: 'Progresso global da turma' })).not.toBeInTheDocument()
  })

  it('shows the selected module count per discipline in the subjects table', () => {
    renderClassDetails()

    const table = screen.getByText('Disciplinas & Professores').closest('.card')
    expect(within(table).getByRole('columnheader', { name: 'Módulos' })).toBeInTheDocument()
    const rows = within(table).getAllByRole('row')
    expect(within(rows[1]).getByText('1/2')).toBeInTheDocument()
    expect(within(rows[2]).getByText('1/1')).toBeInTheDocument()
  })

  it('shows the empty message when a discipline has no selected modules', () => {
    hooks.classDetails.mockReturnValue({
      data: createClassData({
        subjects: [{
          id: 9,
          name: 'Sem módulos',
          room_type: { id: 1, name: 'Normal', is_normal: true },
          total_hours: 0,
          completed_hours: 0,
          overall_percentage: 0,
          modules: [],
        }],
      }),
      isLoading: false,
      error: null,
    })

    renderClassDetails()

    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const subject = within(progressCard).getByText('Sem módulos').closest('details')
    expect(within(subject).queryByText('Nenhum módulo selecionado para esta turma.')).not.toBeInTheDocument()
    fireEvent.click(subject.querySelector('summary'))
    expect(within(progressCard).getByText('Nenhum módulo selecionado para esta turma.')).toBeInTheDocument()
  })

  it('places the availability card after the header and summarizes neutral blocks', () => {
    renderClassDetails()

    const header = screen.getByRole('heading', { name: '10.º A' }).closest('.card')
    const availabilityTitle = screen.getByText('Disponibilidade')
    const subjectsTitle = screen.getByText('Disciplinas & Professores')

    expect(header.compareDocumentPosition(availabilityTitle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(availabilityTitle.compareDocumentPosition(subjectsTitle) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByText('Sem proposta: disponível a qualquer hora.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /editar disponibilidade/i })).toBeInTheDocument()
  })

  it('summarizes the marks and omits the zero counts', () => {
    hooks.classAvailability.mockReturnValue({
      data: {
        submitted: true,
        slots: [
          { timeslot_id: 1, score: 0 },
          { timeslot_id: 2, score: 0 },
          { timeslot_id: 3, score: 2 },
        ],
      },
      isLoading: false,
      error: null,
    })

    renderClassDetails()

    expect(screen.getByText('1 em Aulas · 2 em Adicionais')).toBeInTheDocument()
  })

  it('reports a failed availability read instead of a neutral summary', () => {
    hooks.classAvailability.mockReturnValue({ data: undefined, isLoading: false, error: { message: 'offline' } })

    renderClassDetails()

    expect(screen.getByText('Não foi possível carregar a disponibilidade.')).toBeInTheDocument()
    expect(screen.queryByText('Sem proposta: disponível a qualquer hora.')).toBeNull()
  })

  it('keeps the archived class read-only without the edit button', () => {
    hooks.classDetails.mockReturnValue({
      data: { ...createClassData(), is_archived: true },
      isLoading: false,
      error: null,
    })

    renderClassDetails()

    expect(screen.getByText('Sem proposta: disponível a qualquer hora.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /editar disponibilidade/i })).toBeNull()
  })

  it('opens the class availability window from the card', () => {
    renderClassDetails()

    fireEvent.click(screen.getByRole('button', { name: /editar disponibilidade/i }))

    expect(screen.getByText('Disponibilidade — 10.º A')).toBeInTheDocument()
    expect(screen.getByText(/Os alunos não usam a aplicação/)).toBeInTheDocument()
  })

  it('shows the selected module count per discipline in the subjects table', () => {
    hooks.classSubjects.mockReturnValue({
      data: {
        subjects: [
          { id: 1, subject_name: 'Algoritmos', teacher_id: null, teacher_name: null, modules: [
            { id: 11, selected: true },
            { id: 12, selected: false },
          ] },
          { id: 2, subject_name: 'Zeta', teacher_id: 5, teacher_name: 'Ana Silva', modules: [
            { id: 21, selected: true },
            { id: 22, selected: true },
            { id: 23, selected: false },
          ] },
        ],
      },
    })

    renderClassDetails()

    const subjectsCard = screen.getByText('Disciplinas & Professores').closest('.card')
    expect(within(subjectsCard).getByRole('columnheader', { name: 'Módulos' })).toBeInTheDocument()
    expect(within(subjectsCard).getByText('1/2')).toBeInTheDocument()
    expect(within(subjectsCard).getByText('2/3')).toBeInTheDocument()
  })

  it('tells the user when a discipline has no selected modules', () => {
    hooks.classDetails.mockReturnValue({
      data: createClassData({
        subjects: [{
          id: 9,
          name: 'Sem módulos',
          room_type: { id: 1, name: 'Normal', is_normal: true },
          total_hours: 0,
          completed_hours: 0,
          overall_percentage: 0,
          modules: [],
        }],
      }),
      isLoading: false,
      error: null,
    })

    renderClassDetails()

    const progressCard = screen.getByText('Progresso por Disciplina').closest('.card')
    const subject = within(progressCard).getByText('Sem módulos').closest('details')
    fireEvent.click(subject.querySelector('summary'))
    expect(screen.getByText('Nenhum módulo selecionado para esta turma.')).toBeInTheDocument()
  })

  it('marks a joint discipline with the other classes in the tooltip', () => {
    hooks.classSubjects.mockReturnValue({
      data: {
        subjects: [
          {
            id: 1,
            subject_name: 'Português',
            teacher_id: 5,
            teacher_name: 'Ana Silva',
            modules: [],
            joint_group: {
              id: 3,
              subject_id: 1,
              subject_name: 'Português',
              teacher_id: 5,
              module_ids: [11],
              classes: [
                { class_id: 11, class_name: '10.º MKT', course_abbreviation: 'MKT', grade_level: 10 },
                { class_id: 12, class_name: '10.º MAS', course_abbreviation: 'MAS', grade_level: 10 },
              ],
            },
          },
        ],
      },
    })

    renderClassDetails()

    const subjectsCard = screen.getByText('Disciplinas & Professores').closest('.card')
    const badge = within(subjectsCard).getByText('Conjunta')
    expect(badge).toHaveAttribute('title', expect.stringContaining('10.º MAS'))
    expect(badge.getAttribute('title')).not.toContain('10.º MKT')
  })

  it('shows loading status instead of flashing empty messages while subjects or availability load', () => {
    hooks.classSubjects.mockReturnValue({ data: undefined, isLoading: true })
    hooks.classAvailability.mockReturnValue({ data: undefined, isLoading: true, error: null })

    renderClassDetails()

    const subjectsCard = screen.getByText('Disciplinas & Professores').closest('.card')
    const availabilityCard = screen.getByText('Disponibilidade').closest('.card')

    expect(within(subjectsCard).getByRole('status')).toHaveTextContent(/a carregar/i)
    expect(within(subjectsCard).queryByText(/Nenhuma disciplina atribuída/i)).not.toBeInTheDocument()
    expect(within(availabilityCard).getByRole('status')).toHaveTextContent(/a carregar/i)
    expect(within(availabilityCard).queryByText(/Sem proposta: disponível a qualquer hora/i)).not.toBeInTheDocument()
  })
})
