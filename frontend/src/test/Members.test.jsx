import { describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach } from 'vitest'
import { Route, Routes, useLocation } from 'react-router-dom'
import { renderWithRouter } from './testUtils'
import Members from '../pages/Members'

const { useMembersMock, useTeachersMock, resendMock, updateMock, removeMock, createMemberMock } = vi.hoisted(() => ({ useMembersMock: vi.fn(), useTeachersMock: vi.fn(), resendMock: vi.fn(), updateMock: vi.fn(), removeMock: vi.fn(), createMemberMock: vi.fn() }))

useTeachersMock.mockReturnValue({ data: [], isLoading: false })

function Location() {
  return <output data-testid="members-location">{useLocation().search}</output>
}

vi.mock('../features/members/data', () => {
  const mutation = () => ({
    error: null,
    isPending: false,
    mutate: vi.fn(),
    mutateAsync: vi.fn(),
  })

  return {
    useMembers: () => useMembersMock(),
    useTeachers: (options) => useTeachersMock(options),
    useCreateMember: () => createMemberMock(),
    useUpdateMember: () => ({ mutateAsync: updateMock, isPending: false }),
    useRemoveMember: () => ({ mutateAsync: removeMock, isPending: false }),
    useResendMemberInvitation: () => resendMock(),
    useRestoreMember: mutation,
    useRetryMemberSync: mutation,
  }
})

vi.mock('../features/catalog/data', () => ({
  useSubjects: () => ({ data: [] }),
  useClasses: () => ({ data: [] }),
  useCourses: () => ({ data: [] }),
  useTimeslots: () => ({ data: [] }),
  useBuildings: () => ({ data: [] }),
}))

vi.mock('../features/operations/data', () => ({
  useTeacherAvailability: () => ({ data: null }),
}))

vi.mock('../features/roles/data', () => {
  const mutation = () => ({ isPending: false, mutate: vi.fn(), mutateAsync: vi.fn(), reset: vi.fn() })
  return {
    useTeacherRoles: () => ({ data: [], isLoading: false, isError: false, refetch: vi.fn() }),
    useRoleTypes: () => ({ data: [] }),
    useRoleSettings: () => ({ data: { role_weeks_per_year: 40, role_margin_percent: 50 } }),
    useCreateTeacherRole: mutation,
    useUpdateTeacherRole: mutation,
    useDeleteTeacherRole: mutation,
  }
})

vi.mock('../components/TeacherAvailabilityModal', () => ({
  default: ({ teacher, onClose }) => <div role="dialog">Disponibilidade — {teacher.name} (professor {teacher.id})<button onClick={onClose}>Fechar disponibilidade</button></div>,
}))

