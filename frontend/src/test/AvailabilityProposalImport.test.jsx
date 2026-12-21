import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AvailabilityProposalImport from '../features/imports/AvailabilityProposalImport'
import { renderWithRouter } from './testUtils'

const mocks = vi.hoisted(() => ({ validate: vi.fn(), commit: vi.fn() }))

vi.mock('../ApiClientContext', () => ({ useApiClient: () => ({}) }))

vi.mock('../features/imports/data', async () => {
  const actual = await vi.importActual('../features/imports/data')
  return {
    ...actual,
    useValidateAvailabilityProposals: () => ({ mutateAsync: mocks.validate, isPending: false }),
    useCommitAvailabilityProposals: () => ({ mutateAsync: mocks.commit, isPending: false }),
  }
})

function proposalFile() {
  return new File([new Uint8Array([1, 2, 3])], 'propostas.xlsx', {
    type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  })
}

function preview(overrides = {}) {
  return {
    can_commit: true,
    counts: {
      proposals: 1,
      teachers: 1,
      lessons: 2,
      extras: 1,
      roles: 0,
      full_days: 0,
      total_mode: 0,
      replaced: 0,
    },
    questions: [],
    issues: [],
    ...overrides,
  }
}

function renderPanel(file = proposalFile()) {
  return renderWithRouter(
    <AvailabilityProposalImport file={file} onRemove={vi.fn()} onLockChange={vi.fn()} />,
    { initialEntries: ['/imports'], withToaster: true },
  )
}

describe('availability proposals workbook import', () => {
  beforeEach(() => {
    mocks.validate.mockReset()
    mocks.commit.mockReset()
  })

  it('blocks Importar disponibilidade until a tie question is answered and sends the answer in both bodies', async () => {
    const file = proposalFile()
    mocks.validate
      .mockResolvedValueOnce(
        preview({
          can_commit: false,
          questions: [
            {
              teacher_id: 'P001',
              teacher_name: 'Ana Exemplo',
              options: [
                { proposal_id: 'P1', lessons: 2, extras: 0, roles: 0 },
                { proposal_id: 'P2', lessons: 1, extras: 1, roles: 0 },
              ],
            },
          ],
        }),
      )
      .mockResolvedValueOnce(preview({ can_commit: true, questions: [] }))
    mocks.commit.mockResolvedValue({
      import_id: 7,
      changed_teachers: 1,
      counts: preview().counts,
      warnings: [],
      message: 'Disponibilidade importada.',
    })
    const user = userEvent.setup()
    renderPanel(file)

    const button = await screen.findByRole('button', { name: 'Importar disponibilidade' })
    await waitFor(() => expect(mocks.validate).toHaveBeenCalledWith({ file, answers: [] }))
    expect(button).toBeDisabled()
    expect(screen.getByText('Propostas: 1')).toBeInTheDocument()
    expect(screen.getByText('Aulas: 2')).toBeInTheDocument()
    expect(screen.getByText('Adicionais: 1')).toBeInTheDocument()
    expect(screen.getByText('Cargos: 0')).toBeInTheDocument()

    await user.click(screen.getByLabelText(/Proposta P2/))

    await waitFor(() =>
      expect(mocks.validate).toHaveBeenLastCalledWith({
        file,
        answers: [{ teacher_id: 'P001', proposal_id: 'P2' }],
      }),
    )
    await waitFor(() => expect(button).toBeEnabled())

    await user.click(button)

    await waitFor(() =>
      expect(mocks.commit).toHaveBeenCalledWith({
        file,
        answers: [{ teacher_id: 'P001', proposal_id: 'P2' }],
      }),
    )
    expect(await screen.findByText('Disponibilidade importada.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Importar disponibilidade' })).not.toBeInTheDocument()
  })

  it('shows the sheet line of each issue and keeps the import blocked', async () => {
    mocks.validate.mockResolvedValueOnce(
      preview({
        can_commit: false,
        issues: [
          {
            code: 'slot_position_out_of_range',
            severity: 'error',
            resource: 'PROPOSTAS',
            line: 7,
            field: 'payload.cells[0].slot',
            message: 'A posição indicada não existe na grelha.',
          },
        ],
      }),
    )
    renderPanel()

    expect(await screen.findByText(/Folha PROPOSTAS, linha 7/)).toBeInTheDocument()
    expect(screen.getByText(/A posição indicada não existe na grelha\./)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importar disponibilidade' })).toBeDisabled()
    expect(mocks.commit).not.toHaveBeenCalled()
  })
})
