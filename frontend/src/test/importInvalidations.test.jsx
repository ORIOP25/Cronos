import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'

vi.mock('../apiClient', () => ({
  default: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
  },
}))

import apiClient from '../apiClient'
import {
  useCommitAvailabilityProposals,
  useCommitBulkImport,
  useCommitSchoolWorkbook,
  useValidateAvailabilityProposals,
  useValidateBulkImport,
  useValidateSchoolWorkbook,
} from '../features/imports/data'

function createHarness() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  })
  const wrapper = ({ children }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  return { queryClient, wrapper }
}

describe('bulk import invalidations', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    vi.clearAllMocks()
    apiClient.post.mockResolvedValue({ created_counts: {} })
  })

  it('invalidates the class availability queries after a commit', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCommitBulkImport(), { wrapper })
    const file = new File(['x'], 'Cronos_DisponibilidadeTurmas_Template.csv', { type: 'text/csv' })

    await act(() => mutation.result.current.mutateAsync({ class_availability: file }))

    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(
      expect.arrayContaining([['class-availability', 'org-a']]),
    )
  })

  it('refreshes room types after a commit that creates them from the rooms file', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCommitBulkImport(), { wrapper })
    const file = new File(['x'], 'Cronos_Salas_Template.csv', { type: 'text/csv' })

    await act(() => mutation.result.current.mutateAsync({ rooms: file }))

    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(
      expect.arrayContaining([['room-types', 'org-a']]),
    )
  })

  it('invalidates every teacher availability reader after a commit', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCommitBulkImport(), { wrapper })
    const file = new File(
      ['x'],
      'Cronos_DisponibilidadeProfessores_Template.csv',
      { type: 'text/csv' },
    )

    await act(() => mutation.result.current.mutateAsync({ teacher_availability: file }))

    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(
      expect.arrayContaining([
        ['teacher-availability', 'org-a'],
        ['substitute-recommendations', 'org-a'],
        ['substitute-diagnostics', 'org-a'],
        ['occurrences', 'org-a'],
        ['teacher-progress', 'org-a'],
        ['my-availability', 'org-a'],
        ['heatmap', 'org-a'],
      ]),
    )
  })

  it('invalidates every teacher presence reader after a commit', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCommitBulkImport(), { wrapper })
    const file = new File(['x'], 'Cronos_PresencaProfessores_Template.csv', { type: 'text/csv' })

    await act(() => mutation.result.current.mutateAsync({ teacher_presence: file }))

    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(
      expect.arrayContaining([
        ['teacher-presence', 'org-a'],
        ['my-presence', 'org-a'],
        ['members', 'org-a'],
        ['teacher-availability', 'org-a'],
      ]),
    )
  })
})

describe('school plan workbook invalidations', () => {
  it('refreshes the catalogue, timetable and joint lesson queries after a commit', async () => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    apiClient.post.mockResolvedValue({ import_id: 1, change_counts: {}, warnings: [], message: 'ok' })
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCommitSchoolWorkbook(), { wrapper })
    const file = new File(['x'], 'plano.xlsx')

    await act(() => mutation.result.current.mutateAsync({ file, answers: { class_sizes: [], joint_partners: [] } }))

    expect(apiClient.post).toHaveBeenCalledWith('/imports/workbook/commit', expect.objectContaining({ answers: expect.any(Object) }))
    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
    expect(keys).toEqual(expect.arrayContaining([
      ['classes', 'org-a'], ['teachers', 'org-a'], ['joint-candidates', 'org-a'],
      ['weekSchedule', 'org-a'], ['scheduler-status', 'org-a'],
    ]))
  })
})

describe('availability proposals workbook hooks', () => {
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    vi.clearAllMocks()
  })

  it('posts the workbook and chosen answers to validate', async () => {
    apiClient.post.mockResolvedValue({ can_commit: true, counts: {}, questions: [], issues: [] })
    const { wrapper } = createHarness()
    const mutation = renderHook(() => useValidateAvailabilityProposals(), { wrapper })
    const file = new File(['x'], 'propostas.xlsx')
    const answers = [{ teacher_id: 'P001', proposal_id: 'B' }]

    await act(() => mutation.result.current.mutateAsync({ file, answers }))

    expect(apiClient.post).toHaveBeenCalledWith('/imports/availability-proposals/validate', {
      file: { filename: 'propostas.xlsx', content_base64: 'eA==' },
      answers,
    })
  })

  it('keeps import mutation inputs and results only while the hook is mounted', async () => {
    const cases = [
      [useValidateBulkImport, () => ({ rooms: new File(['x'], 'salas.csv', { type: 'text/csv' }) })],
      [useCommitBulkImport, () => ({ rooms: new File(['x'], 'salas.csv', { type: 'text/csv' }) })],
      [useValidateSchoolWorkbook, () => ({ file: new File(['x'], 'plano.xlsx'), answers: {} })],
      [useCommitSchoolWorkbook, () => ({ file: new File(['x'], 'plano.xlsx'), answers: {} })],
      [useValidateAvailabilityProposals, () => ({ file: new File(['x'], 'propostas.xlsx'), answers: [] })],
      [useCommitAvailabilityProposals, () => ({ file: new File(['x'], 'propostas.xlsx'), answers: [] })],
    ]

    for (const [hook, variables] of cases) {
      apiClient.post.mockResolvedValue({})
      const { queryClient, wrapper } = createHarness()
      const mutation = renderHook(() => hook(), { wrapper })

      await act(() => mutation.result.current.mutateAsync(variables()))

      const entries = queryClient.getMutationCache().getAll()
      expect(entries, hook.name).toHaveLength(1)
      expect(entries[0].options.gcTime, hook.name).toBe(0)
      mutation.unmount()
    }
  })

  it('commits and invalidates availability, members, readiness and scheduler queries', async () => {
    apiClient.post.mockResolvedValue({
      import_id: 1,
      changed_teachers: 1,
      counts: {},
      warnings: [],
      message: 'Disponibilidade importada.',
    })
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCommitAvailabilityProposals(), { wrapper })
    const file = new File(['x'], 'propostas.xlsx')
    const answers = [{ teacher_id: 'P001', proposal_id: 'B' }]

    await act(() => mutation.result.current.mutateAsync({ file, answers }))

    expect(apiClient.post).toHaveBeenCalledWith('/imports/availability-proposals/commit', {
      file: { filename: 'propostas.xlsx', content_base64: 'eA==' },
      answers,
    })
    await waitFor(() => expect(invalidate).toHaveBeenCalled())
    const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
    expect(keys).toEqual(expect.arrayContaining([
      ['teacher-availability', 'org-a'],
      ['class-availability', 'org-a'],
      ['my-availability', 'org-a'],
      ['members', 'org-a'],
      ['readiness-bases', 'org-a'],
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
    ]))
  })
})
