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
    joint_pairs: [{ class_code: '10XYZ-A', partner_code: '10XYZ-B', subject_count: 2, module_count: 1, source: 'deduced' }],
    questions: [{ kind: 'class_size', class_code: '10XYZ-A', candidates: [] }],
    issues: [],
    ...overrides,
  }
}

function renderPage() {
  return renderWithRouter(<BulkImport />, { initialEntries: ['/imports'], withToaster: true })
}

async function load(user, file = workbook()) {
  await user.upload(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'), file)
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
    expect(screen.getByText('10XYZ-A e 10XYZ-B: 2 disciplinas, 1 módulo')).toBeInTheDocument()
  })

  it('refuses a workbook above 5 MiB without calling the server', async () => {
    const user = userEvent.setup()
    renderPage()
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'), workbook('grande.xlsx', 5 * 1024 * 1024 + 1))
    expect(await screen.findByText(/grande\.xlsx.*5 MB/)).toBeInTheDocument()
    expect(mocks.validate).not.toHaveBeenCalled()
  })

  it('says the workbook is loaded alone when mixed with a CSV', async () => {
    const user = userEvent.setup()
    renderPage()
    const csv = new File(['Nome da sala;Tipo de sala;Capacidade\r\n'], 'salas.csv', { type: 'text/csv' })
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'), [csv, workbook()])
    await screen.findByText(/Resultado da verificação/)
    expect(screen.getByText(/O ficheiro Excel é carregado sozinho.*salas\.csv/)).toBeInTheDocument()
    expect(mocks.validate).toHaveBeenCalledTimes(1)
  })

  it('asks the pupils of each new class and keeps the confirmation off until they are validated', async () => {
    const user = userEvent.setup()
    mocks.validate
      .mockResolvedValueOnce(preview({ can_commit: false }))
      .mockResolvedValueOnce(preview({ questions: [] }))
    renderPage()
    await load(user)
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeDisabled()
    expect(screen.getByText('Falta indicar o número de alunos de 1 turma. Depois escolha «Verificar de novo».')).toBeInTheDocument()

    const table = screen.getByRole('table', { name: 'Turmas novas' })
    expect(within(table).getByLabelText('Alunos da turma 10XYZ-B')).toHaveValue('22')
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
    expect(screen.queryByText(/Ana Exemplo/)).not.toBeInTheDocument()
    await user.click(screen.getByText('Ver o detalhe das alterações'))
    expect(screen.getByText(/Ana Exemplo/)).toBeVisible()
  })

  it('caps the change detail at 50 rows and reveals the rest on request', async () => {
    const user = userEvent.setup()
    const changes = Array.from({ length: 55 }, (_, index) => ({
      kind: 'teacher_added',
      teacher: `Professor ${index + 1}`,
      class_code: null,
    }))
    mocks.validate.mockResolvedValue(preview({ changes, joint_pairs: [] }))
    renderPage()
    await load(user)

    const details = screen.getByText('Ver o detalhe das alterações').closest('details')
    expect(within(details).queryByRole('listitem')).not.toBeInTheDocument()

    await user.click(screen.getByText('Ver o detalhe das alterações'))
    expect(within(details).getAllByRole('listitem')).toHaveLength(50)
    expect(within(details).queryByText(/Professor 55/)).not.toBeInTheDocument()

    const more = within(details).getByRole('button', { name: 'Mostrar mais alterações' })
    expect(more).toHaveTextContent('Mostrar mais')
    await user.click(more)

    expect(within(details).getAllByRole('listitem')).toHaveLength(55)
    expect(within(details).getByText(/Professor 55/)).toBeInTheDocument()
    expect(within(details).queryByRole('button', { name: 'Mostrar mais alterações' })).not.toBeInTheDocument()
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
    expect(screen.getByText(/não é o ficheiro Excel do plano da escola/)).toBeInTheDocument()
  })

  it('shows the server issues instead of the fixed text when the file is not recognised', async () => {
    const user = userEvent.setup()
    mocks.validate.mockResolvedValueOnce(preview({
      kind: null, can_commit: false, new_classes: [], questions: [], joint_pairs: [], change_counts: {},
      issues: [{ code: 'sheet_missing', severity: 'error', resource: 'DSD', line: null, field: null, message: 'Falta a folha DSD.' }],
    }))
    renderPage()
    await load(user)
    expect(screen.getByText('Falta a folha DSD.')).toBeInTheDocument()
    expect(screen.queryByText(/não é o ficheiro Excel/)).not.toBeInTheDocument()
  })

  it('keeps the answers and offers a retry when a check fails', async () => {
    const user = userEvent.setup()
    mocks.validate
      .mockResolvedValueOnce(preview())
      .mockRejectedValueOnce({ response: { status: 500, data: {} } })
      .mockResolvedValueOnce(preview())
    renderPage()
    await load(user)
    await user.type(screen.getByLabelText('Alunos da turma 10XYZ-A'), '25')
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByLabelText('Alunos da turma 10XYZ-A')).toHaveValue('25')
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))
    await waitFor(() => expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeEnabled())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('shows the reasons of a refused commit and blocks the confirmation', async () => {
    const user = userEvent.setup()
    mocks.commit.mockRejectedValueOnce({ response: { status: 422, data: { detail: { context: { issues: [
      { code: 'changed', severity: 'error', resource: 'Matrizes', line: 4, field: 'G4', message: 'O plano mudou.' },
    ] } } } } })
    renderPage()
    await load(user)
    await user.click(screen.getByRole('button', { name: 'Confirmar importação' }))
    expect(await screen.findByText(/Folha Matrizes, linha 4, célula G4: O plano mudou/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Verificar de novo' })).toBeEnabled()
  })

  it('refuses pupil numbers that are not whole numbers above zero', async () => {
    const user = userEvent.setup()
    renderPage()
    await load(user)
    await user.type(screen.getByLabelText('Alunos da turma 10XYZ-A'), '2.5')
    expect(screen.getAllByText('Escreva um número inteiro maior que 0').length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: 'Verificar de novo' })).toBeDisabled()
  })

  it('keeps the joint partner selects after they are answered', async () => {
    const user = userEvent.setup()
    mocks.validate
      .mockResolvedValueOnce(preview({
        can_commit: false,
        questions: [{ kind: 'joint_partner', class_code: '10XYZ-A', candidates: ['10XYZ-B', '10XYZ-C'] }],
      }))
      .mockResolvedValueOnce(preview({ questions: [] }))
    renderPage()
    await load(user)
    expect(screen.getByText(/a turma parceira de 1 turma/)).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Com que turma a 10XYZ-A tem aulas conjuntas?'), '10XYZ-C')
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))
    await screen.findByRole('button', { name: 'Confirmar importação' })
    expect(screen.getByLabelText('Com que turma a 10XYZ-A tem aulas conjuntas?')).toHaveValue('10XYZ-C')
  })

  it('does not overwrite a size typed while the check runs', async () => {
    const user = userEvent.setup()
    let finish
    mocks.validate.mockResolvedValueOnce(preview({ new_classes: [
      { class_code: '10XYZ-A', course: 'XYZ', grade_level: 10, size: 20, module_count: 7, required_minutes: 60000 },
    ] }))
    mocks.validate.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    renderPage()
    await load(user)
    await user.click(screen.getByRole('button', { name: 'Verificar de novo' }))
    const input = screen.getByLabelText('Alunos da turma 10XYZ-A')
    await user.clear(input)
    await user.type(input, '30')
    await act(async () => finish(preview({ new_classes: [
      { class_code: '10XYZ-A', course: 'XYZ', grade_level: 10, size: 20, module_count: 7, required_minutes: 60000 },
    ] })))
    expect(input).toHaveValue('30')
    expect(screen.getByRole('button', { name: 'Confirmar importação' })).toBeDisabled()
  })

  it('locks the file controls while the plan is being loaded', async () => {
    const user = userEvent.setup()
    mocks.commit.mockImplementationOnce(() => new Promise(() => {}))
    renderPage()
    await load(user)
    await user.click(screen.getByRole('button', { name: 'Confirmar importação' }))
    expect(await screen.findByText('A carregar o plano…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Remover ficheiro' })).toBeDisabled()
    expect(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)')).toBeDisabled()
  })

  it('names every ignored file, refuses old Excel formats and keeps the loaded plan on an unknown file', async () => {
    const user = userEvent.setup({ applyAccept: false })
    renderPage()
    const input = screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)')
    await user.upload(input, [workbook('um.xlsx'), workbook('dois.xlsx'), new File(['x'], 'nota.txt')])
    await screen.findByText(/Resultado da verificação/)
    expect(screen.getByText(/Foram ignorados: dois\.xlsx, nota\.txt/)).toBeInTheDocument()
    await user.upload(input, new File(['x'], 'velho.xls'))
    expect(await screen.findByText('velho.xls: Guarde o ficheiro como .xlsx e tente de novo.')).toBeInTheDocument()
    await user.upload(input, new File(['x'], 'estranho.csv', { type: 'text/csv' }))
    expect(await screen.findByText(/estranho\.csv: não reconhecemos/)).toBeInTheDocument()
    expect(screen.getByText('Plano da escola: um.xlsx')).toBeInTheDocument()
    expect(mocks.validate).toHaveBeenCalledTimes(1)
  })

  it('checks again when the same file is chosen again', async () => {
    const user = userEvent.setup()
    renderPage()
    const file = workbook()
    await load(user, file)
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'), file)
    await waitFor(() => expect(mocks.validate).toHaveBeenCalledTimes(2))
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
    await user.upload(screen.getByLabelText('Selecionar ficheiros CSV ou Excel (.xlsx)'), workbook())
    await waitFor(() => expect(mocks.validate).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByRole('button', { name: 'Confirmar importação' })).not.toBeInTheDocument()
  })
})
