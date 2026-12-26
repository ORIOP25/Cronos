import { render, screen, fireEvent, within } from '@testing-library/react'
import { beforeEach, describe, it, expect, vi } from 'vitest'
import RoomForm from '../components/Forms/RoomForm'

const { useRoomTypesMock, useCoursesMock, createType } = vi.hoisted(() => ({ useRoomTypesMock: vi.fn(), useCoursesMock: vi.fn(), createType: vi.fn() }))

vi.mock('../features/catalog/data', () => ({
  useBuildings: () => ({ data: [] }),
  useCourses: useCoursesMock,
  useRoomTypes: useRoomTypesMock,
  useCreateRoomType: () => ({ mutateAsync: createType, isPending: false }),
  useUpdateRoomType: () => ({ isPending: false }),
  useDeleteRoomType: () => ({ isPending: false }),
}))

const roomTypes = [
  { id: 11, name: 'Normal', is_normal: true },
  { id: 24, name: 'Oficina', is_normal: false },
]
const courses = [
  { id: 41, name: 'Curso A' },
  { id: 42, name: 'Curso B' },
]

const defaultProps = {
  initialData: null,
  onSubmit: vi.fn(),
  isLoading: false,
  onCancel: vi.fn(),
}

describe('RoomForm', () => {
  beforeEach(() => {
    createType.mockReset().mockResolvedValue({ id: 37, name: 'Artes' })
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
    useCoursesMock.mockReturnValue({ data: courses, isLoading: false, isError: false })
  })

  it('creates and selects a type inside the room form without submitting the room', async () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} onSubmit={onSubmit} />)
    fireEvent.change(screen.getByLabelText(/nome da sala/i), { target: { value: 'Sala Artes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Adicionar tipo de sala' }))
    fireEvent.change(screen.getByLabelText('Nome do novo tipo'), { target: { value: 'Artes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de sala' }))
    expect(await screen.findByRole('option', { name: 'Artes' })).toBeInTheDocument()
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveValue('37')
    expect(createType).toHaveBeenCalledWith({ name: 'Artes' })
    expect(onSubmit).not.toHaveBeenCalled()
    expect(screen.getByLabelText(/nome da sala/i)).toHaveValue('Sala Artes')
  })

  it('keeps a refused type name and the room draft for correction', async () => {
    createType.mockRejectedValue({ response: { status: 409, data: { detail: { code: 'room_type_name_taken' } } } })
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} onSubmit={onSubmit} />)
    fireEvent.change(screen.getByLabelText(/nome da sala/i), { target: { value: 'Sala Artes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Adicionar tipo de sala' }))
    fireEvent.change(screen.getByLabelText('Nome do novo tipo'), { target: { value: 'Artes' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de sala' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Já existe um tipo de sala com este nome.')
    expect(screen.getByLabelText('Nome do novo tipo')).toHaveValue('Artes')
    expect(screen.getByLabelText(/nome da sala/i)).toHaveValue('Sala Artes')
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('submits the visible Normal type if the selected type was removed', () => {
    const onSubmit = vi.fn()
    const view = render(<RoomForm {...defaultProps} initialData={{ name: 'Sala X', room_type: roomTypes[1], capacity: 25 }} onSubmit={onSubmit} />)
    useRoomTypesMock.mockReturnValue({ data: [roomTypes[0]], isLoading: false, isError: false, refetch: vi.fn() })
    view.rerender(<RoomForm {...defaultProps} initialData={{ name: 'Sala X', room_type: roomTypes[1], capacity: 25 }} onSubmit={onSubmit} />)
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveValue('11')
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    expect(onSubmit).toHaveBeenCalledWith({ name: 'Sala X', room_type_id: 11, capacity: 25, computers: 0, course_ids: [] })
  })

  it('renderiza campos principais com valores iniciais validos', () => {
    render(<RoomForm {...defaultProps} />)

    expect(screen.getByLabelText(/nome da sala/i)).toBeInTheDocument()
    expect(screen.getByLabelText(/lota/i)).toHaveValue(30)
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveValue('11')
    expect(screen.getByRole('option', { name: 'Oficina' })).toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'Laboratório' })).not.toBeInTheDocument()
  })

  it('envia o id do tipo da escola e lotacao numerica', () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} onSubmit={onSubmit} />)

    fireEvent.change(screen.getByLabelText(/nome da sala/i), {
      target: { value: 'Lab 3' },
    })
    fireEvent.change(screen.getByLabelText(/lota/i), {
      target: { value: '24' },
    })
    fireEvent.change(screen.getByLabelText(/tipo de sala/i), {
      target: { value: '24' },
    })

    fireEvent.click(screen.getByText('Criar sala'))

    expect(onSubmit).toHaveBeenCalledWith({
      name: 'Lab 3',
      capacity: 24,
      room_type_id: 24,
      computers: 0,
      course_ids: [],
    })
  })

  it('popula dados na edicao', () => {
    const editData = { name: 'Sala 200', room_type: roomTypes[1], capacity: 30 }
    render(<RoomForm {...defaultProps} initialData={editData} />)

    expect(screen.getByLabelText(/nome da sala/i)).toHaveValue('Sala 200')
    expect(screen.getByLabelText(/lota/i)).toHaveValue(30)
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveValue('24')
  })

  it('botao Cancelar chama onCancel', () => {
    const onCancel = vi.fn()
    render(<RoomForm {...defaultProps} onCancel={onCancel} />)

    const cancel = screen.getByRole('button', { name: 'Cancelar' })
    expect(cancel).toHaveAttribute('type', 'button')
    fireEvent.click(cancel)
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('disables Cancelar while saving', () => {
    const onCancel = vi.fn()
    render(<RoomForm {...defaultProps} isLoading onCancel={onCancel} />)

    const cancel = screen.getByRole('button', { name: 'Cancelar' })
    expect(cancel).toBeDisabled()
    expect(cancel).toHaveAttribute('type', 'button')
    fireEvent.click(cancel)
    expect(onCancel).not.toHaveBeenCalled()
  })

  it('mostra "Guardar alterações" em modo edicao', () => {
    const editData = { name: 'Sala X', room_type: roomTypes[0], capacity: 25 }
    render(<RoomForm {...defaultProps} initialData={editData} />)

    expect(screen.getByText('Guardar alterações')).toBeInTheDocument()
  })

  it('anuncia o carregamento e impede submissao enquanto carrega os tipos', () => {
    useRoomTypesMock.mockReturnValue({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() })
    render(<RoomForm {...defaultProps} />)

    expect(screen.getByRole('status')).toHaveTextContent(/a carregar tipos de sala/i)
    expect(screen.getByLabelText(/tipo de sala/i)).toBeDisabled()
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveAttribute('aria-describedby', 'room-types-loading')
    expect(screen.getByRole('button', { name: 'Criar sala' })).toBeDisabled()
  })

  it('anuncia o erro e permite voltar a carregar os tipos', () => {
    const refetch = vi.fn()
    useRoomTypesMock.mockReturnValue({ data: undefined, isLoading: false, isError: true, refetch })
    render(<RoomForm {...defaultProps} />)

    expect(screen.getByRole('alert')).toHaveTextContent(/não foi possível carregar os tipos de sala/i)
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveAttribute('aria-describedby', 'room-types-error')
    fireEvent.click(screen.getByRole('button', { name: /tentar novamente/i }))
    expect(refetch).toHaveBeenCalledOnce()
    expect(screen.getByRole('button', { name: 'Criar sala' })).toBeDisabled()
  })
})

