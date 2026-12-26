import { fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SubjectForm from '../components/Forms/SubjectForm'
import { EMPTY_MODULE, normalizeModule } from '../utils/subjectModules'

const { useRoomTypesMock } = vi.hoisted(() => ({ useRoomTypesMock: vi.fn() }))

vi.mock('../features/catalog/data', () => ({ useRoomTypes: useRoomTypesMock }))

const roomTypes = [
  { id: 11, name: 'Normal', is_normal: true },
  { id: 24, name: 'Oficina', is_normal: false },
]

const renderForm = (props = {}) => render(<SubjectForm initialData={null} onSubmit={vi.fn()} onCancel={vi.fn()} isLoading={false} {...props} />)

describe('SubjectForm helpers', () => {
  it('normalizes valid modules and rejects invalid ones', () => {
    expect(EMPTY_MODULE).toEqual({ name: '', code: '', hours_total: '' })
    expect(normalizeModule({ id: 7, name: ' M1 ', code: ' C1 ', hours_total: '25' })).toEqual({ id: 7, name: 'M1', code: 'C1', hours_total: 25 })
    expect(normalizeModule({ name: 'M1', hours_total: '0' })).toBeNull()
  })
})

describe('SubjectForm', () => {
  beforeEach(() => {
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
  })

  it('shows both sections and initializes edit data lazily', () => {
    renderForm({ initialData: { name: 'Matemática', room_type: roomTypes[1], modules: [{ id: 1, name: 'M1', code: 'P01', hours_total: 25, order: 9 }] } })
    expect(screen.getByRole('group', { name: 'Dados gerais' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Módulos' })).toBeInTheDocument()
    expect(screen.getByLabelText(/nome da disciplina/i)).toHaveValue('Matemática')
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveValue('24')
    expect(screen.getByText('M1')).toBeInTheDocument()
    expect(screen.getByText('P01')).toBeInTheDocument()
    expect(screen.getByText('25h')).toBeInTheDocument()
  })

  it('adds, edits, removes, and orders modules only in the submit payload', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit })
    fireEvent.change(screen.getByLabelText(/nome da disciplina/i), { target: { value: ' Programação ' } })
    fireEvent.change(screen.getByLabelText(/nome do módulo/i), { target: { value: ' M1 ' } })
    fireEvent.change(screen.getByLabelText(/código UFCD/i), { target: { value: ' C1 ' } })
    fireEvent.change(screen.getByLabelText('Horas'), { target: { value: '25' } })
    fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))
    fireEvent.click(screen.getByRole('button', { name: /editar M1/i }))
    fireEvent.change(screen.getByLabelText(/nome do módulo/i), { target: { value: ' Módulo 1 ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar' }))
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))
    expect(onSubmit).toHaveBeenCalledWith({
      name: 'Programação',
      room_type_id: 11,
      modules: [{ name: 'Módulo 1', code: 'C1', hours_total: 25, order: 0 }],
    })
    fireEvent.click(screen.getByRole('button', { name: /remover módulo 1/i }))
    expect(screen.queryByText('Módulo 1')).not.toBeInTheDocument()
  })

  it('validates modules and supports cancel/loading', () => {
    const onCancel = vi.fn()
    const loadingView = renderForm({ onCancel, isLoading: true })
    fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/número de horas válido/i)
    expect(screen.getByRole('button', { name: /a guardar/i })).toBeDisabled()
    const cancel = screen.getByRole('button', { name: /^cancelar$/i })
    expect(cancel).toBeDisabled()
    expect(cancel).toHaveAttribute('type', 'button')
    fireEvent.click(cancel)
    expect(onCancel).not.toHaveBeenCalled()
    loadingView.unmount()

    renderForm({ onCancel })
    fireEvent.click(screen.getByRole('button', { name: /^cancelar$/i }))
    expect(onCancel).toHaveBeenCalledOnce()
  })

  it('separates Cancelar edição from the module form', () => {
    renderForm({
      initialData: { name: 'Matemática', modules: [{ id: 1, name: 'M1', code: 'P01', hours_total: 25 }] },
    })
    fireEvent.click(screen.getByRole('button', { name: /editar M1/i }))

    const cancel = screen.getByRole('button', { name: 'Cancelar edição' })
    expect(cancel).toHaveClass('mt-2')
    expect(cancel).toHaveAttribute('type', 'button')
  })

  it('associates the module error with the module group', () => {
    renderForm()
    fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))

    const moduleName = screen.getByLabelText(/nome do módulo/i)
    expect(screen.getByRole('alert')).toHaveTextContent(/número de horas válido/i)
    expect(moduleName).toHaveAttribute('aria-invalid', 'true')
    expect(moduleName).toHaveClass('is-invalid')
    expect(moduleName).toHaveFocus()
  })

  it('associates the subject name error through the real submission', async () => {
    const user = userEvent.setup()
    renderForm()

    await user.click(screen.getByRole('button', { name: /criar disciplina/i }))

    const nameInput = screen.getByLabelText(/nome da disciplina/i)
    expect(screen.getByRole('alert')).toHaveTextContent(/nome da disciplina é obrigatório/i)
    expect(nameInput).toHaveAttribute('aria-invalid', 'true')
    expect(nameInput).toHaveClass('is-invalid')
    expect(nameInput).toHaveFocus()

    await user.type(nameInput, 'Programação')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(nameInput).not.toHaveClass('is-invalid')
  })

  it('keeps the curriculum inspectable without exposing edit controls in read-only mode', () => {
    renderForm({
      readOnly: true,
      initialData: {
        name: 'Programação',
        room_type: roomTypes[1],
        modules: [{ id: 1, name: 'Fundamentos de programação', code: 'UFCD-PROG-1', hours_total: 2 }],
      },
    })

    expect(screen.getByLabelText(/nome da disciplina/i)).toBeDisabled()
    expect(screen.getByText('Fundamentos de programação')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /criar disciplina/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Guardar alterações' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fechar', exact: true })).toBeEnabled()
    expect(screen.queryByRole('button', { name: /editar fundamentos/i })).not.toBeInTheDocument()
  })

  it('mantém botões de editar e remover lado a lado mesmo com nome de módulo muito longo', () => {
    const { container } = renderForm({
      initialData: {
        name: 'Programação',
        modules: [{ id: 1, name: 'dwadadawdawdawdawdaw', code: '12314', hours_total: 20 }],
      },
    })

    const actionsContainer = container.querySelector('.module-item-card .text-nowrap')
    expect(actionsContainer).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /editar dwadadawdawdawdawdaw/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /remover dwadadawdawdawdawdaw/i })).toBeInTheDocument()
  })

  it('uses the school types and sends the selected type id', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit })

    expect(screen.getByLabelText(/tipo de sala/i)).toHaveValue('11')
    expect(screen.getByRole('option', { name: 'Oficina' })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/tipo de sala/i), { target: { value: '24' } })
    fireEvent.change(screen.getByLabelText(/nome da disciplina/i), { target: { value: 'Cerâmica' } })
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))

    expect(onSubmit).toHaveBeenCalledWith({ name: 'Cerâmica', room_type_id: 24, modules: [] })
  })

  it('anuncia o carregamento e impede submissao enquanto carrega os tipos', () => {
    useRoomTypesMock.mockReturnValue({ data: undefined, isLoading: true, isError: false, refetch: vi.fn() })
    renderForm()

    expect(screen.getByRole('status')).toHaveTextContent(/a carregar tipos de sala/i)
    expect(screen.getByLabelText(/tipo de sala/i)).toBeDisabled()
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveAttribute('aria-describedby', 'room-types-loading')
    expect(screen.getByRole('button', { name: /criar disciplina/i })).toBeDisabled()
  })

  it('anuncia o erro e permite voltar a carregar os tipos', () => {
    const refetch = vi.fn()
    useRoomTypesMock.mockReturnValue({ data: undefined, isLoading: false, isError: true, refetch })
    renderForm()

    expect(screen.getByRole('alert')).toHaveTextContent(/não foi possível carregar os tipos de sala/i)
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText(/tipo de sala/i)).toHaveAttribute('aria-describedby', 'room-types-error')
    fireEvent.click(screen.getByRole('button', { name: /tentar novamente/i }))
    expect(refetch).toHaveBeenCalledOnce()
    expect(screen.getByRole('button', { name: /criar disciplina/i })).toBeDisabled()
  })
})