describe('Members', () => {
  it('opens administrative availability from the member editor, independently of access', async () => {
    useMembersMock.mockReturnValue({ data: { items: [{ id: 684, teacher_id: 657,
      organization_display_name: 'Professor QA', capabilities: ['teacher'],
      access_status: 'none', lifecycle_status: 'active', teacher_access_mode: 'scheduler_only',
    }] }, isLoading: false, isError: false })
    renderWithRouter(<Members />)
    expect(screen.queryByRole('button', { name: 'Editar disponibilidade' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    await screen.findByRole('dialog')
    expect(screen.getByRole('button', { name: 'Editar disponibilidade' })).toHaveClass('btn-outline-primary')
    expect(screen.getByRole('button', { name: 'Cancelar', exact: true })).toHaveClass('btn-outline-secondary')
    fireEvent.click(screen.getByRole('button', { name: 'Editar disponibilidade' }))
    expect(await screen.findByText('Disponibilidade — Professor QA (professor 657)')).toBeInTheDocument()
  })

  it('shows the Cargos section of the teacher page inside the member editor', async () => {
    useMembersMock.mockReturnValue({ data: { items: [{ id: 684, teacher_id: 657,
      organization_display_name: 'Professor QA', capabilities: ['teacher'],
      access_status: 'none', lifecycle_status: 'active', teacher_access_mode: 'scheduler_only',
      actions: { can_edit: true },
    }] }, isLoading: false, isError: false })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))

    expect(await screen.findByRole('heading', { name: 'Cargos' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Adicionar cargo' })).toBeInTheDocument()
  })

  it('explains an unknown teacher link instead of opening an unidentified grid', () => {
    renderWithRouter(<Members />, { initialEntries: ['/members?teacher_id=684&panel=availability'] })
    expect(screen.getByRole('status')).toHaveTextContent('Professor não encontrado')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
  beforeEach(() => {
    createMemberMock.mockReset().mockReturnValue({ error: null, isPending: false, mutate: vi.fn(), mutateAsync: vi.fn() })
    resendMock.mockReturnValue({ error: null, isPending: false, mutate: vi.fn() })
    updateMock.mockReset().mockResolvedValue({})
    removeMock.mockReset().mockResolvedValue({})
    useMembersMock.mockReturnValue({
      data: { items: [] },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })
  })

  it('shows access action failures inside the member editor', async () => {
    const member = { id: 4, organization_display_name: 'Ana', email: 'ana@example.test',
      capabilities: ['teacher'], access_status: 'pending_invite', lifecycle_status: 'active',
      actions: { can_edit: true, can_resend_invite: true } }
    useMembersMock.mockReturnValue({ data: { items: [member] }, isLoading: false })
    resendMock.mockReturnValue({ error: { response: { status: 409, data: { detail: { code: 'member_sync_error' } } } }, isPending: false, mutate: vi.fn() })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('alert')).toHaveTextContent('O acesso ainda está a ser confirmado. Tente novamente dentro de instantes.')
    expect(within(dialog).getByRole('button', { name: 'Reenviar convite' })).toBeEnabled()
  })

  it('uses the new version after resending without losing unsaved edits', async () => {
    const member = { id: 4, organization_display_name: 'Ana', email: 'ana@example.test', lock_version: 1,
      capabilities: ['teacher'], access_status: 'pending_invite', lifecycle_status: 'active',
      actions: { can_edit: true, can_resend_invite: true } }
    useMembersMock.mockReturnValue({ data: { items: [member] }, isLoading: false })
    resendMock.mockReturnValue({ error: null, isPending: false, mutate: (_id, options) => options.onSuccess({ ...member, lock_version: 2 }) })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Nome'), { target: { value: 'Ana editada' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reenviar convite' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(updateMock).toHaveBeenCalledWith(expect.objectContaining({ organization_display_name: 'Ana editada', lock_version: 2 })))
  })

  it('keeps the original edit version when another change preceded the access action', async () => {
    const member = { id: 4, organization_display_name: 'Ana', email: 'ana@example.test', lock_version: 1,
      capabilities: ['teacher'], access_status: 'pending_invite', lifecycle_status: 'active',
      actions: { can_edit: true, can_resend_invite: true } }
    useMembersMock.mockReturnValue({ data: { items: [member] }, isLoading: false })
    resendMock.mockReturnValue({ error: null, isPending: false, mutate: (_id, options) => options.onSuccess({ ...member, organization_display_name: 'Beatriz', lock_version: 3 }) })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Reenviar convite' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(updateMock).toHaveBeenCalledWith(expect.objectContaining({ lock_version: 1 })))
  })

  it('returns from availability with the unsaved member draft intact', async () => {
    const member = { id: 4, teacher_id: 7, organization_display_name: 'Ana', email: 'ana@example.test', lock_version: 1,
      capabilities: ['teacher'], access_status: 'none', lifecycle_status: 'active', actions: { can_edit: true } }
    useMembersMock.mockReturnValue({ data: { items: [member] }, isLoading: false })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Nome'), { target: { value: 'Ana editada' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Editar disponibilidade' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Fechar disponibilidade' }))
    expect(await screen.findByLabelText('Nome')).toHaveValue('Ana editada')
  })

  it('closes the member editor after confirmed removal', async () => {
    const member = { id: 4, organization_display_name: 'Ana', email: 'ana@example.test', lock_version: 1,
      capabilities: ['teacher'], access_status: 'none', lifecycle_status: 'active', remove_effect: 'hard_delete',
      actions: { can_edit: true, can_remove: true } }
    useMembersMock.mockReturnValue({ data: { items: [member] }, isLoading: false })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remover membro' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Remover', exact: true }))
    await waitFor(() => expect(removeMock).toHaveBeenCalledWith(4))
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Editar membro' })).not.toBeInTheDocument())
  })

  it('labels the archive filter and lets its visible label toggle it', () => {
    renderWithRouter(<Members />)
    const filter = screen.getByRole('checkbox', { name: 'Mostrar arquivados' })
    expect(filter).not.toBeChecked()
    fireEvent.click(screen.getByText('Mostrar arquivados', { exact: true }))
    expect(filter).toBeChecked()
  })

  it('exposes the member form controls through their visible labels', async () => {
    renderWithRouter(<Members />)

    fireEvent.click(screen.getByRole('button', { name: /adicionar membro/i }))

    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByRole('textbox', { name: 'Nome' })).toBeEnabled()
    expect(within(dialog).getByRole('textbox', { name: 'Email' })).toBeEnabled()
    expect(within(dialog).getByRole('combobox', { name: 'Tipo de membro' })).toBeEnabled()
    expect(within(dialog).getByRole('combobox', { name: 'Acesso do professor' })).toBeEnabled()
  })

  it('keeps unavailable access actions out of the team table', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 7,
          organization_display_name: 'Ana Silva',
          email: 'ana@example.test',
          capabilities: ['teacher'],
          teacher_access_mode: 'platform',
          subject_ids: [],
          access_status: 'active',
          lifecycle_status: 'active',
          can_resend_invitation: false,
          can_retry_sync: false,
          can_restore: false,
          lock_version: 1,
        }],
      },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })

    renderWithRouter(<Members />)

    for (const description of ['Reenviar convite', 'Tentar confirmar o acesso novamente', 'Restaurar membro']) {
      expect(screen.queryByTitle(description)).not.toBeInTheDocument()
    }
    expect(screen.getAllByRole('button', { name: 'Editar membro' })).toHaveLength(1)
  })

  it('maps provider error categories to local neutral copy', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 8,
          organization_display_name: 'Ana Silva',
          email: 'ana@example.test',
          capabilities: ['teacher'],
          teacher_access_mode: 'platform',
          subject_ids: [],
          access_status: 'sync_error',
          lifecycle_status: 'active',
          provider_state: 'unconfirmed',
          access_error_category: 'provider_role_mismatch',
          access_error_safe_message: 'Clerk role does not match the expected local access.',
          can_resend_invitation: false,
          can_retry_sync: true,
          can_restore: false,
          lock_version: 1,
        }],
      },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })

    renderWithRouter(<Members />)

    expect(screen.getByText('Os dados de acesso precisam de ser confirmados.')).toBeInTheDocument()
    expect(screen.queryByText('Clerk role does not match the expected local access.')).toBeNull()
    expect(screen.queryByText('Fornecedor por confirmar')).toBeNull()
  })

  it('places the import and new member actions in the page header', () => {
    renderWithRouter(<Members />)

    const actions = screen.getByRole('group', { name: 'Ações da página' })
    expect(within(actions).getByRole('button', { name: 'Importar CSV' })).toBeInTheDocument()
    expect(within(actions).getByRole('button', { name: /adicionar membro/i })).toHaveAttribute('data-tutorial-target', 'new-member')
  })

  it('labels the competencies picker and keeps its legend visible', async () => {
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: /adicionar membro/i }))
    const dialog = await screen.findByRole('dialog')

    expect(within(dialog).getByRole('group', { name: 'Competências' })).toBeInTheDocument()
    expect(within(dialog).getByText('Sem competências registadas.')).toBeInTheDocument()
  })

  it('hides the modal close button while saving a new member', async () => {
    createMemberMock.mockReturnValue({ error: null, isPending: true, mutate: vi.fn(), mutateAsync: vi.fn() })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: /adicionar membro/i }))
    const dialog = await screen.findByRole('dialog')

    expect(dialog.querySelector('.btn-close')).toBeNull()
    expect(within(dialog).getByRole('button', { name: 'Cancelar' })).toBeDisabled()
  })

  it('describes the member in the row edit button without changing its exact name', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 41, organization_display_name: 'Ana Silva', email: 'ana@example.test',
          capabilities: ['teacher'], access_status: 'active', lifecycle_status: 'active',
          actions: { can_edit: true },
        }],
      },
      isLoading: false, isError: false, error: null, refetch: vi.fn(),
    })
    renderWithRouter(<Members />)

    const edit = screen.getByRole('button', { name: 'Editar membro' })
    expect(edit).toHaveAttribute('aria-label', 'Editar membro')
    expect(edit).toHaveAttribute('aria-description', 'Editar Ana Silva')
  })

  it('renders the default life and access states as plain muted text', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 42, organization_display_name: 'Ana Silva', email: 'ana@example.test',
          capabilities: ['teacher'], access_status: 'active', lifecycle_status: 'active',
          actions: { can_edit: true },
        }],
      },
      isLoading: false, isError: false, error: null, refetch: vi.fn(),
    })
    renderWithRouter(<Members />)

    const row = screen.getByRole('row', { name: /Ana Silva/ })
    expect(within(row).getByText('Ativo').closest('.badge')).toBeNull()
    expect(within(row).getByText('Com acesso').closest('.badge')).toBeNull()
  })

  it('keeps badges for exception states', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 43, organization_display_name: 'Bia Silva', email: 'bia@example.test',
          capabilities: ['teacher'], access_status: 'pending_invite', lifecycle_status: 'archived',
          actions: {},
        }],
      },
      isLoading: false, isError: false, error: null, refetch: vi.fn(),
    })
    renderWithRouter(<Members />)

    const row = screen.getByRole('row', { name: /Bia Silva/ })
    expect(within(row).getByText('Arquivado').closest('.badge')).not.toBeNull()
    expect(within(row).getByText('Convite pendente').closest('.badge')).not.toBeNull()
  })

  it('restores the search, status and archive filters from the URL', () => {
    renderWithRouter(<><Members /><Location /></>, {
      initialEntries: ['/members?q=ana&status=pending_invite&archived=1'],
    })

    expect(screen.getByRole('textbox', { name: 'Pesquisar equipa' })).toHaveValue('ana')
    expect(screen.getByRole('combobox', { name: 'Filtrar equipa por estado' })).toHaveValue('pending_invite')
    expect(screen.getByRole('checkbox', { name: 'Mostrar arquivados' })).toBeChecked()

    fireEvent.change(screen.getByRole('textbox', { name: 'Pesquisar equipa' }), { target: { value: 'bia' } })
    expect(screen.getByTestId('members-location')).toHaveTextContent('q=bia')
    fireEvent.change(screen.getByRole('combobox', { name: 'Filtrar equipa por estado' }), { target: { value: 'all' } })
    expect(screen.getByTestId('members-location')).not.toHaveTextContent('status=')
    fireEvent.click(screen.getByRole('checkbox', { name: 'Mostrar arquivados' }))
    expect(screen.getByTestId('members-location')).not.toHaveTextContent('archived=')
  })

  it('keeps the active filters when opening availability', async () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 44, teacher_id: 7, organization_display_name: 'Ana Silva', email: 'ana@example.test',
          capabilities: ['teacher'], access_status: 'active', lifecycle_status: 'active',
          actions: { can_edit: true },
        }],
      },
      isLoading: false, isError: false, error: null, refetch: vi.fn(),
    })
    renderWithRouter(<><Members /><Location /></>, {
      initialEntries: ['/members?q=ana&status=active&archived=1'],
    })

    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Editar disponibilidade' }))

    const location = screen.getByTestId('members-location')
    expect(location).toHaveTextContent('q=ana')
    expect(location).toHaveTextContent('status=active')
    expect(location).toHaveTextContent('archived=1')
    expect(location).toHaveTextContent('panel=availability')
  })

  it('shows the rule badges next to the teaching label', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 9,
          teacher_id: 7,
          organization_display_name: 'Ana Silva',
          email: 'ana@example.test',
          capabilities: ['teacher'],
          teacher_access_mode: 'platform',
          subject_ids: [],
          access_status: 'active',
          lifecycle_status: 'active',
          lock_version: 1,
          teacher_presence: { lunch_required: false, minimum_hours: 3, max_gap_hours: 1 },
        }],
      },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })

    renderWithRouter(<Members />)

    expect(screen.getByText('Professor')).toBeInTheDocument()
    expect(screen.getByText('Sem almoço')).toBeInTheDocument()
    expect(screen.getByText('Mín. 3h · máx. sem aulas: 1h')).toBeInTheDocument()
  })

  it('hides the rule badges for the default rule', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 10,
          teacher_id: 8,
          organization_display_name: 'Bruno Costa',
          email: 'bruno@example.test',
          capabilities: ['teacher'],
          teacher_access_mode: 'platform',
          subject_ids: [],
          access_status: 'active',
          lifecycle_status: 'active',
          lock_version: 1,
          teacher_presence: { lunch_required: true, minimum_hours: null, max_gap_hours: null },
        }],
      },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })

    renderWithRouter(<Members />)

    expect(screen.queryByText('Sem almoço')).not.toBeInTheDocument()
    expect(screen.queryByText(/Mín\./)).not.toBeInTheDocument()
  })
})