describe('RoomForm external code', () => {
  beforeEach(() => {
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
    useCoursesMock.mockReturnValue({ data: courses, isLoading: false, isError: false })
  })

  it('sends the eSchooling code only when it is filled or changed', () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} onSubmit={onSubmit} />)
    fireEvent.change(screen.getByLabelText(/nome da sala/i), { target: { value: 'Sala 1' } })
    fireEvent.change(screen.getByLabelText('Código do eSchooling'), { target: { value: 'S1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar sala' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ external_code: 'S1' }))
  })

  it('clears the saved code with null', () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} initialData={{ name: 'Sala X', room_type: roomTypes[0], capacity: 25, external_code: 'OLD' }} onSubmit={onSubmit} />)
    fireEvent.change(screen.getByLabelText('Código do eSchooling'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ external_code: null }))
  })
})

describe('RoomForm computers and preferred courses', () => {
  beforeEach(() => {
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
    useCoursesMock.mockReturnValue({ data: courses, isLoading: false, isError: false, refetch: vi.fn() })
  })

  it('offers course checkboxes and sends no preferred courses by default', () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} onSubmit={onSubmit} />)

    expect(screen.getByLabelText('Computadores')).toHaveValue(0)
    const group = screen.getByRole('group', { name: 'Cursos com preferência nesta sala' })
    expect(within(group).getByRole('checkbox', { name: 'Curso A' })).not.toBeChecked()
    expect(within(group).getByRole('checkbox', { name: 'Curso B' })).not.toBeChecked()
    fireEvent.change(screen.getByLabelText(/nome da sala/i), { target: { value: 'Sala 1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar sala' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ computers: 0, course_ids: [] }))
  })

  it('populates and sends computers and the chosen courses', () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} initialData={{
      name: 'Sala X', room_type: roomTypes[0], capacity: 25, computers: 12, course_ids: [41, 42],
    }} onSubmit={onSubmit} />)

    expect(screen.getByLabelText('Computadores')).toHaveValue(12)
    expect(screen.getByRole('checkbox', { name: 'Curso A' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Curso B' })).toBeChecked()
    fireEvent.change(screen.getByLabelText('Computadores'), { target: { value: '8' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Curso B' }))
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ computers: 8, course_ids: [41] }))
  })

  it('chooses several courses with checkboxes on a new room', () => {
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} onSubmit={onSubmit} />)

    fireEvent.change(screen.getByLabelText(/nome da sala/i), { target: { value: 'Sala 1' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Curso A' }))
    fireEvent.click(screen.getByRole('checkbox', { name: 'Curso B' }))
    fireEvent.click(screen.getByRole('button', { name: 'Criar sala' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ course_ids: [41, 42] }))
  })

  it('keeps archived courses already chosen for the room visible and checked', () => {
    useCoursesMock.mockReturnValue({
      data: [...courses, { id: 43, name: 'Curso Arquivado', is_archived: true }],
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    })
    const onSubmit = vi.fn()
    render(<RoomForm {...defaultProps} initialData={{
      name: 'Sala X', room_type: roomTypes[0], capacity: 25, course_ids: [41, 43],
    }} onSubmit={onSubmit} />)

    expect(screen.getByRole('checkbox', { name: 'Curso Arquivado' })).toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ course_ids: [41, 43] }))
  })

  it('does not show the course field when the school has no courses', () => {
    useCoursesMock.mockReturnValue({ data: [], isLoading: false, isError: false, refetch: vi.fn() })
    render(<RoomForm {...defaultProps} />)

    expect(screen.queryByRole('group', { name: 'Cursos com preferência nesta sala' })).not.toBeInTheDocument()
  })
})
