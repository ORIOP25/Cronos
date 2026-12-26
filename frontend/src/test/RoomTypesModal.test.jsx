import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import apiClient from '../apiClient'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders, renderWithRouter } from './testUtils'
import RoomTypesModal from '../components/RoomTypesModal'
import Rooms from '../pages/Rooms'

vi.mock('../apiClient', () => ({
  default: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
  },
}))

const NORMAL = { id: 11, name: 'Normal', is_normal: true, room_count: 3, subject_count: 2 }
const WORKSHOP = { id: 24, name: 'Oficina', is_normal: false, room_count: 1, subject_count: 0 }

const apiError = (status, detail) => Object.assign(new Error('Request failed'), {
  response: { status, data: { detail } },
})

const renderModal = () => renderWithProviders(<RoomTypesModal onClose={vi.fn()} />)

const rowFor = (name) => screen.getByRole('cell', { name }).closest('tr')

describe('RoomTypesModal', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    vi.clearAllMocks()
    apiClient.get.mockResolvedValue([NORMAL, WORKSHOP])
    apiClient.post.mockResolvedValue({ id: 30, name: 'Oficina', is_normal: false, room_count: 0, subject_count: 0 })
    apiClient.patch.mockResolvedValue({ ...WORKSHOP, name: 'Oficina Técnica' })
    apiClient.delete.mockResolvedValue({ message: 'Tipo de sala removido com sucesso', remove_effect: 'hard_delete' })
  })

  it('shows Normal as fixed without actions and offers edit and remove for custom types', async () => {
    renderModal()

    const normalRow = within(await screen.findByRole('table')).getByText('Normal').closest('tr')
    expect(within(normalRow).getByText('Fixo')).toBeInTheDocument()
    expect(within(normalRow).queryByRole('button')).not.toBeInTheDocument()

    const workshopRow = rowFor('Oficina')
    expect(within(workshopRow).getByRole('button', { name: 'Editar Oficina' })).toBeInTheDocument()
    expect(within(workshopRow).getByRole('button', { name: 'Remover Oficina' })).toBeInTheDocument()
  })

  it('creates a type by name with POST and refreshes the list', async () => {
    apiClient.get
      .mockResolvedValueOnce([NORMAL, WORKSHOP])
      .mockResolvedValueOnce([NORMAL, WORKSHOP, { id: 30, name: 'Oficina Nova', is_normal: false, room_count: 0, subject_count: 0 }])
    renderModal()
    await screen.findByRole('table')

    fireEvent.change(screen.getByLabelText('Nome do tipo de sala'), { target: { value: 'Oficina Nova' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de sala' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/room-types/', { name: 'Oficina Nova' }))
    expect(await screen.findByRole('cell', { name: 'Oficina Nova' })).toBeInTheDocument()
    expect(apiClient.get).toHaveBeenCalledTimes(2)
  })

  it('shows the duplicate-name message when the server refuses a new type', async () => {
    apiClient.post.mockRejectedValue(apiError(409, { code: 'room_type_name_taken', message: 'technical detail' }))
    renderModal()
    await screen.findByRole('table')

    fireEvent.change(screen.getByLabelText('Nome do tipo de sala'), { target: { value: 'oficina' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de sala' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(/^Já existe um tipo de sala com este nome\.$/)
    expect(screen.getByLabelText('Nome do tipo de sala')).toHaveAttribute('aria-invalid', 'true')
  })

  it('renames a custom type with PATCH', async () => {
    renderModal()
    await screen.findByRole('table')

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: 'Editar Oficina' }))
    const input = screen.getByLabelText('Nome do tipo de sala')
    expect(input).toHaveValue('Oficina')
    fireEvent.change(input, { target: { value: 'Oficina Técnica' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith('/room-types/24', { name: 'Oficina Técnica' }))
  })

  it('shows the fixed-type message when the server refuses a rename', async () => {
    apiClient.patch.mockRejectedValue(apiError(409, { code: 'room_type_fixed', message: 'technical detail' }))
    renderModal()
    await screen.findByRole('table')

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: 'Editar Oficina' }))
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'O tipo Normal é fixo: não pode mudar de nome nem ser removido.',
    )
  })

  it('names the rooms and subjects that block the removal of a type in use', async () => {
    apiClient.delete.mockRejectedValue(apiError(409, {
      code: 'resource_in_use',
      message: 'technical detail',
      context: { rooms: ['C4', 'Lab 2'], subjects: ['Oficina I'] },
    }))
    renderModal()
    await screen.findByRole('table')

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: 'Remover Oficina' }))
    fireEvent.click(screen.getByRole('button', { name: 'Remover' }))

    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith('/room-types/24'))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Este tipo é usado por: salas C4 e Lab 2; disciplinas Oficina I. Mude-lhes o tipo primeiro.',
    )
  })

  it('does not call the API for an empty name and explains the length limit', async () => {
    renderModal()
    await screen.findByRole('table')

    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de sala' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Escreva um nome de tipo com até 60 caracteres.')
    expect(apiClient.post).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('Nome do tipo de sala'), { target: { value: 'x'.repeat(61) } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de sala' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Escreva um nome de tipo com até 60 caracteres.')
    expect(apiClient.post).not.toHaveBeenCalled()
  })

  it('disables Voltar à sala while a merge is pending', async () => {
    apiClient.post.mockReturnValue(new Promise(() => {}))
    renderWithProviders(<RoomTypesModal embedded onClose={vi.fn()} />)
    await screen.findByRole('table')

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: /Mover salas e disciplinas para/ }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/room-types/24/merge', { target_id: 11 }))
    expect(screen.getByRole('button', { name: 'Voltar à sala' })).toBeDisabled()
  })

  it('confirms removal inline without stacking a second dialog in modal mode', async () => {
    renderModal()
    await screen.findByRole('table')

    const dialog = screen.getByRole('dialog')
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(dialog.getAttribute('aria-labelledby')).not.toBe('room-types-title')

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: 'Remover Oficina' }))

    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(document.querySelectorAll('.modal.show')).toHaveLength(1)
    expect(within(dialog).getByText(/Remover o tipo Oficina\?/)).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Voltar' }))
    expect(await screen.findByRole('table')).toBeInTheDocument()
    expect(apiClient.delete).not.toHaveBeenCalled()

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: 'Remover Oficina' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover', exact: true }))

    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith('/room-types/24'))
  })

  it('runs merge inline without stacking a second dialog in modal mode', async () => {
    apiClient.post.mockResolvedValue({
      target: { ...NORMAL, room_count: 4, subject_count: 2 },
      moved_rooms: 1,
      moved_subjects: 0,
      remove_effect: 'hard_delete',
    })
    renderModal()
    await screen.findByRole('table')

    const dialog = screen.getByRole('dialog')
    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: /Mover salas e disciplinas para/ }))

    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(document.querySelectorAll('.modal.show')).toHaveLength(1)
    expect(within(dialog).getByLabelText('Mover para o tipo de sala')).toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Voltar' }))
    expect(await screen.findByRole('table')).toBeInTheDocument()
    expect(apiClient.post).not.toHaveBeenCalled()

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: /Mover salas e disciplinas para/ }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mover salas e disciplinas' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/room-types/24/merge', { target_id: 11 }))
  })

  it('hides the modal header close button while a merge is pending', async () => {
    apiClient.post.mockReturnValue(new Promise(() => {}))
    renderModal()
    await screen.findByRole('table')

    const dialog = screen.getByRole('dialog')
    expect(dialog.querySelector('.btn-close')).not.toBeNull()

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: /Mover salas e disciplinas para/ }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Mover salas e disciplinas' }))

    await waitFor(() => expect(dialog.querySelector('.btn-close')).toBeNull())
  })

  it('manages existing types inside the room form and returns without losing the room draft', async () => {
    apiClient.get.mockImplementation((url) => Promise.resolve(url === '/rooms/' ? [] : [NORMAL, WORKSHOP]))
    renderWithRouter(<Rooms />)

    expect(screen.queryByRole('button', { name: 'Tipos de sala' })).not.toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Nova sala' }))
    fireEvent.change(screen.getByLabelText('Nome da sala'), { target: { value: 'Sala rascunho' } })
    fireEvent.click(await screen.findByRole('button', { name: 'Gerir tipos existentes' }))

    expect(await screen.findByRole('heading', { name: 'Tipos de sala' })).toBeInTheDocument()
    expect(await screen.findByRole('cell', { name: 'Oficina' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Voltar à sala' }))
    expect(screen.getByLabelText('Nome da sala')).toHaveValue('Sala rascunho')
  })
})