it('only allows removable members to be selected for bulk removal', async () => {
  const member = { id: 4, organization_display_name: 'Ana', email: 'ana@example.test', capabilities: [], access_status: 'none', lifecycle_status: 'active', actions: { can_remove: true } }
  useMembersMock.mockReturnValue({ data: { items: [member, { ...member, id: 5, organization_display_name: 'Bia', actions: { can_remove: false } }] }, isLoading: false })
  renderWithRouter(<Members />)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Selecionar Ana' }))
  expect(screen.getByRole('checkbox', { name: 'Selecionar Bia' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: /remover selecionados/i }))
  fireEvent.click(screen.getByRole('button', { name: 'Remover' }))
  await waitFor(() => expect(removeMock).toHaveBeenCalledWith(4))
  expect(removeMock).not.toHaveBeenCalledWith(5)
})

describe('Members: a teacher without an email', () => {
  const noEmailTeacher = {
    id: 21, teacher_id: 5, organization_display_name: 'Rui Sem Email', email: null, process_number: '00123',
    capabilities: ['teacher'], teacher_access_mode: 'scheduler_only', subject_ids: [],
    access_status: 'none', lifecycle_status: 'active', lock_version: 3, actions: { can_edit: true },
  }

  beforeEach(() => {
    updateMock.mockReset().mockResolvedValue({})
    useMembersMock.mockReturnValue({ data: { items: [noEmailTeacher] }, isLoading: false, isError: false })
  })

  it('lists the process number and "Sem acesso", and is found by the number', () => {
    renderWithRouter(<Members />)
    const row = screen.getByRole('row', { name: /Rui Sem Email/ })
    expect(within(row).getByText('00123')).toBeInTheDocument()
    expect(within(row).getByText('Sem acesso')).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('Pesquisar por nome, email ou nº de processo'), { target: { value: '0012' } })
    expect(screen.getByRole('row', { name: /Rui Sem Email/ })).toBeInTheDocument()
  })

  it('edits the process number and sends it with the member', async () => {
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Número de processo' }), { target: { value: '00456' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(updateMock).toHaveBeenCalledWith(expect.objectContaining({ id: 21, process_number: '00456', email: '' })))
  })

  it('does not let a member that has an email save with the email blanked', async () => {
    useMembersMock.mockReturnValue({ data: { items: [{ ...noEmailTeacher, email: 'rui@example.test' }] }, isLoading: false, isError: false })
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByLabelText('Email'), { target: { value: '' } })

    expect(within(dialog).getByText('Não é possível retirar o email a quem já o tem.')).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Guardar alterações' })).toBeDisabled()
  })

  it('asks for the email before giving platform access, then sends it for the same member', async () => {
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: 'Editar membro' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.change(within(dialog).getByRole('combobox', { name: 'Acesso do professor' }), { target: { value: 'platform' } })
    expect(within(dialog).getByText('Indique o email para dar acesso a este professor.')).toBeInTheDocument()
    const save = within(dialog).getByRole('button', { name: 'Guardar alterações' })
    expect(save).toBeDisabled()
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Email' }), { target: { value: 'rui@example.test' } })
    expect(save).toBeEnabled()
    fireEvent.click(save)
    await waitFor(() => expect(updateMock).toHaveBeenCalledWith(expect.objectContaining({
      id: 21, email: 'rui@example.test', teacher_access_mode: 'platform', process_number: '00123',
    })))
  })
})

