import { fireEvent, screen, within, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useLocation } from 'react-router-dom'
import CourseDetails from '../pages/CourseDetails'
import { renderWithRouter } from './testUtils'

const {
  courseQuery,
  removeClass,
  removeClassAsync,
  updateCourse,
  teachers,
} = vi.hoisted(() => ({
  courseQuery: vi.fn(),
  removeClass: vi.fn(),
  removeClassAsync: vi.fn().mockResolvedValue({}),
  updateCourse: vi.fn(),
  teachers: [
    { id: 5, name: 'Ana Silva', is_active: true },
    { id: 6, name: 'Rui Costa', is_active: false },
    { id: 7, name: 'Inês Dias', is_active: true },
    { id: 8, name: 'Bruno Inativo', is_active: false },
  ],
}))
vi.mock('../features/catalog/data', () => {
  const mutation = () => ({ isPending: false, mutate: vi.fn(), reset: vi.fn() })
  return {
    useCourseDetails: () => courseQuery(),
    useUpdateCourse: () => ({ isPending: false, mutate: updateCourse, reset: vi.fn() }),
    useDeleteCourse: mutation,
    useCreateCourseClass: mutation,
    useUpdateCourseClass: mutation,
    useDeleteCourseClass: () => ({ isPending: false, mutate: removeClass, mutateAsync: removeClassAsync }),
  }
})
vi.mock('../features/members/data', () => ({
  useTeachers: () => ({ data: teachers }),
}))

const classroom = { id: 11, name: '10.º A', grade_level: 10, start_year: 2025, end_year: 2028, size: 24 }
function Location() {
  return <output data-testid="course-location">{useLocation().pathname}</output>
}
function renderCourse(props = {}) {
  return renderWithRouter(<><CourseDetails courseIdOverride={7} {...props} /><Location /></>)
}

