import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import BulkImport from '../pages/BulkImport'
import { renderWithRouter } from './testUtils'

const mocks = vi.hoisted(() => ({ validate: vi.fn(), commit: vi.fn() }))

vi.mock('../ApiClientContext', () => ({ useApiClient: () => ({}) }))

vi.mock('../features/imports/data', async () => {
  const actual = await vi.importActual('../features/imports/data')
  return {
    ...actual,
    useValidateSchoolWorkbook: () => ({ mutateAsync: mocks.validate, isPending: false }),
    useCommitSchoolWorkbook: () => ({ mutateAsync: mocks.commit, isPending: false }),
  }
})

const XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

function workbook(name = 'plano.xlsx', size = 10) {
  return new File([new Uint8Array(size)], name, { type: XLSX })
}

function preview(overrides = {}) {
  return {
    kind: 'school_plan',
    can_commit: true,
    counts: {
      teachers: 3, active_teachers: 2, classes: 2, class_modules: 14, joint_pairs: 1,
      teacher_minutes: 90000, class_minutes: 120000, load_differences: 0,
    },
    change_counts: { class_added: 2, teacher_added: 3 },
    changes: [{ kind: 'teacher_added', teacher: 'Ana Exemplo', class_code: null }],
    new_classes: [
      { class_code: '10XYZ-A', course: 'XYZ', grade_level: 10, size: null, module_count: 7, required_minutes: 60000 },
      { class_code: '10XYZ-B', course: 'XYZ', grade_level: 10, size: 22, module_count: 7, required_minutes: 60000 },
    ],
    joint_pairs: [{ class_code: '10XYZ-A', partner_code: '10XYZ-B', subject_count: 2, module_count: 3, source: 'deduced' }],
    questions: [{ kind: 'class_size', class_code: '10XYZ-A', candidates: [] }],
    issues: [],
    ...overrides,
  }
}

function renderPage() {
  return renderWithRouter(<BulkImport />, { initialEntries: ['/imports'], withToaster: true })
}

async function load(user, file = workbook()) {
  await user.upload(screen.getByLabelText('Selecionar ficheiros CSV'), file)
  await screen.findByText(/Resultado da verificação/)
}