describe('SubjectForm external code', () => {
  beforeEach(() => {
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
  })

  it('sends the eSchooling code, null when cleared', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit, initialData: { name: 'Matemática', room_type: roomTypes[0], external_code: 'MAT', modules: [] } })
    expect(screen.getByLabelText('Código do eSchooling')).toHaveValue('MAT')
    fireEvent.change(screen.getByLabelText('Código do eSchooling'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))
    expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ external_code: null }))
  })

  it('does not send the code when it did not change', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit })
    fireEvent.change(screen.getByLabelText(/nome da disciplina/i), { target: { value: 'Física' } })
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('external_code')
  })
})

describe('SubjectForm lesson blocks', () => {
  beforeEach(() => {
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
  })

  const field = (name) => screen.getByLabelText(name)
  const technological = () => screen.getByRole('checkbox', { name: 'Disciplina tecnológica' })
  const singleShift = () => screen.getByRole('checkbox', { name: 'Num só turno (manhã ou tarde)' })
  const submitNew = () => fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))

  it('proposes 2, 4, 4 and one shift only in empty fields and takes them back when unchecked', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit })
    fireEvent.change(field(/nome da disciplina/i), { target: { value: 'Redes' } })
    fireEvent.change(field('Máximo de horas seguidas'), { target: { value: '3' } })
    fireEvent.click(technological())
    expect(field('Mínimo de horas seguidas')).toHaveValue(2)
    expect(field('Máximo de horas seguidas')).toHaveValue(3)
    expect(field('Máximo de horas por dia')).toHaveValue(4)
    expect(singleShift()).toBeChecked()

    fireEvent.click(technological())
    expect(field('Mínimo de horas seguidas')).toHaveValue(null)
    expect(field('Máximo de horas seguidas')).toHaveValue(3)
    expect(field('Máximo de horas por dia')).toHaveValue(null)
    expect(singleShift()).not.toBeChecked()
    fireEvent.click(screen.getByRole('checkbox', { name: /^Concentrada/ }))
    submitNew()

    expect(onSubmit).toHaveBeenCalledWith({
      name: 'Redes',
      room_type_id: 11,
      modules: [],
      block_max: 3,
      is_concentrated: true,
    })
  })

  it('shows the stored rules and sends only what changed, null when emptied', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit, initialData: { name: 'Redes', modules: [], is_technological: true, block_min: 2, block_max: 4, block_day_max: 4, block_single_shift: true, is_concentrated: false } })
    expect(technological()).toBeChecked()
    fireEvent.change(field('Máximo de horas por dia'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))

    expect(onSubmit).toHaveBeenCalledWith({ name: 'Redes', room_type_id: 11, modules: [], block_day_max: null })
  })

  it.each([
    ['13', '', /entre 1 e 12/],
    ['4', '2', /mínimo de horas seguidas não pode passar o máximo/],
  ])('rejects minimum %s with maximum %s inside the form', (minimum, maximum, message) => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit })
    fireEvent.change(field(/nome da disciplina/i), { target: { value: 'Redes' } })
    fireEvent.change(field('Mínimo de horas seguidas'), { target: { value: minimum } })
    fireEvent.change(field('Máximo de horas seguidas'), { target: { value: maximum } })
    submitNew()

    expect(screen.getByRole('alert')).toHaveTextContent(message)
    expect(field('Mínimo de horas seguidas')).toHaveFocus()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('shows the error the save returns', async () => {
    renderForm({ onSubmit: vi.fn().mockResolvedValue('Não foi possível guardar.') })
    fireEvent.change(field(/nome da disciplina/i), { target: { value: 'Redes' } })
    submitNew()

    expect(await screen.findByRole('alert')).toHaveTextContent('Não foi possível guardar.')
  })
})