describe('Members empty-state colSpan, SPA import navigation, and PT-PT label', () => {
  beforeEach(() => {
    useMembersMock.mockReturnValue({
      data: { items: [] },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })
  })

  it('matches the empty-state cell colSpan to the table column count with and without selection column', () => {
    const first = renderWithRouter(<Members />)
    const headerCount = screen.getAllByRole('columnheader').length
    const emptyCell = screen.getByText('Adicione o primeiro membro da equipa.').closest('td')
    expect(emptyCell).toHaveAttribute('colspan', String(headerCount))
    first.unmount()

    renderWithRouter(<Members readOnly />)
    const readOnlyHeaderCount = screen.getAllByRole('columnheader').length
    const readOnlyEmptyCell = screen.getByText('Adicione o primeiro membro da equipa.').closest('td')
    expect(readOnlyEmptyCell).toHaveAttribute('colspan', String(readOnlyHeaderCount))
  })

  it('navigates to CSV import via SPA router instead of a full-page link', () => {
    function ImportsDestination() {
      const location = useLocation()
      return <div data-testid="imports-destination">{`${location.pathname}${location.search}`}</div>
    }

    renderWithRouter(
      <Routes>
        <Route path="/members" element={<Members />} />
        <Route path="/imports" element={<ImportsDestination />} />
      </Routes>,
      { initialEntries: ['/members'] },
    )

    const importBtn = screen.getByRole('button', { name: 'Importar CSV' })
    expect(importBtn.tagName).toBe('BUTTON')
    fireEvent.click(importBtn)
    expect(screen.getByTestId('imports-destination')).toHaveTextContent('/imports?resource=teachers')
  })

  it('uses the accented PT-PT label "Com acesso à plataforma" in the member form', async () => {
    renderWithRouter(<Members />)
    fireEvent.click(screen.getByRole('button', { name: /adicionar membro/i }))
    const dialog = await screen.findByRole('dialog')
    const select = within(dialog).getByRole('combobox', { name: 'Acesso do professor' })
    expect(within(select).getByRole('option', { name: 'Com acesso à plataforma' })).toBeInTheDocument()
  })
})

