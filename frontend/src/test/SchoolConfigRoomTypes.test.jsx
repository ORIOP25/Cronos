import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import apiClient from '../apiClient'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders } from './testUtils'
import SchoolConfig from '../pages/SchoolConfig'

vi.mock('../apiClient', () => ({
  default: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { withCredentials: true },
  },
  setClerkTokenGetter: vi.fn(),
}))

const NORMAL = { id: 11, name: 'Normal', is_normal: true, room_count: 3, subject_count: 2 }
const LAB = { id: 18, name: 'Laboratório', is_normal: false, room_count: 2, subject_count: 1 }
const WORKSHOP = { id: 24, name: 'Oficina', is_normal: false, room_count: 1, subject_count: 0 }

const apiError = (status, detail) => Object.assign(new Error('Request failed'), {
  response: { status, data: { detail } },
})

let roomTypes
let roomTypeReads

const mockApi = () => {
  roomTypeReads = 0
  apiClient.get.mockImplementation((url) => {
    if (url === '/room-types/') {
      roomTypeReads += 1
      return Promise.resolve(roomTypes)
    }
    if (url === '/school/settings/') return Promise.resolve({})
    return Promise.resolve([])
  })
}

const openRoomTypesTab = async () => {
  const view = renderWithProviders(<SchoolConfig />, { withToaster: true })
  fireEvent.click(screen.getByRole('tab', { name: 'Tipos de sala' }))
  await screen.findByRole('table')
  return view
}

const rowFor = (name) => screen.getByRole('cell', { name }).closest('tr')
const mergeButtonFor = (name) => within(rowFor(name)).getByRole('button', { name: /Mover salas e disciplinas para/ })

describe('SchoolConfig room types merge', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    vi.clearAllMocks()
    roomTypes = [NORMAL, LAB, WORKSHOP]
    mockApi()
  })

  it('offers the merge action for custom types only', async () => {
    await openRoomTypesTab()

    const normalRow = rowFor('Normal')
    expect(within(normalRow).queryByRole('button', { name: /Mover salas e disciplinas para/ })).not.toBeInTheDocument()

    const workshopRow = rowFor('Oficina')
    expect(within(workshopRow).getByRole('button', { name: /Mover salas e disciplinas para/ })).toBeInTheDocument()
    expect(within(workshopRow).getByRole('button', { name: 'Editar Oficina' })).toBeInTheDocument()
    expect(within(workshopRow).getByRole('button', { name: 'Remover Oficina' })).toBeInTheDocument()
  })

  it('moves the source type into the chosen target and refreshes the lists', async () => {
    roomTypes = [WORKSHOP, LAB, NORMAL]
    apiClient.post.mockResolvedValue({
      target: { ...LAB, room_count: 3, subject_count: 1 },
      moved_rooms: 1,
      moved_subjects: 0,
      remove_effect: 'hard_delete',
    })
    const { queryClient } = await openRoomTypesTab()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    fireEvent.click(mergeButtonFor('Oficina'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })

    const select = within(mergePanel).getByLabelText('Mover para o tipo de sala')
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual(['Laboratório', 'Normal'])
    expect(select).toHaveValue('11')
    expect(within(mergePanel).getByText(/o tipo «Oficina» é removido/)).toBeInTheDocument()

    fireEvent.change(select, { target: { value: '18' } })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/room-types/24/merge', { target_id: 18 }))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Mover salas e disciplinas' })).not.toBeInTheDocument())
    expect(await within(document.querySelector('[data-rht-toaster]')).findByText(
      'Salas e disciplinas de Oficina movidas para Laboratório.',
    )).toBeInTheDocument()
    await waitFor(() => expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(
      expect.arrayContaining([
        ['room-types', 'org-a'],
        ['rooms', 'org-a'],
        ['subjects', 'org-a'],
        ['class-subjects', 'org-a'],
        ['scheduler-current-draft', 'org-a'],
        ['scheduler-prevalidation', 'org-a'],
      ]),
    ))
    await waitFor(() => expect(roomTypeReads).toBeGreaterThan(1))
  })

  it('leaves edit mode when the edited type is merged', async () => {
    apiClient.post.mockResolvedValue({
      target: { ...NORMAL, room_count: 4, subject_count: 2 },
      moved_rooms: 1,
      moved_subjects: 0,
      remove_effect: 'hard_delete',
    })
    await openRoomTypesTab()

    fireEvent.click(within(rowFor('Oficina')).getByRole('button', { name: 'Editar Oficina' }))
    expect(screen.getByLabelText('Nome do tipo de sala')).toHaveValue('Oficina')
    expect(screen.getByRole('button', { name: 'Guardar alterações' })).toBeInTheDocument()

    fireEvent.click(mergeButtonFor('Oficina'))
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/room-types/24/merge', { target_id: 11 }))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'Mover salas e disciplinas' })).not.toBeInTheDocument())
    expect(screen.getByLabelText('Nome do tipo de sala')).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Criar tipo de sala' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Guardar alterações' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancelar edição' })).not.toBeInTheDocument()
  })

  it('shows an error alert in the panel when the merge fails', async () => {
    apiClient.post.mockRejectedValue(apiError(500, { code: 'unexpected_error', message: 'technical detail' }))
    await openRoomTypesTab()

    fireEvent.click(mergeButtonFor('Oficina'))
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    expect(await within(mergePanel).findByRole('alert')).toHaveTextContent('Ocorreu um erro inesperado. Tente novamente.')
    expect(screen.getByRole('region', { name: 'Mover salas e disciplinas' })).toBeInTheDocument()
    expect(within(mergePanel).getByLabelText('Mover para o tipo de sala')).toBeInTheDocument()
  })

  it('shows the room-type fixed message when the merge is refused as fixed', async () => {
    apiClient.post.mockRejectedValue(apiError(409, { code: 'room_type_fixed', message: 'technical detail' }))
    await openRoomTypesTab()

    fireEvent.click(mergeButtonFor('Oficina'))
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    expect(await within(mergePanel).findByRole('alert')).toHaveTextContent(
      'O tipo Normal é fixo: não pode mudar de nome nem ser removido.',
    )
  })

  it('shows the room-type not found message when the type no longer exists', async () => {
    apiClient.post.mockRejectedValue(apiError(404, { code: 'resource_not_found', message: 'technical detail' }))
    await openRoomTypesTab()

    fireEvent.click(mergeButtonFor('Oficina'))
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    expect(await within(mergePanel).findByRole('alert')).toHaveTextContent('Tipo de sala não encontrado.')
  })

  it('keeps the generic validation message when the merge is rejected as invalid', async () => {
    apiClient.post.mockRejectedValue(apiError(422, { code: 'validation_error', message: 'technical detail' }))
    await openRoomTypesTab()

    fireEvent.click(mergeButtonFor('Oficina'))
    const mergePanel = await screen.findByRole('region', { name: 'Mover salas e disciplinas' })
    fireEvent.click(within(mergePanel).getByRole('button', { name: 'Mover salas e disciplinas' }))

    expect(await within(mergePanel).findByRole('alert')).toHaveTextContent('Reveja os dados indicados e tente novamente.')
  })
})