describe('CourseDetails compact class list', () => {
  beforeEach(() => {
    removeClass.mockReset()
    updateCourse.mockReset()
    courseQuery.mockReturnValue({ data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [classroom] }, isLoading: false })
  })

  it('shows class details and contextual actions in a compact row and keeps class navigation', () => {
    renderCourse()
    const openClass = screen.getByRole('button', { name: 'Abrir turma 10.º A' })
    const row = openClass.closest('.compact-row')
    expect(row).not.toBeNull()
    expect(row).toHaveTextContent('2025/2028')
    expect(row).toHaveTextContent('24 alunos')
    expect(within(row).getByRole('button', { name: 'Editar 10.º A' })).toHaveAttribute('data-tutorial-target', 'edit-class-11')
    expect(within(row).getByRole('button', { name: 'Remover 10.º A' })).toBeEnabled()
    fireEvent.click(openClass)
    expect(screen.getByTestId('course-location')).toHaveTextContent('/courses/7/classes/11')
  })

  it('retains the edit form and asks for confirmation before class removal', async () => {
    renderCourse()
    fireEvent.click(screen.getByRole('button', { name: 'Editar 10.º A' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByLabelText('Nome da turma')).toHaveValue('10.º A')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancelar' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remover 10.º A' }))
    expect(removeClass).not.toHaveBeenCalled()
    const confirmation = await screen.findByRole('dialog')
    expect(confirmation).toHaveTextContent('o histórico (horários, sumários e progresso) será preservado')
    fireEvent.click(within(confirmation).getByRole('button', { name: 'Remover', exact: true }))
    expect(removeClass).toHaveBeenCalledWith({ courseId: 7, classId: 11 }, expect.any(Object))
  })

  it('has one class creation entry point when the list is empty', () => {
    courseQuery.mockReturnValue({ data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [] }, isLoading: false })
    renderCourse()
    expect(screen.getAllByRole('button', { name: /Nova turma|Criar primeira turma/ })).toHaveLength(1)
    expect(screen.getByText('Nenhuma turma criada para este curso.')).toBeInTheDocument()
  })

  it('offers a named cancel action that discards an inline course draft', () => {
    renderCourse()
    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    fireEvent.change(screen.getByLabelText('Nome do curso'), { target: { value: 'Rascunho' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar' }))
    expect(screen.queryByDisplayValue('Rascunho')).not.toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Informática' })).toBeInTheDocument()
  })

  it('preserves read-only and tutorial navigation restrictions', () => {
    renderCourse({ readOnly: true, navigationDisabled: true })
    expect(screen.getByRole('button', { name: 'Abrir turma 10.º A' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Editar 10.º A' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Remover 10.º A' })).not.toBeInTheDocument()
  })

  it('shows the course director in the header or Sem diretor', () => {
    courseQuery.mockReturnValue({
      data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [], director_teacher_id: 5 },
      isLoading: false,
    })
    const { unmount } = renderCourse()
    expect(screen.getByText('Diretor de curso: Ana Silva')).toBeInTheDocument()
    unmount()

    courseQuery.mockReturnValue({
      data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [], director_teacher_id: null },
      isLoading: false,
    })
    renderCourse()
    expect(screen.getByText('Diretor de curso: Sem diretor')).toBeInTheDocument()
  })

  it('sends director_teacher_id when a course director is chosen', () => {
    courseQuery.mockReturnValue({
      data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [], director_teacher_id: null },
      isLoading: false,
    })
    renderCourse()
    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    fireEvent.change(screen.getByLabelText('Diretor de curso'), { target: { value: '5' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    expect(updateCourse).toHaveBeenCalledWith({
      courseId: 7,
      data: { name: 'Informática', abbreviation: 'TGEI', director_teacher_id: 5 },
    }, expect.any(Object))
  })

  it('sends null when Sem diretor is chosen for a course', () => {
    courseQuery.mockReturnValue({
      data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [], director_teacher_id: 5 },
      isLoading: false,
    })
    renderCourse()
    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    expect(screen.getByLabelText('Diretor de curso')).toHaveValue('5')
    fireEvent.change(screen.getByLabelText('Diretor de curso'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    expect(updateCourse).toHaveBeenCalledWith({
      courseId: 7,
      data: { name: 'Informática', abbreviation: 'TGEI', director_teacher_id: null },
    }, expect.any(Object))
  })

  it('offers only active teachers and keeps an inactive current director by name', () => {
    courseQuery.mockReturnValue({
      data: { id: 7, name: 'Informática', abbreviation: 'TGEI', classes: [], director_teacher_id: 6 },
      isLoading: false,
    })
    renderCourse()

    expect(screen.getByText('Diretor de curso: Rui Costa')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    const select = screen.getByLabelText('Diretor de curso')
    expect(select).toHaveValue('6')
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual([
      'Sem diretor',
      'Ana Silva',
      'Inês Dias',
      'Rui Costa',
    ])
  })

  it('mentions the director in the header edit button title and description', () => {
    renderCourse()
    const button = screen.getByTitle('Editar nome, sigla e diretor')
    expect(button).toHaveAccessibleDescription('Altera o nome, a sigla e o diretor de curso.')
  })

  it('names the delete course button and keeps the contextual edit button outlined', () => {
    renderCourse()

    expect(screen.getByRole('button', { name: 'Remover curso' })).toHaveAttribute('aria-label', 'Remover curso')
    expect(screen.getByRole('button', { name: 'Editar', exact: true })).toHaveClass('btn-outline-primary')
  })

  it('shows the grade heading without uppercase or extra letter spacing', () => {
    renderCourse()

    const heading = screen.getByRole('heading', { name: '10.º Ano' })
    expect(heading).not.toHaveClass('text-uppercase')
    expect(heading.style.letterSpacing).toBe('')
  })

  it('disables saving the header when the name or abbreviation is blank', () => {
    renderCourse()
    fireEvent.click(screen.getByRole('button', { name: 'Editar', exact: true }))
    expect(screen.getByRole('button', { name: 'Cancelar' })).toHaveAttribute('type', 'button')
    expect(screen.getByRole('button', { name: 'Guardar alterações' })).toHaveAttribute('type', 'button')

    fireEvent.change(screen.getByLabelText('Nome do curso'), { target: { value: '   ' } })
    expect(screen.getByRole('button', { name: 'Guardar alterações' })).toBeDisabled()

    fireEvent.change(screen.getByLabelText('Nome do curso'), { target: { value: 'Informática' } })
    fireEvent.change(screen.getByLabelText('Sigla'), { target: { value: '' } })
    expect(screen.getByRole('button', { name: 'Guardar alterações' })).toBeDisabled()
  })

  it('opens a class from anywhere in its row without stealing checkbox or action clicks', () => {
    renderCourse()
    const row = screen.getByRole('button', { name: 'Abrir turma 10.º A' }).closest('.compact-row')

    fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar 10.º A' }))
    expect(screen.getByTestId('course-location')).toHaveTextContent('/')
    fireEvent.click(row)
    expect(screen.getByTestId('course-location')).toHaveTextContent('/courses/7/classes/11')
  })
})

it('removes selected classes after one confirmation', async () => {
  courseQuery.mockReturnValue({ data: { id: 7, name: 'Informática', classes: [classroom, { ...classroom, id: 12, name: '10.º B' }] }, isLoading: false })
  renderCourse()
  fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar 10.º A' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar 10.º B' }))
  fireEvent.click(screen.getByRole('button', { name: /remover selecionados/i }))
  fireEvent.click(screen.getByRole('button', { name: 'Remover' }))
  await waitFor(() => expect(removeClassAsync).toHaveBeenCalledTimes(2))
})