describe('school plan workbook import', () => {
  beforeEach(() => {
    mocks.validate.mockReset()
    mocks.commit.mockReset()
    mocks.validate.mockResolvedValue(preview())
    mocks.commit.mockResolvedValue({ import_id: 1, change_counts: { class_added: 2 }, warnings: [], message: 'Plano carregado.' })
  })

  it('sends the workbook alone to the server and shows what was recognised', async () => {
    const user = userEvent.setup()
    renderPage()
    const file = workbook()
    await load(user, file)

    expect(mocks.validate).toHaveBeenCalledWith({ file, answers: { class_sizes: [], joint_partners: [] } })
    expect(screen.getByText('Professores: 3 (2 ativos)')).toBeInTheDocument()
    expect(screen.getByText('Turmas: 2')).toBeInTheDocument()
    expect(screen.getByText('Módulos das turmas: 14')).toBeInTheDocument()
    expect(screen.getByText('Pares de aulas conjuntas: 1')).toBeInTheDocument()
    expect(screen.getByText('Turmas novas: 2')).toBeInTheDocument()
    expect(screen.getByText('Professores novos: 3')).toBeInTheDocument()
  })

  it('refuses a workbook above 5 MiB without calling the server', async () => {
    const user = userEvent.setup()
    renderPage()
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV'), workbook('grande.xlsx', 5 * 1024 * 1024 + 1))
    expect(await screen.findByText(/grande\.xlsx.*5 MB/)).toBeInTheDocument()
    expect(mocks.validate).not.toHaveBeenCalled()
  })

  it('says the workbook is loaded alone when mixed with a CSV', async () => {
    const user = userEvent.setup()
    renderPage()
    const csv = new File(['Nome da sala;Tipo de sala;Capacidade\r\n'], 'salas.csv', { type: 'text/csv' })
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV'), [csv, workbook()])
    await screen.findByText(/Resultado da verificação/)
    expect(screen.getByText(/O livro do plano é carregado sozinho/)).toBeInTheDocument()
    expect(mocks.validate).toHaveBeenCalledTimes(1)
  })

  it('asks the pupils of each new class and keeps the confirmation off until they are validated', async () => {
    const user = userEvent.setup()
    mocks.validate
      .mockResolvedValueOnce(preview({ can_commit: false }))
      .mockResolvedValueOnce(preview({ questions: [] }))
    renderPage()
    await load(user)
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()

    const table = screen.getByRole('table', { name: 'Turmas novas' })
    expect(within(table).getByLabelText('Alunos da turma 10XYZ-B')).toHaveValue(22)
    await user.type(within(table).getByLabelText('Alunos da turma 10XYZ-A'), '25')
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))

    expect(mocks.validate).toHaveBeenLastCalledWith({
      file: expect.any(File),
      answers: { class_sizes: [{ class_code: '10XYZ-A', size: 25 }, { class_code: '10XYZ-B', size: 22 }], joint_partners: [] },
    })
    expect(await screen.findByRole('button', { name: 'Confirmar importação' })).toBeEnabled()
  })

  it('disables the confirmation again when an answer changes after the last check', async () => {
    const user = userEvent.setup()
    renderPage()
    await load(user)
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeEnabled()
    await user.type(screen.getByLabelText('Alunos da turma 10XYZ-A'), '3')
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeDisabled()
  })

  it('lets the owner choose the partner of a joint class among the candidates', async () => {
    const user = userEvent.setup()
    mocks.validate
      .mockResolvedValueOnce(preview({
        can_commit: false,
        questions: [{ kind: 'joint_partner', class_code: '10XYZ-A', candidates: ['10XYZ-B', '10XYZ-C'] }],
      }))
      .mockResolvedValueOnce(preview())
    renderPage()
    await load(user)
    await user.selectOptions(screen.getByLabelText('Com que turma a 10XYZ-A tem aulas conjuntas?'), '10XYZ-C')
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))
    expect(mocks.validate).toHaveBeenLastCalledWith(expect.objectContaining({
      answers: expect.objectContaining({ joint_partners: [{ class_code: '10XYZ-A', partner_code: '10XYZ-C' }] }),
    }))
  })

  it('shows deduced joint pairs and the detail of the changes', async () => {
    const user = userEvent.setup()
    renderPage()
    await load(user)
    expect(screen.getByText(/10XYZ-A e 10XYZ-B/)).toBeInTheDocument()
    await user.click(screen.getByText('Ver o detalhe das alterações'))
    expect(screen.getByText(/Ana Exemplo/)).toBeVisible()
  })

  it('separates errors from warnings and names sheet, row and cell', async () => {
    const user = userEvent.setup()
    mocks.validate.mockResolvedValueOnce(preview({
      can_commit: false,
      issues: [
        { code: 'bad_header', severity: 'error', resource: 'DSD', line: 1, field: 'B1', message: 'Cabeçalho esperado: Docente: Nome.' },
        { code: 'load_differs', severity: 'warning', resource: 'Matrizes', line: 9, field: 'G9', message: 'Carga diferente.' },
        { code: 'school_year_required', severity: 'error', resource: 'Matrizes', line: null, field: null, message: 'Falta o ano letivo.' },
      ],
    }))
    renderPage()
    await load(user)
    const errors = screen.getByText(/Folha DSD/).closest('[role="alert"]')
    expect(within(errors).getByText(/Folha DSD, linha 1, célula B1: Cabeçalho esperado/)).toBeInTheDocument()
    expect(within(errors).getByRole('link', { name: 'Configurar o ano letivo' })).toHaveAttribute('href', '/config')
    expect(screen.getByText(/Folha Matrizes, linha 9, célula G9: Carga diferente/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })

  it('explains a file that is not a school plan', async () => {
    const user = userEvent.setup()
    mocks.validate.mockResolvedValueOnce(preview({ kind: null, can_commit: false, counts: {}, change_counts: {}, new_classes: [], questions: [], joint_pairs: [] }))
    renderPage()
    await load(user)
    expect(screen.getByText(/não é o livro do plano da escola/)).toBeInTheDocument()
  })

  it('commits the same body and reports what changed', async () => {
    const user = userEvent.setup()
    renderPage()
    const file = workbook()
    await load(user, file)
    await user.type(screen.getByLabelText('Alunos da turma 10XYZ-A'), '25')
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))
    await user.click(await screen.findByRole('button', { name: 'Confirmar importação' }))

    expect(mocks.commit).toHaveBeenCalledWith({ file, answers: mocks.validate.mock.calls.at(-1)[0].answers })
    expect(await screen.findByText('Plano carregado.')).toBeInTheDocument()
    expect(screen.getByText('Turmas novas: 2')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })

  it('says nothing changed and offers no confirmation', async () => {
    const user = userEvent.setup()
    mocks.validate.mockResolvedValueOnce(preview({ change_counts: {}, changes: [], new_classes: [], questions: [], joint_pairs: [] }))
    renderPage()
    await load(user)
    expect(screen.getByText('Nada mudou')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })

  it('clears everything when the file is removed', async () => {
    const user = userEvent.setup()
    renderPage()
    await load(user)
    await user.click(screen.getByRole('button', { name: 'Remover ficheiro' }))
    expect(screen.queryByText(/Resultado da verificação/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Verificar ficheiros' })).toBeDisabled()
  })

  it('shows a server failure and keeps the confirmation off', async () => {
    const user = userEvent.setup()
    mocks.validate.mockRejectedValueOnce({ response: { status: 500, data: {} } })
    renderPage()
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV'), workbook())
    await waitFor(() => expect(mocks.validate).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })
})