describe('SubjectForm computers', () => {
  beforeEach(() => {
    useRoomTypesMock.mockReturnValue({ data: roomTypes, isLoading: false, isError: false, refetch: vi.fn() })
  })

  it('shows the computers checkbox in the general data with its help and sends it only when changed', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit })
    const general = screen.getByRole('group', { name: 'Dados gerais' })
    const computers = within(general).getByRole('checkbox', { name: 'Precisa de computadores' })
    expect(computers).not.toBeChecked()
    expect(within(general).getByText('Só fica em salas com computadores.')).toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'Blocos de aulas' })).queryByRole('checkbox', { name: 'Precisa de computadores' })).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/nome da disciplina/i), { target: { value: 'Redes' } })
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('requires_computers')

    fireEvent.click(screen.getByRole('checkbox', { name: 'Precisa de computadores' }))
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ requires_computers: true }))

    fireEvent.click(screen.getByRole('checkbox', { name: 'Precisa de computadores' }))
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))
    expect(onSubmit.mock.calls.at(-1)[0]).not.toHaveProperty('requires_computers')
  })

  it('shows a stored mark and sends false only when it is removed', () => {
    const onSubmit = vi.fn()
    renderForm({ onSubmit, initialData: { name: 'Programação', room_type: roomTypes[0], requires_computers: true, modules: [] } })
    const computers = screen.getByRole('checkbox', { name: 'Precisa de computadores' })
    expect(computers).toBeChecked()

    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))
    expect(onSubmit).toHaveBeenCalledWith(expect.not.objectContaining({ requires_computers: false }))

    fireEvent.click(computers)
    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))
    expect(onSubmit).toHaveBeenLastCalledWith(expect.objectContaining({ requires_computers: false }))
  })

  it('disables the computers checkbox in read-only mode', () => {
    renderForm({ readOnly: true, initialData: { name: 'Programação', room_type: roomTypes[0], requires_computers: true, modules: [] } })
    expect(screen.getByRole('checkbox', { name: 'Precisa de computadores' })).toBeDisabled()
  })
})
