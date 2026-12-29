import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DefaultLayout from '../components/DefaultLayout'
import Exports from '../pages/Exports'
import { RequireAdmin } from '../routeGuards'
import { renderWithRouter } from './testUtils'

const guardState = vi.hoisted(() => ({ member: null }))
const roleState = vi.hoisted(() => ({ isAdmin: true, isTeacher: false, member: undefined }))

vi.mock('../apiClient', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}))

import apiClient from '../apiClient'

vi.mock('../hooks/useRole', () => ({ useRole: () => roleState }))

vi.mock('../features/onboarding/useOnboardingCompletion', () => ({
  useOnboardingCompletion: () => ({
    isLoaded: true,
    sessionLoaded: true,
    session: {},
    isSignedIn: true,
    orgLoaded: true,
    listLoaded: true,
    activationPending: false,
    activationError: null,
    organization: { id: 'org_test' },
    memberships: [],
    userLoaded: true,
    member: {
      data: guardState.member,
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    },
    isCompleting: false,
    bootstrapRequired: false,
    error: null,
    retry: vi.fn(),
    legal: {
      data: {
        accepted: true,
        requires_acceptance: false,
        terms_version: '2026-01',
        dpa_version: '2026-01',
        privacy_version: '2026-01',
      },
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    },
    acceptance: { isPending: false, error: null, mutateAsync: vi.fn(), reset: vi.fn() },
    needsManualLegalAcceptance: false,
    isAdmin: true,
    signOut: vi.fn(),
  }),
}))

const BASE_CONTEXT = {
  date_from: '2027-01-04',
  date_to: '2027-01-31',
  published_until: '2027-01-31',
  publish_by_periods_enabled: true,
  unpublished_warning: false,
  show_building: false,
  revision_number: 12,
  active_class_count: 3,
  active_teacher_count: 5,
  history: [],
}

const MODES = [
  {
    mode: 'classes',
    button: 'Horários das turmas (PDF)',
    label: 'Turmas (PDF)',
    kind: 'PDF_CLASSES',
    filename: 'turmas-2027-01-04-2027-01-31.pdf',
  },
  {
    mode: 'teachers',
    button: 'Horários dos professores (PDF)',
    label: 'Professores (PDF)',
    kind: 'PDF_TEACHERS',
    filename: 'professores-2027-01-04-2027-01-31.pdf',
  },
  {
    mode: 'zip',
    button: 'Um PDF para cada (ZIP)',
    label: 'ZIP',
    kind: 'PDF_ZIP',
    filename: 'horarios-2027-01-04-2027-01-31.zip',
  },
]

let contextExtra
let history
let fetchMock

function renderExports() {
  return renderWithRouter(<Exports />, { initialEntries: ['/exports'] })
}

function downloadResponse({
  filename = 'turmas-2027-01-04-2027-01-31.pdf',
  revision = '12',
  warning = '0',
} = {}) {
  return new Response('%PDF-1.4', {
    status: 200,
    headers: {
      'Content-Type': 'application/pdf',
      'Content-Disposition': `attachment; filename="${filename}"`,
      'X-Export-Revision': revision,
      'X-Export-Unpublished-Warning': warning,
    },
  })
}

