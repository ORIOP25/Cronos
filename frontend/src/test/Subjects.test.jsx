import { fireEvent, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import Subjects from '../pages/Subjects'
import { renderWithRouter } from './testUtils'

const NEW_MODULE_WARNING = 'Disciplina atualizada. Os módulos novos não foram marcados nas turmas. Marque-os nas turmas que os vão ter.'

const { useSubjectsMock, useRoomTypesMock, createSubjectMock, updateSubjectMock, blockSettingsMock } = vi.hoisted(() => ({
  useSubjectsMock: vi.fn(),
  useRoomTypesMock: vi.fn(),
  createSubjectMock: vi.fn(),
  updateSubjectMock: vi.fn(),
  blockSettingsMock: vi.fn(),
}))

vi.mock('../features/catalog/data', () => ({
  useSubjects: () => useSubjectsMock(),
  useRoomTypes: () => useRoomTypesMock(),
  useCreateSubject: () => ({ isPending: false, mutateAsync: createSubjectMock }),
  useUpdateSubject: () => ({ isPending: false, mutateAsync: updateSubjectMock }),
  useDeleteSubject: () => ({ isPending: false, mutateAsync: vi.fn() }),
  useUpdateSubjectBlockSettings: () => ({ isPending: false, mutateAsync: blockSettingsMock }),
}))

const existingSubject = {
  id: 1,
  name: 'Programação',
  room_type: { id: 11, name: 'Normal', is_normal: true },
  modules: [{ id: 11, name: 'M1', code: 'C1', hours_total: 25, order: 0 }],
}

const toastRegion = () => within(document.querySelector('[data-rht-toaster]'))

const addModule = (name, hours) => {
  fireEvent.change(screen.getByLabelText(/nome do módulo/i), { target: { value: name } })
  fireEvent.change(screen.getByLabelText('Horas'), { target: { value: hours } })
  fireEvent.click(screen.getByRole('button', { name: 'Adicionar' }))
}

describe('Subjects new-module warning', () => {
  beforeEach(() => {
    useSubjectsMock.mockReturnValue({
      data: [existingSubject],
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    })
    useRoomTypesMock.mockReturnValue({ data: [{ id: 11, name: 'Normal', is_normal: true }], isLoading: false, isError: false, refetch: vi.fn() })
    createSubjectMock.mockReset()
    createSubjectMock.mockResolvedValue({})
    updateSubjectMock.mockReset()
    updateSubjectMock.mockResolvedValue({})
  })

  it('shows exactly one warning when an edit adds a module without an id', async () => {
    renderWithRouter(<Subjects />, { withToaster: true })

    expect(screen.getByRole('columnheader', { name: 'Tipo de sala' })).toBeInTheDocument()
    expect(screen.getByText('Normal')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /editar programação/i }))
    addModule('M2', '30')
    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))

    expect(await toastRegion().findByText(NEW_MODULE_WARNING)).toBeInTheDocument()
    expect(toastRegion().getAllByRole('status')).toHaveLength(1)
    expect(updateSubjectMock).toHaveBeenCalledWith({
      id: 1,
      name: 'Programação',
      room_type_id: 11,
      modules: [
        { id: 11, name: 'M1', code: 'C1', hours_total: 25, order: 0 },
        { name: 'M2', code: '', hours_total: 30, order: 1 },
      ],
    })
  })

  it('keeps the plain toast when the edit only touches existing modules', async () => {
    renderWithRouter(<Subjects />, { withToaster: true })

    fireEvent.click(screen.getByRole('button', { name: /editar programação/i }))
    fireEvent.click(screen.getByRole('button', { name: /editar M1/i }))
    fireEvent.change(screen.getByLabelText(/nome do módulo/i), { target: { value: 'M1 atualizado' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar' }))
    fireEvent.click(screen.getByRole('button', { name: /guardar alterações/i }))

    expect(await toastRegion().findByText('Disciplina atualizada.')).toBeInTheDocument()
    expect(toastRegion().queryByText(/não foram marcados nas turmas/i)).not.toBeInTheDocument()
    expect(toastRegion().getAllByRole('status')).toHaveLength(1)
  })

  it('does not warn when a new subject is created with a module', async () => {
    renderWithRouter(<Subjects />, { withToaster: true })

    fireEvent.click(screen.getByRole('button', { name: /nova disciplina/i }))
    fireEvent.change(screen.getByLabelText(/nome da disciplina/i), { target: { value: 'Matemática' } })
    addModule('M1', '25')
    fireEvent.click(screen.getByRole('button', { name: /criar disciplina/i }))

    expect(await toastRegion().findByText('Disciplina criada.')).toBeInTheDocument()
    expect(toastRegion().queryByText(/não foram marcados nas turmas/i)).not.toBeInTheDocument()
    expect(toastRegion().getAllByRole('status')).toHaveLength(1)
  })
})

const blockSubjects = [
  { id: 1, name: 'Redes', modules: [], is_technological: false, is_concentrated: false, requires_computers: false },
  { id: 2, name: 'Sistemas', modules: [], is_technological: true, is_concentrated: true, requires_computers: true },
  { id: 3, name: 'Português', modules: [], is_technological: false, is_concentrated: false, requires_computers: false },
]

describe('Subjects block settings in batch', () => {
  beforeEach(() => {
    useSubjectsMock.mockReturnValue({ data: blockSubjects, isLoading: false, isError: false, error: null, refetch: vi.fn() })
    useRoomTypesMock.mockReturnValue({ data: [], isLoading: false, isError: false, refetch: vi.fn() })
    blockSettingsMock.mockReset()
    blockSettingsMock.mockResolvedValue([])
  })

  const choose = async (action) => {
    fireEvent.click(screen.getByRole('button', { name: 'Marcar' }))
    fireEvent.click(await screen.findByRole('button', { name: action }))
    return screen.findByRole('dialog')
  }

  it('selects what matches the search and marks it as technological in one request', async () => {
    renderWithRouter(<Subjects />, { withToaster: true })
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: 's' } })
    fireEvent.change(screen.getByLabelText('Marca'), { target: { value: 'not-technological' } })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar todos' }))
    const dialog = await choose('Marcar como tecnológicas')
    expect(dialog).toHaveTextContent('2 disciplinas')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Aplicar' }))

    expect(await toastRegion().findByText('2 disciplinas atualizadas.')).toBeInTheDocument()
    expect(blockSettingsMock).toHaveBeenCalledOnce()
    expect(blockSettingsMock).toHaveBeenCalledWith({
      subject_ids: [1, 3],
      is_technological: true,
      block_min: 2,
      block_max: 4,
      block_day_max: 4,
      block_single_shift: true,
    })
    expect(screen.queryByRole('region', { name: 'Ações da seleção' })).not.toBeInTheDocument()
  })

  it.each([
    ['Marcar como concentradas', { is_concentrated: true }],
    ['Retirar a marca concentrada', { is_concentrated: false }],
    ['Marcar que precisam de computadores', { requires_computers: true }],
    ['Retirar a marca de computadores', { requires_computers: false }],
  ])('%s sends only that change', async (action, changes) => {
    renderWithRouter(<Subjects />, { withToaster: true })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar Sistemas' }))
    const dialog = await choose(action)
    expect(dialog).toHaveTextContent('1 disciplina')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Aplicar' }))

    await toastRegion().findByText('1 disciplina atualizada.')
    expect(blockSettingsMock).toHaveBeenCalledWith({ subject_ids: [2], ...changes })
  })

  it('Retirar a marca tecnológica also clears the block rules and says so', async () => {
    renderWithRouter(<Subjects />, { withToaster: true })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar Sistemas' }))
    const dialog = await choose('Retirar a marca tecnológica')
    expect(dialog).toHaveTextContent('Deixam de ser tecnológicas e ficam sem regras de blocos.')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Aplicar' }))

    await toastRegion().findByText('1 disciplina atualizada.')
    expect(blockSettingsMock).toHaveBeenCalledWith({
      subject_ids: [2],
      is_technological: false,
      block_min: null,
      block_max: null,
      block_day_max: null,
      block_single_shift: false,
    })
  })

  it('shows the marks and says when no subject matches', () => {
    renderWithRouter(<Subjects />)
    const row = screen.getByRole('checkbox', { name: 'Selecionar Sistemas' }).closest('tr')
    expect(within(row).getByText('Tecnológica')).toBeInTheDocument()
    expect(within(row).getByText('Concentrada')).toBeInTheDocument()
    expect(within(row).getByText('Computadores')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: 'portugues' } })
    expect(screen.getByRole('checkbox', { name: 'Selecionar Português' })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Procurar'), { target: { value: 'zzz' } })
    expect(screen.getByText('Nenhuma disciplina corresponde à procura.')).toBeInTheDocument()
  })

  it('filters the subjects that need or do not need computers', () => {
    renderWithRouter(<Subjects />)
    fireEvent.change(screen.getByLabelText('Marca'), { target: { value: 'computers' } })
    expect(screen.getByRole('checkbox', { name: 'Selecionar Sistemas' })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: 'Selecionar Redes' })).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Marca'), { target: { value: 'not-computers' } })
    expect(screen.getByRole('checkbox', { name: 'Selecionar Redes' })).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Selecionar Português' })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: 'Selecionar Sistemas' })).not.toBeInTheDocument()
  })
})