describe('Members availability teacher loading', () => {
  beforeEach(() => {
    useMembersMock.mockReturnValue({
      data: { items: [] },
      error: null,
      isError: false,
      isLoading: false,
      refetch: vi.fn(),
    })
    useTeachersMock.mockReset().mockReturnValue({ data: [], isLoading: false })
  })

  it('loads teachers only when the availability panel is open', () => {
    const first = renderWithRouter(<Members />)
    expect(useTeachersMock).toHaveBeenLastCalledWith({ enabled: false })
    first.unmount()

    renderWithRouter(<Members />, {
      initialEntries: ['/members?teacher_id=657&panel=availability'],
    })
    expect(useTeachersMock).toHaveBeenLastCalledWith({ enabled: true })
  })

  it('does not claim a teacher is missing while the teacher list is still loading', () => {
    useTeachersMock.mockReturnValue({ data: undefined, isLoading: true })

    renderWithRouter(<Members />, {
      initialEntries: ['/members?teacher_id=657&panel=availability'],
    })

    expect(screen.queryByText(/Professor não encontrado/)).not.toBeInTheDocument()
  })

  it('opens the panel from the member teacher while the teacher list is loading', () => {
    useMembersMock.mockReturnValue({
      data: {
        items: [{
          id: 684,
          teacher_id: 657,
          organization_display_name: 'Professor QA',
          capabilities: ['teacher'],
          access_status: 'none',
          lifecycle_status: 'active',
          teacher_access_mode: 'scheduler_only',
        }],
      },
      isLoading: false,
      isError: false,
    })
    useTeachersMock.mockReturnValue({ data: undefined, isLoading: true })

    renderWithRouter(<Members />, {
      initialEntries: ['/members?teacher_id=657&panel=availability'],
    })

    expect(screen.getByRole('dialog')).toHaveTextContent('Disponibilidade — Professor QA (professor 657)')
  })
})
