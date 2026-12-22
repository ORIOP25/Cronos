import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AvailabilityProposalImport from '../features/imports/AvailabilityProposalImport'
import BulkImport from '../pages/BulkImport'
import { renderWithRouter } from './testUtils'

const mocks = vi.hoisted(() => ({
  validate: vi.fn(),
  commit: vi.fn(),
  workbookValidate: vi.fn(),
  workbookCommit: vi.fn(),
}))

vi.mock('../ApiClientContext', () => ({ useApiClient: () => ({}) }))

vi.mock('../features/imports/data', async () => {
  const actual = await vi.importActual('../features/imports/data')
  return {
    ...actual,
    useValidateAvailabilityProposals: () => ({ mutateAsync: mocks.validate, isPending: false }),
    useCommitAvailabilityProposals: () => ({ mutateAsync: mocks.commit, isPending: false }),
    useValidateSchoolWorkbook: () => ({ mutateAsync: mocks.workbookValidate, isPending: false }),
    useCommitSchoolWorkbook: () => ({ mutateAsync: mocks.workbookCommit, isPending: false }),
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
    mocks.workbookValidate.mockReset()
    mocks.workbookCommit.mockReset()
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

  it('tells a total-mode option apart from a full-day option in a tie', async () => {
    mocks.validate.mockResolvedValueOnce(
      preview({
        can_commit: false,
        questions: [
          {
            teacher_id: 'P001',
            teacher_name: 'Ana Exemplo',
            options: [
              { proposal_id: 'P1', lessons: 0, extras: 0, roles: 0, total_mode: true, full_days: 0 },
              { proposal_id: 'P2', lessons: 0, extras: 0, roles: 0, total_mode: false, full_days: 2 },
            ],
          },
        ],
      }),
    )
    renderPanel()

    expect(
      await screen.findByLabelText('Proposta P1: Disponibilidade total, 0 Aulas, 0 Adicionais, 0 Cargos'),
    ).toBeInTheDocument()
    expect(
      screen.getByLabelText('Proposta P2: 0 Aulas, 0 Adicionais, 0 Cargos, Dias completos: 2'),
    ).toBeInTheDocument()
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

  it('shows a file-level issue with only its message', async () => {
    mocks.validate.mockResolvedValueOnce(
      preview({
        can_commit: false,
        issues: [
          {
            code: 'not_xlsx',
            severity: 'error',
            resource: 'propostas.xlsx',
            line: null,
            field: null,
            message: 'O ficheiro não é um .xlsx válido.',
          },
        ],
      }),
    )
    renderPanel()

    expect(await screen.findByText('O ficheiro não é um .xlsx válido.')).toBeInTheDocument()
    expect(screen.queryByText(/Folha propostas\.xlsx/)).not.toBeInTheDocument()
  })

  it('keeps an answered question so its option can be changed until the new check returns', async () => {
    let finishSecondAnswer
    const question = {
      teacher_id: 'P001',
      teacher_name: 'Ana Exemplo',
      options: [
        { proposal_id: 'P1', lessons: 2, extras: 0, roles: 0 },
        { proposal_id: 'P2', lessons: 1, extras: 1, roles: 0 },
      ],
    }
    mocks.validate
      .mockResolvedValueOnce(preview({ can_commit: false, questions: [question] }))
      .mockResolvedValueOnce(preview({ can_commit: true, questions: [] }))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishSecondAnswer = resolve
          }),
      )
    mocks.commit.mockResolvedValue({
      import_id: 7,
      changed_teachers: 1,
      counts: preview().counts,
      warnings: [],
      message: 'Disponibilidade importada.',
    })
    const file = proposalFile()
    const user = userEvent.setup()
    renderPanel(file)

    const button = await screen.findByRole('button', { name: 'Importar disponibilidade' })
    await screen.findByText(/Proposta P2/)
    await user.click(screen.getByLabelText(/Proposta P2/))
    await waitFor(() => expect(button).toBeEnabled())
    expect(screen.getByLabelText(/Proposta P2/)).toBeChecked()

    await user.click(screen.getByLabelText(/Proposta P1/))

    await waitFor(() =>
      expect(mocks.validate).toHaveBeenLastCalledWith({
        file,
        answers: [{ teacher_id: 'P001', proposal_id: 'P1' }],
      }),
    )
    expect(screen.getByLabelText(/Proposta P1/)).toBeChecked()
    expect(button).toBeDisabled()

    finishSecondAnswer(preview({ can_commit: true, questions: [] }))

    await waitFor(() => expect(button).toBeEnabled())
    await user.click(button)

    await waitFor(() =>
      expect(mocks.commit).toHaveBeenCalledWith({
        file,
        answers: [{ teacher_id: 'P001', proposal_id: 'P1' }],
      }),
    )
  })

  it('shows the proposals panel when workbook validation recognises the PROPOSTAS sheet', async () => {
    const file = proposalFile()
    mocks.workbookValidate.mockResolvedValueOnce({
      kind: 'availability_proposals',
      can_commit: false,
      counts: {},
      change_counts: {},
      changes: [],
      new_classes: [],
      joint_pairs: [],
      questions: [],
      issues: [],
    })
    mocks.validate.mockResolvedValueOnce(preview())
    const user = userEvent.setup()
    renderWithRouter(<BulkImport />, { initialEntries: ['/imports'], withToaster: true })

    await user.upload(
      screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'),
      file,
    )

    expect(
      await screen.findByRole('heading', { name: 'Propostas de disponibilidade: propostas.xlsx' }),
    ).toBeInTheDocument()
    expect(await screen.findByText('Propostas: 1')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importar disponibilidade' })).toBeEnabled()
    expect(mocks.validate).toHaveBeenCalledWith({ file, answers: [] })
  })
})