function errorResponse(status, detail) {
  return new Response(JSON.stringify({ detail }), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function captureDownloads() {
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:export')
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const names = []
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click() {
    names.push(this.download)
  })
  return names
}

function historyRow(overrides = {}) {
  return {
    exported_by_name: 'Direção',
    export_kind: 'PDF_CLASSES',
    date_from: '2027-01-04',
    date_to: '2027-01-31',
    revision_number: 12,
    sha256: 'a'.repeat(64),
    file_size_bytes: 2048,
    file_name: 'turmas-2027-01-04-2027-01-31.pdf',
    created_at: '2027-01-05T10:30:00Z',
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  contextExtra = {}
  history = []
  guardState.member = null
  roleState.isAdmin = true
  roleState.isTeacher = false
  roleState.member = undefined
  apiClient.get.mockImplementation((url) => {
    if (url === '/exports/context') {
      return Promise.resolve({ ...BASE_CONTEXT, ...contextExtra, history })
    }
    if (url === '/exports/eschooling/verify') {
      return Promise.resolve({ enabled: false })
    }
    return Promise.reject(new Error(`Unexpected GET ${url}`))
  })
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('Exportar', () => {
  it('pre-fills the server dates, shows the summary and the empty history state', async () => {
    renderExports()

    expect(await screen.findByLabelText('Data inicial')).toHaveValue('04/01/2027')
    expect(screen.getByLabelText('Data final')).toHaveValue('31/01/2027')
    expect(screen.getByText('3 turmas ativas')).toBeInTheDocument()
    expect(screen.getByText('5 professores ativos')).toBeInTheDocument()
    expect(screen.getByText('Revisão 12')).toBeInTheDocument()
    expect(screen.getByText('Ainda não há exportações.')).toBeInTheDocument()
    expect(screen.queryByText('Estas semanas ainda não estão publicadas')).not.toBeInTheDocument()
    expect(apiClient.get).toHaveBeenCalledWith('/exports/context', { params: {} })
  })

  it('warns only when the context marks the weeks as unpublished', async () => {
    contextExtra = { unpublished_warning: true }
    renderExports()

    expect(await screen.findByText('Estas semanas ainda não estão publicadas')).toBeInTheDocument()
  })

  it.each(MODES)(
    'downloads mode $mode with the chosen dates and refreshes the history',
    async ({ mode, button, label, kind, filename }) => {
      const user = userEvent.setup()
      const names = captureDownloads()
      fetchMock.mockResolvedValueOnce(downloadResponse({ filename, warning: '1' }))
      renderExports()

      const startButton = await screen.findByRole('button', { name: button })
      history = [historyRow({ export_kind: kind, file_name: filename })]
      await user.click(startButton)

      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/exports/pdf', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Authorization: 'Bearer test_token_123',
        },
        body: JSON.stringify({
          date_from: '2027-01-04',
          date_to: '2027-01-31',
          mode,
        }),
      })
      await waitFor(() => expect(names).toEqual([filename]))

      const table = await screen.findByRole('table', { name: 'Registo de exportações' }, { timeout: 3000 })
      expect(within(table).getByText(label)).toBeInTheDocument()
      expect(within(table).getByText('2 KB')).toBeInTheDocument()
      expect(within(table).getByText('Direção')).toBeInTheDocument()
      expect(within(table).getByText('12')).toBeInTheDocument()
    },
  )

  it('disables the download buttons and shows the preparing state while a file is prepared', async () => {
    const user = userEvent.setup()
    captureDownloads()
    let resolveFetch
    fetchMock.mockImplementationOnce(() => new Promise((resolve) => { resolveFetch = resolve }))
    renderExports()

    await user.click(await screen.findByRole('button', { name: 'Horários das turmas (PDF)' }))

    expect(await screen.findByText('A preparar ficheiro…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Horários das turmas (PDF)' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Horários dos professores (PDF)' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Um PDF para cada (ZIP)' })).toBeDisabled()
    expect(fetchMock).toHaveBeenCalledTimes(1)

    resolveFetch(downloadResponse())
    await waitFor(() => expect(screen.queryByText('A preparar ficheiro…')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Horários das turmas (PDF)' })).toBeEnabled()
  })

  it.each([
    [422, { code: 'export_no_lessons', message: 'Não há aulas nessas datas.' }, 'Não há aulas nessas datas.'],
    [503, { code: 'export_busy', message: 'Tente dentro de momentos.', retryable: true }, 'Tente dentro de momentos.'],
  ])('shows the server %s message instead of downloading', async (status, detail, expected) => {
    const user = userEvent.setup()
    captureDownloads()
    fetchMock.mockResolvedValueOnce(errorResponse(status, detail))
    renderExports()

    await user.click(await screen.findByRole('button', { name: 'Horários das turmas (PDF)' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(expected)
    expect(screen.getByRole('button', { name: 'Horários das turmas (PDF)' })).toBeEnabled()
    expect(screen.getByText('Ainda não há exportações.')).toBeInTheDocument()
  })

  it('validates the date range before allowing a download', async () => {
    renderExports()
    await screen.findByLabelText('Data inicial')
    // Date edits trigger context refreshes; keep them pending so the local
    // validation state is what the assertions observe.
    apiClient.get.mockImplementation(() => new Promise(() => {}))

    fireEvent.change(screen.getByLabelText('Data final'), { target: { value: '01/01/2027' } })
    expect(await screen.findByText('A data final tem de ser depois da data inicial.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Horários das turmas (PDF)' })).toBeDisabled()

    fireEvent.change(screen.getByLabelText('Data final'), { target: { value: '05/04/2027' } })
    expect(await screen.findByText('Escolha um período até 12 semanas.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Horários dos professores (PDF)' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Um PDF para cada (ZIP)' })).toBeDisabled()

    fireEvent.change(screen.getByLabelText('Data final'), { target: { value: '28/03/2027' } })
    await waitFor(() => expect(screen.queryByText('Escolha um período até 12 semanas.')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: 'Horários das turmas (PDF)' })).toBeEnabled()
  })

  it('shows Exportar only in the direction navigation', () => {
    roleState.isAdmin = true
    roleState.isTeacher = false
    const adminView = renderWithRouter(<DefaultLayout><span>Conteúdo</span></DefaultLayout>)

    expect(within(screen.getByRole('navigation')).getByRole('link', { name: 'Exportar' }))
      .toHaveAttribute('href', '/exports')
    adminView.unmount()

    roleState.isAdmin = false
    roleState.isTeacher = true
    renderWithRouter(<DefaultLayout><span>Conteúdo</span></DefaultLayout>)

    expect(within(screen.getByRole('navigation')).queryByRole('link', { name: 'Exportar' }))
      .not.toBeInTheDocument()
  })

  it('keeps the Exportar route away from teachers and open to the direction', async () => {
    const renderRoute = () => renderWithRouter(
      <Routes>
        <Route path="/exports" element={<RequireAdmin><Exports /></RequireAdmin>} />
        <Route path="/my-availability" element={<div data-testid="teacher-route">Professor</div>} />
      </Routes>,
      { initialEntries: ['/exports'] },
    )

    guardState.member = {
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['teacher'],
      default_mode: 'teacher',
      teacher_id: 7,
      foundation_status: 'COMPLETED',
    }
    const teacherView = renderRoute()
    expect(await screen.findByTestId('teacher-route')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Exportar' })).not.toBeInTheDocument()
    expect(apiClient.get).not.toHaveBeenCalled()
    teacherView.unmount()

    guardState.member = {
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
      default_mode: 'admin',
      teacher_id: null,
      foundation_status: 'COMPLETED',
    }
    renderRoute()
    expect(await screen.findByRole('heading', { name: 'Exportar' })).toBeInTheDocument()
    expect(await screen.findByLabelText('Data inicial')).toHaveValue('04/01/2027')
  })

  it('skips context requests and hides stale warnings when a date is cleared or reversed', async () => {
    apiClient.get.mockResolvedValue({
      ...BASE_CONTEXT,
      unpublished_warning: true,
    })
    renderWithRouter(<Exports />)
    expect(await screen.findByText('Estas semanas ainda não estão publicadas')).toBeInTheDocument()
    apiClient.get.mockClear()

    await userEvent.clear(screen.getByLabelText('Data inicial'))
    expect(await screen.findByText('Indique a data inicial e a data final.')).toBeInTheDocument()
    expect(screen.queryByText('Estas semanas ainda não estão publicadas')).not.toBeInTheDocument()
    expect(apiClient.get).not.toHaveBeenCalled()

    await userEvent.type(screen.getByLabelText('Data inicial'), '15/02/2027')
    expect(await screen.findByText('A data final tem de ser depois da data inicial.')).toBeInTheDocument()
    expect(screen.queryByText('Estas semanas ainda não estão publicadas')).not.toBeInTheDocument()
    expect(apiClient.get).not.toHaveBeenCalled()
  })
})
