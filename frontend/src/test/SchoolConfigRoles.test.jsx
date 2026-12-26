import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders, renderWithRouter } from './testUtils'
import SchoolConfig from '../pages/SchoolConfig'
import MeetingsSection from '../features/roles/MeetingsSection'

vi.mock('../apiClient', () => ({
  default: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
  },
  setClerkTokenGetter: vi.fn(),
}))

import apiClient from '../apiClient'

const ROLE_TYPE = {
  id: 1,
  organization_id: 1,
  name: 'Direção de turma',
  code: 'DT',
  is_system: true,
  sort_order: 0,
  is_archived: false,
}
const MEETING = {
  id: 9,
  organization_id: 1,
  title: 'Conselho de turma',
  date: '2026-02-02',
  start_time: '10:00:00',
  end_time: '11:00:00',
  building_id: null,
  role_type_id: 1,
  participant_mode: 'LISTED',
  teacher_ids: [5],
  participant_teacher_ids: [5],
}

const apiError = (status, detail) => Object.assign(new Error('Request failed'), {
  response: { status, data: { detail } },
})

function mockApi() {
  apiClient.get.mockImplementation((url) => {
    if (url === '/role-types') return Promise.resolve([ROLE_TYPE])
    if (url === '/role-settings') return Promise.resolve({ role_weeks_per_year: 40, role_margin_percent: 50 })
    if (url === '/meetings') return Promise.resolve([MEETING])
    if (url === '/teachers/') return Promise.resolve([{ id: 5, name: 'Ana Silva' }])
    return Promise.resolve([])
  })
  apiClient.post.mockResolvedValue({})
  apiClient.put.mockResolvedValue({ role_weeks_per_year: 36, role_margin_percent: 25 })
  apiClient.patch.mockResolvedValue({})
  apiClient.delete.mockResolvedValue({ ok: true })
}

async function openRolesTab() {
  const view = renderWithRouter(<SchoolConfig />, { withToaster: true })
  fireEvent.click(screen.getByRole('tab', { name: 'Cargos e reuniões' }))
  await screen.findByRole('heading', { name: 'Tipos de cargo' })
  await screen.findByText('Conselho de turma')
  return view
}

describe('SchoolConfig roles and meetings tab', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 1 })
    vi.clearAllMocks()
    mockApi()
  })

  it('lists role types, saves settings, creates and renames a role type', async () => {
    await openRolesTab()

    const typesSection = screen.getByRole('region', { name: 'Tipos de cargo' })
    expect(within(typesSection).getByRole('cell', { name: 'Direção de turma' })).toBeInTheDocument()
    expect(within(typesSection).getByText('Sistema')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Parâmetros dos cargos' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Reuniões' })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('Semanas por ano'), { target: { value: '36' } })
    fireEvent.change(screen.getByLabelText('Margem que pode ceder às aulas (%)'), { target: { value: '25' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar parâmetros' }))
    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith('/role-settings', {
      role_weeks_per_year: 36,
      role_margin_percent: 25,
    }))

    fireEvent.change(screen.getByLabelText('Nome do tipo de cargo'), { target: { value: 'Biblioteca' } })
    fireEvent.click(screen.getByRole('button', { name: 'Criar tipo de cargo' }))
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/role-types', { name: 'Biblioteca' }))

    fireEvent.click(screen.getByRole('button', { name: 'Editar tipo de cargo Direção de turma' }))
    expect(screen.getByLabelText('Nome do tipo de cargo')).toHaveValue('Direção de turma')
    fireEvent.change(screen.getByLabelText('Nome do tipo de cargo'), { target: { value: 'Direção de turma 2' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(apiClient.patch).toHaveBeenCalledWith('/role-types/1', {
      name: 'Direção de turma 2',
    }))

    fireEvent.click(screen.getByRole('button', { name: 'Editar reunião Conselho de turma' }))
    expect(screen.getByRole('heading', { name: 'Editar reunião' })).toBeInTheDocument()
    expect(screen.getByLabelText('Título')).toHaveValue('Conselho de turma')
    fireEvent.click(screen.getByRole('button', { name: 'Cancelar edição' }))
    expect(screen.getByRole('heading', { name: 'Nova reunião' })).toBeInTheDocument()
  })

  it('shows the server message when a system role type is removed', async () => {
    apiClient.delete.mockRejectedValue(apiError(409, {
      code: 'role_type_fixed',
      message: 'Os tipos de cargo do sistema não podem ser alterados nem removidos.',
    }))
    await openRolesTab()

    fireEvent.click(screen.getByRole('button', { name: 'Remover tipo de cargo Direção de turma' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Os tipos de cargo do sistema não podem ser alterados nem removidos.',
    )
    expect(apiClient.delete).toHaveBeenCalledWith('/role-types/1')
  })

  it('previews the meeting removal before deleting it', async () => {
    apiClient.post.mockImplementation((url) => {
      if (url === '/meetings/preview') {
        return Promise.resolve({
          requires_confirmation: false,
          confirmation_fingerprint: null,
          affected_lessons: [],
          participant_teacher_ids: [5],
          message: 'Eliminar uma reunião não repõe aulas. Nenhuma aula será retirada do horário.',
        })
      }
      return Promise.resolve({})
    })
    await openRolesTab()

    fireEvent.click(screen.getByRole('button', { name: 'Remover reunião Conselho de turma' }))
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledWith('/meetings/preview', {
      operation: 'delete',
      meeting_id: 9,
    }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Eliminar uma reunião não repõe aulas.')
    expect(apiClient.delete).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover' }))
    await waitFor(() => expect(apiClient.delete).toHaveBeenCalledWith('/meetings/9'))
  })

  it('refuses an empty margin instead of saving zero', async () => {
    await openRolesTab()

    fireEvent.change(screen.getByLabelText('Margem que pode ceder às aulas (%)'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar parâmetros' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('A margem tem de estar entre 0 e 100.')
    expect(apiClient.put).not.toHaveBeenCalled()
  })

  it('resets the removal lock when the organization changes during the preview', async () => {
    let previewCalls = 0
    let resolvePreview
    apiClient.post.mockImplementation((url) => {
      if (url === '/meetings/preview') {
        previewCalls += 1
        if (previewCalls === 1) {
          return new Promise((resolve) => { resolvePreview = resolve })
        }
        return Promise.resolve({
          requires_confirmation: false,
          confirmation_fingerprint: null,
          affected_lessons: [],
          participant_teacher_ids: [],
          message: 'Eliminar uma reunião não repõe aulas.',
        })
      }
      return Promise.resolve({})
    })
    const view = renderWithProviders(
      <MeetingsSection meetings={[MEETING]} roleTypes={[ROLE_TYPE]} buildings={[]} teachers={[]} />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Remover reunião Conselho de turma' }))
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledTimes(1))

    setClerkState({ orgId: 2 })
    view.rerender(
      <MeetingsSection meetings={[MEETING]} roleTypes={[ROLE_TYPE]} buildings={[]} teachers={[]} />,
    )
    resolvePreview({
      requires_confirmation: false,
      confirmation_fingerprint: null,
      affected_lessons: [],
      participant_teacher_ids: [],
      message: 'Eliminar uma reunião não repõe aulas.',
    })
    await waitFor(() => expect(screen.getByRole('button', { name: 'Remover reunião Conselho de turma' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Remover reunião Conselho de turma' }))
    await waitFor(() => expect(apiClient.post).toHaveBeenCalledTimes(2))
  })
})
