import { QueryClient, QueryClientProvider, focusManager } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import {
  useCreateMember,
  useCurrentMember,
  useMembers,
  useTeachers,
} from '../features/members/data'
import {
  useAvailableSubjects,
  useClassAvailability,
  useClassBuildingDays,
  useCreateClassBuildingDay,
  useClassDetails,
  useClasses,
  useClassSubjects,
  useCopyClassAvailability,
  useCourseDetails,
  useCourses,
  useCreateJointGroup,
  useCreateRoom,
  useCreateSubject,
  useDeleteCourseClass,
  useDeleteJointGroup,
  useDeleteRoom,
  useDeleteSubject,
  useEligibleTeachers,
  useJointCandidates,
  useRooms,
  useRoomTypes,
  useSaveClassAvailability,
  useSubjects,
  useTimeslots,
  useUpdateClassSubject,
  useUpdateCourse,
  useUpdateCourseClass,
  useUpdateJointGroup,
  useUpdateRoom,
  useUpdateRoomType,
  useUpdateSubject,
  useUpdateSubjectBlockSettings,
  useWeekGridVersions,
} from '../features/catalog/data'
import {
  useDashboardInsights,
  useDebts,
  useMyPresence,
  useOccurrences,
  useSaveAvailability,
  useSaveTeacherAvailability,
  useSaveTeacherPresence,
  useSubstituteDiagnostics,
  useSubstituteRecommendations,
  useTeacherAvailability,
  useTeacherPresence,
  useTeacherProgress,
  useCancelOccurrence,
  useDecideLessonApprovals,
  useLessonApprovals,
  useUpdateOccurrence,
} from '../features/operations/data'
import {
  lessonEditQueries,
  useApproveDraft,
  useCancelScheduleTask,
  useClassOffers,
  useCreateLesson,
  useCurrentDraftSummary,
  useDeadlineAuthorizations,
  useGrantDeadlineAuthorizations,
  useLessonEdits,
  useLessonPlaces,
  useMoveLesson,
  useRejectDraft,
  useRemoveLesson,
  useRevokeDeadlineAuthorization,
  useScheduleDiff,
  useSchedulerPublication,
  useSchedulerStatus,
  useScheduleTaskStatus,
  useSetPublication,
  useSetPublicationSettings,
  useTeacherScheduleHorizon,
  useUndoLessonEdit,
  useWeekOffers,
  useWeekSchedule,
} from '../features/scheduling/data'
import { useProgression } from '../features/progression/data'
import {
  useCompleteFoundation,
  useFoundationDraft,
  useFoundationStatus,
  useSaveFoundationDraft,
} from '../features/foundation/foundationData'
import { useLegalStatus } from '../features/legal/data'
import { usePrevalidation } from '../features/readiness/data'
import {
  useAvailabilityHeatmap,
  useSchedulePriorities,
  useUpdateSchedulePriorities,
} from '../features/schoolConfig/data'
import {
  useMeetings,
  useRoleSettings,
  useRoleTypes,
  useTeacherRoles,
  useTeacherRoleWeek,
} from '../features/roles/data'
import {
  getMemberRoute,
  ROUTE_DASHBOARD,
  ROUTE_FOUNDATION,
  ROUTE_FOUNDATION_WAITING,
} from '../roleAccess'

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

function createHarness() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  })
  const wrapper = ({ children }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  return { queryClient, wrapper }
}

describe('vertical feature data hooks', () => {
  it.each(['APPROVE', 'REJECT'])('sends a %s decision and refreshes approvals, schedules and dashboard', async decision => {
    const { queryClient, wrapper } = createHarness()
    const keys = [['lessonApprovals', 'org-a'], ['dashboard', 'org-a'], ['scheduler-status', 'org-a'], ['lessonApprovals', 'org-b']]
    keys.forEach(key => queryClient.setQueryData(key, []))
    apiClient.post.mockResolvedValueOnce({ decided: 1 })
    const mutation = renderHook(() => useDecideLessonApprovals(), { wrapper })
    const payload = { decision, reason: decision === 'REJECT' ? 'Falta o sumário.' : null, items: [{ kind: 'lesson', id: 1 }] }
    await act(() => mutation.result.current.mutateAsync(payload))
    expect(apiClient.post).toHaveBeenCalledWith('/lesson-approvals/decisions', payload)
    expect(queryClient.getQueryState(keys[0]).isInvalidated).toBe(true)
    expect(queryClient.getQueryState(keys[1]).isInvalidated).toBe(true)
    expect(queryClient.getQueryState(keys[2]).isInvalidated).toBe(true)
    expect(queryClient.getQueryState(keys[3]).isInvalidated).toBe(false)
  })
  it('separates generation prevalidation by strategy and sends it to the API', async () => {
    const { queryClient, wrapper } = createHarness()
    const hook = renderHook(() => usePrevalidation({ strategy: 'ADAPTIVE_REPAIR' }), { wrapper })
    await waitFor(() => expect(hook.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/readiness/prevalidation', { params: { strategy: 'ADAPTIVE_REPAIR' } })
    expect(queryClient.getQueryData(['scheduler-prevalidation', 'org-a', 'ADAPTIVE_REPAIR'])).toEqual([])
  })

  it('scopes schedule-priority reads and writes to the active organization', async () => {
    const levels = { class_gaps: 3 }
    apiClient.get.mockResolvedValueOnce({ levels, defaults: { class_gaps: 2 } })
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useSchedulePriorities(), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/school/settings/schedule-priorities')
    expect(queryClient.getQueryData(['schedule-priorities', 'org-a'])).toEqual({
      levels,
      defaults: { class_gaps: 2 },
    })

    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const update = renderHook(() => useUpdateSchedulePriorities(), { wrapper })
    await act(async () => {
      await update.result.current.mutateAsync({ levels })
    })

    expect(apiClient.put).toHaveBeenCalledWith(
      '/school/settings/schedule-priorities',
      { levels },
    )
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
    ]))
  })

  it('keeps a pending schedule-priority update scoped to the organization where it started', async () => {
    let resolveUpdate
    apiClient.put.mockImplementationOnce(() => new Promise((resolve) => {
      resolveUpdate = resolve
    }))
    const { queryClient, wrapper } = createHarness()
    queryClient.setQueryData(['schedule-priorities', 'org-a'], { owner: 'org-a' })
    queryClient.setQueryData(['schedule-priorities', 'org-b'], { owner: 'org-b' })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const update = renderHook(() => useUpdateSchedulePriorities(), { wrapper })
    let completion

    act(() => {
      completion = update.result.current.mutateAsync({ levels: { class_gaps: 3 } })
    })
    await waitFor(() => expect(apiClient.put).toHaveBeenCalled())

    act(() => {
      setClerkState({ orgId: 'org-b' })
      update.rerender()
    })

    const response = { levels: { class_gaps: 3 }, defaults: { class_gaps: 2 } }
    await act(async () => {
      resolveUpdate(response)
      await completion
    })

    expect(queryClient.getQueryData(['schedule-priorities', 'org-b'])).toEqual({ owner: 'org-b' })
    expect(queryClient.getQueryData(['schedule-priorities', 'org-a'])).toEqual(response)
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
    ]))
    expect(invalidate).not.toHaveBeenCalledWith(expect.objectContaining({
      queryKey: ['scheduler-status', 'org-b'],
    }))
  })
  beforeEach(() => {
    resetClerkState()
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true })
    vi.clearAllMocks()
    apiClient.delete.mockResolvedValue(undefined)
    apiClient.get.mockResolvedValue([])
    apiClient.patch.mockResolvedValue({ id: 1 })
    apiClient.post.mockResolvedValue({ id: 1 })
    apiClient.put.mockResolvedValue({ id: 1 })
  })

  it('keeps session, legal, and foundation gates fresh under the default cache policy', async () => {
    const { queryClient, wrapper } = createHarness()
    renderHook(() => ({
      legal: useLegalStatus({ organizationId: 'org-a' }),
      foundationStatus: useFoundationStatus(),
      foundationDraft: useFoundationDraft(),
      currentMember: useCurrentMember(),
    }), { wrapper })

    await waitFor(() => expect(
      queryClient.getQueryCache().getAll().every((query) => query.state.status === 'success'),
    ).toBe(true))
    const staleTimeOf = (key) => queryClient.getQueryCache().find({ queryKey: key }).options.staleTime
    expect(staleTimeOf(['legal-status', 'org-a'])).toBe(0)
    expect(staleTimeOf(['foundation-status', 'org-a'])).toBe(0)
    expect(staleTimeOf(['foundation-draft', 'org-a'])).toBe(0)
    expect(staleTimeOf(['current-member', 'org-a'])).toBe(60_000)
  })

  it('keeps semi-static catalog detail and grid queries fresh for five minutes', async () => {
    const { queryClient, wrapper } = createHarness()
    renderHook(() => ({
      course: useCourseDetails(5),
      classDetail: useClassDetails(11),
      timeslots: useTimeslots({ onDate: '2026-09-21', buildingId: 2 }),
      weekVersions: useWeekGridVersions('2026-09-21'),
      buildingDays: useClassBuildingDays(11),
    }), { wrapper })

    await waitFor(() => expect(
      queryClient.getQueryCache().getAll().every((query) => query.state.status === 'success'),
    ).toBe(true))
    const queries = queryClient.getQueryCache().getAll()
    expect(queries).toHaveLength(5)
    for (const query of queries) {
      expect(query.options.staleTime, String(query.queryKey)).toBe(300_000)
      expect(query.options.refetchOnWindowFocus, String(query.queryKey)).toBe(false)
    }
  })

  it('frees heavy and ephemeral query results sooner after their last screen closes', async () => {
    const { queryClient, wrapper } = createHarness()
    renderHook(() => ({
      week: useWeekSchedule(null, 8, '2026-09-07'),
      diff: useScheduleDiff(11),
      lessonPlaces: useLessonPlaces(11, '2026-09-14'),
      classOffers: useClassOffers({
        classId: 4,
        date: '2026-09-15',
        startTime: '08:30',
        endTime: '09:30',
      }),
      lessonEdits: useLessonEdits(true),
      occurrences: useOccurrences(),
      teacherProgress: useTeacherProgress(),
      teacherAvailability: useTeacherAvailability({ teacherId: 7 }),
      substituteRecommendations: useSubstituteRecommendations({ occurrenceId: 5 }),
      substituteDiagnostics: useSubstituteDiagnostics({ occurrenceId: 5 }),
      progression: useProgression(),
      classDetails: useClassDetails(11),
      classSubjects: useClassSubjects(11),
      availableSubjects: useAvailableSubjects(11),
      classAvailability: useClassAvailability({ classId: 11 }),
      courseDetails: useCourseDetails(5),
      eligibleTeachers: useEligibleTeachers(7),
      jointCandidates: useJointCandidates(7, 4),
      heatmap: useAvailabilityHeatmap(),
    }), { wrapper })

    await waitFor(() => expect(
      queryClient.getQueryCache().getAll().every((query) => query.state.status === 'success'),
    ).toBe(true))

    const gcTimeFor = (key) => queryClient.getQueryCache().find({ queryKey: key, exact: true }).options.gcTime
    const expectations = [
      [['weekSchedule', 'org-a', null, 8, '2026-09-07'], 120_000],
      [['schedule-diff', 'org-a', 11, undefined], 60_000],
      [['lesson-places', 'org-a', 11, '2026-09-14'], 60_000],
      [['lesson-edits', 'org-a', 'offers', 4, '2026-09-15', '08:30', '09:30'], 60_000],
      [['lesson-edits', 'org-a'], 60_000],
      [['occurrences', 'org-a', undefined, undefined, undefined, undefined], 120_000],
      [['teacher-progress', 'org-a'], 120_000],
      [['teacher-availability', 'org-a', 7, null], 120_000],
      [['substitute-recommendations', 'org-a', 5], 60_000],
      [['substitute-diagnostics', 'org-a', 5], 60_000],
      [['progression', 'org-a'], 120_000],
      [['classes', 'org-a', 11], 120_000],
      [['class-subjects', 'org-a', 11], 120_000],
      [['available-subjects', 'org-a', 11], 120_000],
      [['class-availability', 'org-a', 11, null], 120_000],
      [['courses', 'org-a', 5], 120_000],
      [['eligible-teachers', 'org-a', 7], 60_000],
      [['joint-candidates', 'org-a', 7, 4, null], 60_000],
      [['heatmap', 'org-a'], 120_000],
    ]
    for (const [key, gcTime] of expectations) {
      expect(gcTimeFor(key), JSON.stringify(key)).toBe(gcTime)
    }
  })

  it('keeps semi-static role catalog reads fresh for five minutes', async () => {
    const { queryClient, wrapper } = createHarness()
    renderHook(() => ({
      roleTypes: useRoleTypes(),
      roleSettings: useRoleSettings(),
      teacherRoles: useTeacherRoles(7),
      teacherRoleWeek: useTeacherRoleWeek(7, '2026-01-05'),
      meetings: useMeetings(),
    }), { wrapper })

    await waitFor(() => expect(
      queryClient.getQueryCache().getAll().every((query) => query.state.status === 'success'),
    ).toBe(true))
    const queries = queryClient.getQueryCache().getAll()
    expect(queries).toHaveLength(5)
    for (const query of queries) {
      expect(query.options.staleTime, String(query.queryKey)).toBe(300_000)
      expect(query.options.refetchOnWindowFocus, String(query.queryKey)).toBe(false)
    }
  })

  it('refreshes the availability heatmap after saving teacher availability', async () => {
    for (const [createHook, variables] of [
      [useSaveAvailability, { payload: { alternation_start: null, slots: [], lunch: [] } }],
      [useSaveTeacherAvailability, { teacherId: 7, payload: { alternation_start: null, slots: [], lunch: [] } }],
    ]) {
      const { queryClient, wrapper } = createHarness()
      queryClient.setQueryData(['heatmap', 'org-a'], [])
      queryClient.setQueryData(['heatmap', 'org-b'], [])
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
      const mutation = renderHook(() => createHook(), { wrapper })

      await act(() => mutation.result.current.mutateAsync(variables))

      const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
      expect(keys).toContainEqual(['heatmap', 'org-a'])
      expect(keys).not.toContainEqual(['heatmap', 'org-b'])
      expect(queryClient.getQueryState(['heatmap', 'org-a']).isInvalidated).toBe(true)
      expect(queryClient.getQueryState(['heatmap', 'org-b']).isInvalidated).toBe(false)
    }
  })

  it('refreshes class and course views when rooms, subjects, courses or room types change', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const keys = () => invalidate.mock.calls.map(([options]) => options.queryKey)

    const updateRoom = renderHook(() => useUpdateRoom(), { wrapper })
    await act(() => updateRoom.result.current.mutateAsync({ id: 1, name: 'N1' }))
    expect(keys()).toEqual(expect.arrayContaining([
      ['rooms', 'org-a'],
      ['room-types', 'org-a'],
      ['classes', 'org-a'],
    ]))
    invalidate.mockClear()

    const deleteRoom = renderHook(() => useDeleteRoom(), { wrapper })
    await act(() => deleteRoom.result.current.mutateAsync(1))
    expect(keys()).toContainEqual(['classes', 'org-a'])
    invalidate.mockClear()

    const updateRoomType = renderHook(() => useUpdateRoomType(), { wrapper })
    await act(() => updateRoomType.result.current.mutateAsync({ id: 2, name: 'Oficina' }))
    expect(keys()).toEqual(expect.arrayContaining([
      ['room-types', 'org-a'],
      ['rooms', 'org-a'],
      ['subjects', 'org-a'],
      ['classes', 'org-a'],
    ]))
    invalidate.mockClear()

    const updateSubject = renderHook(() => useUpdateSubject(), { wrapper })
    await act(() => updateSubject.result.current.mutateAsync({ id: 3, name: 'Matemática' }))
    expect(keys()).toEqual(expect.arrayContaining([
      ['subjects', 'org-a'],
      ['courses', 'org-a'],
      ['classes', 'org-a'],
      ['class-subjects', 'org-a'],
    ]))
    invalidate.mockClear()

    const deleteSubject = renderHook(() => useDeleteSubject(), { wrapper })
    await act(() => deleteSubject.result.current.mutateAsync(3))
    expect(keys()).toEqual(expect.arrayContaining([
      ['classes', 'org-a'],
      ['class-subjects', 'org-a'],
    ]))
    invalidate.mockClear()

    const updateCourse = renderHook(() => useUpdateCourse(), { wrapper })
    await act(() => updateCourse.result.current.mutateAsync({ courseId: 5, data: { name: 'TIS' } }))
    expect(keys()).toContainEqual(['classes', 'org-a'])
  })

  it('scopes member reads and invalidations to the active organization', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const reads = renderHook(() => ({
      current: useCurrentMember(),
      members: useMembers({ includeArchived: true }),
      teachers: useTeachers(),
    }), { wrapper })

    await waitFor(() => expect(reads.result.current.current.isSuccess).toBe(true))
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey)).toEqual(expect.arrayContaining([
      ['current-member', 'org-a'],
      ['members', 'org-a', true],
      ['teachers', 'org-a'],
    ]))
    expect(apiClient.get).toHaveBeenCalledWith('/members', {
      params: { include_archived: true },
    })
    expect(apiClient.get).toHaveBeenCalledWith('/teachers/', { params: { limit: 10000 } })
    expect(apiClient.get).toHaveBeenCalledWith('/members/me', {
      headers: { Authorization: 'Bearer test_token_123' },
    })

    const mutation = renderHook(() => useCreateMember(), { wrapper })
    await act(() => mutation.result.current.mutateAsync({ name: 'Ana' }))
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['members', 'org-a'],
      ['current-member', 'org-a'],
      ['teachers', 'org-a'],
      ['eligible-teachers', 'org-a'],
      ['classes', 'org-a'],
      ['class-subjects', 'org-a'],
      ['heatmap', 'org-a'],
    ]))
  })

  it('loads the current member while the organization session is still pending', async () => {
    setClerkState({ orgId: 'org-a', isSignedIn: true, isLoaded: true, sessionStatus: 'pending' })
    const { wrapper } = createHarness()
    const current = renderHook(() => useCurrentMember(), { wrapper })

    await waitFor(() => expect(current.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/members/me', {
      headers: { Authorization: 'Bearer test_token_123' },
    })
  })

  it('drops the previous organization member when switching into a completed school', async () => {
    const { wrapper } = createHarness()
    apiClient.get.mockResolvedValueOnce({
      foundation_status: 'IN_PROGRESS',
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
      default_mode: 'admin',
      can_manage_foundation: true,
    })
    const current = renderHook(() => useCurrentMember(), { wrapper })
    await waitFor(() => expect(current.result.current.isSuccess).toBe(true))
    expect(getMemberRoute(current.result.current.data)).toBe(ROUTE_FOUNDATION)

    let resolveOrgB
    apiClient.get.mockImplementation(
      () => new Promise((resolve) => { resolveOrgB = resolve }),
    )
    setClerkState({ orgId: 'org-b' })
    current.rerender()

    // The incomplete organization of the previous tenant must never leak into
    // the new school while its member request is still pending.
    await waitFor(() => expect(current.result.current.data).toBeUndefined())
    expect(current.result.current.isPending).toBe(true)
    expect(getMemberRoute(current.result.current.data)).toBe(ROUTE_FOUNDATION_WAITING)

    await act(async () => {
      resolveOrgB({
        foundation_status: 'COMPLETED',
        access_status: 'active',
        lifecycle_status: 'active',
        capabilities: ['admin'],
        default_mode: 'admin',
        can_manage_foundation: false,
      })
    })

    await waitFor(() =>
      expect(current.result.current.data?.foundation_status).toBe('COMPLETED'),
    )
    expect(getMemberRoute(current.result.current.data)).toBe(ROUTE_DASHBOARD)
    expect(current.result.current.data.can_manage_foundation).toBe(false)
  })

  it('keeps member mutations pending until invalidated queries finish', async () => {
    const { queryClient, wrapper } = createHarness()
    const pendingInvalidations = []
    vi.spyOn(queryClient, 'invalidateQueries').mockImplementation((options) => (
      new Promise((resolve) => pendingInvalidations.push({ options, resolve }))
    ))
    const mutation = renderHook(() => useCreateMember(), { wrapper })

    const mutationPromise = mutation.result.current.mutateAsync({ name: 'Ana' })
    await waitFor(() => expect(pendingInvalidations).toHaveLength(11))
    expect(mutation.result.current.isPending).toBe(true)

    pendingInvalidations.forEach(({ resolve }) => resolve())
    await mutationPromise
    await waitFor(() => expect(mutation.result.current.isPending).toBe(false))
  })

  it('keeps foundation completion pending until all dependent caches reconcile', async () => {
    const { queryClient, wrapper } = createHarness()
    const pendingInvalidations = []
    vi.spyOn(queryClient, 'invalidateQueries').mockImplementation((options) => (
      new Promise((resolve) => pendingInvalidations.push({ options, resolve }))
    ))
    const mutation = renderHook(() => useCompleteFoundation(), { wrapper })

    const mutationPromise = mutation.result.current.mutateAsync({ expected_version: 1, confirmed: true })
    await waitFor(() => expect(pendingInvalidations).toHaveLength(9))
    expect(mutation.result.current.isPending).toBe(true)

    pendingInvalidations.forEach(({ resolve }) => resolve())
    await mutationPromise
    await waitFor(() => expect(mutation.result.current.isPending).toBe(false))
  })

  it('reconciles foundation status on draft autosave only while the foundation has not started', async () => {
    const run = async (cachedStatus, expectStatusInvalidation) => {
      const { queryClient, wrapper } = createHarness()
      if (cachedStatus !== undefined) {
        queryClient.setQueryData(['foundation-status', 'org-a'], { foundation_status: cachedStatus })
      }
      const saved = { version: 2, current_step: 'period', data: { values: {} } }
      apiClient.put.mockResolvedValue(saved)
      const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
      const mutation = renderHook(() => useSaveFoundationDraft(), { wrapper })

      await act(() => mutation.result.current.mutateAsync({
        expected_version: 1,
        current_step: 'period',
        data: {},
      }))

      expect(apiClient.put).toHaveBeenCalledWith('/foundation/draft', {
        expected_version: 1,
        current_step: 'period',
        data: {},
      })
      expect(queryClient.getQueryData(['foundation-draft', 'org-a'])).toEqual(saved)
      const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
      expect(keys).toEqual(expect.arrayContaining([
        ['org-settings', 'org-a'],
        ['calendar-events', 'org-a'],
      ]))
      if (expectStatusInvalidation) {
        expect(keys).toContainEqual(['foundation-status', 'org-a'])
      } else {
        expect(keys).not.toContainEqual(['foundation-status', 'org-a'])
      }
    }

    await run('IN_PROGRESS', false)
    await run('NOT_STARTED', true)
    await run(undefined, true)
  })

  it('does not execute organization reads without an active organization', async () => {
    setClerkState({ orgId: null })
    const { wrapper } = createHarness()
    renderHook(() => ({
      current: useCurrentMember(),
      courses: useCourses(),
      roomTypes: useRoomTypes(),
      occurrences: useOccurrences(),
      scheduler: useSchedulerStatus(),
    }), { wrapper })

    await waitFor(() => expect(apiClient.get).not.toHaveBeenCalled())
  })

  it('uses tenant keys and prerequisites for all catalog reads', async () => {
    const { queryClient, wrapper } = createHarness()
    const reads = renderHook(() => ({
      available: useAvailableSubjects(3),
      classes: useClasses(),
      classSubjects: useClassSubjects(3),
      courses: useCourses(),
      eligible: useEligibleTeachers(7),
      rooms: useRooms(),
      roomTypes: useRoomTypes(),
      subjects: useSubjects(),
      timeslots: useTimeslots(),
    }), { wrapper })

    await waitFor(() => expect(reads.result.current.eligible.isSuccess).toBe(true))
    const keys = queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey)
    expect(keys).toEqual(expect.arrayContaining([
      ['rooms', 'org-a'],
      ['room-types', 'org-a'],
      ['subjects', 'org-a'],
      ['courses', 'org-a'],
      ['classes', 'org-a'],
      ['timeslots', 'org-a'],
      ['class-subjects', 'org-a', 3],
      ['available-subjects', 'org-a', 3],
      ['eligible-teachers', 'org-a', 7],
    ]))
    expect(apiClient.get).toHaveBeenCalledWith('/rooms/')
    expect(apiClient.get).toHaveBeenCalledWith('/room-types/')
    expect(apiClient.get).toHaveBeenCalledWith('/subjects/')
  })

  it('loads per-day grid versions for the selected week', async () => {
    const rangePayload = {
      days: [{ date: '2026-09-21', version_id: 1, effective_date: '2025-09-15', blocks: [] }],
      transition_date: null,
    }
    apiClient.get.mockImplementation((url) => Promise.resolve(
      url === '/timeslots/range' ? rangePayload : [],
    ))
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useWeekGridVersions('2026-09-21'), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/timeslots/range', {
      params: { from_date: '2026-09-21', to_date: '2026-09-27' },
    })
    expect(read.result.current.data).toEqual(rangePayload)
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['timeslots', 'org-a', 'range', '2026-09-21'])
  })

  it('asks for the hours of the building of a class', async () => {
    const { queryClient, wrapper } = createHarness()
    renderHook(() => useWeekGridVersions('2026-09-21', { classId: 5 }), { wrapper })

    await waitFor(() => expect(apiClient.get).toHaveBeenCalledWith('/timeslots/range', {
      params: { from_date: '2026-09-21', to_date: '2026-09-27', class_id: 5 },
    }))
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['timeslots', 'org-a', 'range', '2026-09-21', 'class', 5])
  })

  it('asks for the hours of the building of a room', async () => {
    const { queryClient, wrapper } = createHarness()
    renderHook(() => useWeekGridVersions('2026-09-21', { buildingId: 2 }), { wrapper })

    await waitFor(() => expect(apiClient.get).toHaveBeenCalledWith('/timeslots/range', {
      params: { from_date: '2026-09-21', to_date: '2026-09-27', building_id: 2 },
    }))
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['timeslots', 'org-a', 'range', '2026-09-21', 'building', 2])
  })

  it('does not request grid versions without a week', async () => {
    const { wrapper } = createHarness()
    renderHook(() => useWeekGridVersions(''), { wrapper })

    await waitFor(() => expect(apiClient.get).not.toHaveBeenCalled())
  })

  it('refreshes room type counts after room mutations', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCreateRoom(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ name: 'Sala 2', room_type_id: 11, capacity: 24 }))

    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toContainEqual(['room-types', 'org-a'])
  })

  it('keeps subject-dependent course invalidation inside catalog mutations', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCreateSubject(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ name: 'Matemática' }))

    expect(apiClient.post).toHaveBeenCalledWith('/subjects/', { name: 'Matemática' })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['subjects', 'org-a'],
      ['courses', 'org-a'],
      ['room-types', 'org-a'],
    ]))
  })

  it('changes the block settings of several subjects in one request', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useUpdateSubjectBlockSettings(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ subject_ids: [1, 2], is_concentrated: true }))

    expect(apiClient.patch).toHaveBeenCalledWith('/subjects/block-settings', { subject_ids: [1, 2], is_concentrated: true })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toContainEqual(['subjects', 'org-a'])
  })

  it('refreshes the rooms that list a deleted class as their home class', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useDeleteCourseClass(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ courseId: 7, classId: 11 }))

    expect(apiClient.delete).toHaveBeenCalledWith('/courses/7/classes/11')
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['courses', 'org-a'],
      ['classes', 'org-a'],
      ['rooms', 'org-a'],
      ['scheduler-deadline-authorizations', 'org-a'],
    ]))
  })

  it('reads the hours of a class again after a change of its days in another building', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCreateClassBuildingDay(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ classId: 11, payload: { weekday: 0 } }))

    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toContainEqual(['timeslots', 'org-a'])
  })

  it('updates a class through its course and refreshes tenant catalog queries', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useUpdateCourseClass(), { wrapper })
    const data = { name: '10.º B', size: 25 }

    await act(() => mutation.result.current.mutateAsync({ courseId: 7, classId: 11, data }))

    expect(apiClient.patch).toHaveBeenCalledWith('/courses/7/classes/11', data)
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['timeslots', 'org-a'],
      ['courses', 'org-a'],
      ['classes', 'org-a'],
      ['rooms', 'org-a'],
      ['readiness-bases', 'org-a'],
    ]))
  })

  it('reads, saves, and copies class availability with tenant keys and invalidations', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const read = renderHook(() => useClassAvailability({ classId: 9, onDate: '2031-01-01' }), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/classes/9/availability', {
      params: { on_date: '2031-01-01' },
    })
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['class-availability', 'org-a', 9, '2031-01-01'])
    read.unmount()

    const save = renderHook(() => useSaveClassAvailability(), { wrapper })
    const payload = { slots: [{ timeslot_id: 11, score: 0 }] }
    await act(() => save.result.current.mutateAsync({
      classId: 9, payload, onDate: '2031-01-01',
    }))
    expect(apiClient.put).toHaveBeenCalledWith('/classes/9/availability', payload, {
      params: { on_date: '2031-01-01' },
    })
    expect(queryClient.getQueryData(['class-availability', 'org-a', 9, '2031-01-01'])).toEqual({ ...payload, submitted: true })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['class-availability', 'org-a'],
      ['dashboard', 'org-a'],
      ['readiness-bases', 'org-a'],
      ['scheduler-prevalidation', 'org-a'],
    ]))

    invalidate.mockClear()
    const copy = renderHook(() => useCopyClassAvailability(), { wrapper })
    await act(() => copy.result.current.mutateAsync({
      classId: 9, targetClassIds: [3, 4], onDate: '2031-01-01',
    }))
    expect(apiClient.post).toHaveBeenCalledWith('/classes/9/availability/copy', {
      target_class_ids: [3, 4],
    }, { params: { on_date: '2031-01-01' } })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['class-availability', 'org-a'],
      ['readiness-bases', 'org-a'],
    ]))
  })

  it('sends only the provided class-subject fields and preserves teacher_id null', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useUpdateClassSubject(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ classId: 4, subjectId: 7, teacherId: null }))
    await act(() => mutation.result.current.mutateAsync({ classId: 4, subjectId: 7, moduleIds: [3, 1] }))

    expect(apiClient.patch).toHaveBeenCalledWith('/classes/4/subjects/7', { teacher_id: null })
    expect(apiClient.patch).toHaveBeenCalledWith('/classes/4/subjects/7', { module_ids: [3, 1] })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['classes', 'org-a'],
      ['teacher-progress', 'org-a'],
      ['dashboard', 'org-a'],
      ['readiness-bases', 'org-a'],
    ]))
  })

  it('sends only the defined fields and refreshes the class, teacher progress, and preparation queries', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const setQueryData = vi.spyOn(queryClient, 'setQueryData')
    const response = { id: 7, subject_id: 7, modules: [{ id: 1, selected: false }] }
    apiClient.patch.mockResolvedValue(response)
    const mutation = renderHook(() => useUpdateClassSubject(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ classId: 4, subjectId: 7, moduleIds: [2, 3] }))

    expect(apiClient.patch).toHaveBeenCalledWith('/classes/4/subjects/7', { module_ids: [2, 3] })
    expect(setQueryData).toHaveBeenCalledWith(['class-subjects', 'org-a', 4], response)
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['classes', 'org-a'],
      ['teacher-progress', 'org-a'],
      ['dashboard', 'org-a'],
      ['readiness-bases', 'org-a'],
    ]))
  })

  it('invalidates the other joint member class caches after a teacher update', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const response = {
      class_name: '10.º A',
      subjects: [
        { subject_id: 7, joint_group: { id: 3, classes: [{ class_id: 11 }, { class_id: 12 }] } },
      ],
    }
    apiClient.patch.mockResolvedValue(response)
    queryClient.setQueryData(['class-subjects', 'org-a', 11], { subjects: [] })
    queryClient.setQueryData(['class-subjects', 'org-a', 12], { subjects: [] })
    const mutation = renderHook(() => useUpdateClassSubject(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ classId: 11, subjectId: 7, teacherId: 9 }))

    expect(apiClient.patch).toHaveBeenCalledWith('/classes/11/subjects/7', { teacher_id: 9 })
    expect(queryClient.getQueryData(['class-subjects', 'org-a', 11])).toEqual(response)
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['class-subjects', 'org-a', 12],
      ['joint-candidates', 'org-a'],
      ['classes', 'org-a'],
      ['teacher-progress', 'org-a'],
      ['readiness-bases', 'org-a'],
    ]))
  })

  it('loads the joint candidates for the selected subject and class', async () => {
    apiClient.get.mockResolvedValue([
      { class_id: 5, selected_module_ids: [1, 2], started_module_ids: [1] },
    ])
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useJointCandidates(7, 4), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/subjects/7/joint-candidates', {
      params: { class_id: 4 },
    })
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['joint-candidates', 'org-a', 7, 4, null])
  })

  it('loads the current joint group members with the optional group id', async () => {
    apiClient.get.mockResolvedValue([
      { class_id: 4, name: '10.º A', selected_module_ids: [1], started_module_ids: [] },
    ])
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useJointCandidates(7, 4, 9), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/subjects/7/joint-candidates', {
      params: { class_id: 4, group_id: 9 },
    })
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['joint-candidates', 'org-a', 7, 4, 9])
  })

  it('requests the source class facts when include_source is set', async () => {
    apiClient.get.mockResolvedValue([
      { class_id: 4, name: '10.º A', selected_module_ids: [1], started_module_ids: [1] },
    ])
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useJointCandidates(7, 4, null, true), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/subjects/7/joint-candidates', {
      params: { class_id: 4, include_source: true },
    })
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['joint-candidates', 'org-a', 7, 4, null, 'include_source'])
  })

  it('invalidates every member class after creating a joint group', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    apiClient.post.mockResolvedValue({ id: 9 })
    const mutation = renderHook(() => useCreateJointGroup(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({
      subjectId: 7,
      classIds: [4, 5],
      moduleIds: [1, 2],
      teacherId: 3,
    }))

    expect(apiClient.post).toHaveBeenCalledWith('/joint-lesson-groups', {
      subject_id: 7,
      class_ids: [4, 5],
      module_ids: [1, 2],
      teacher_id: 3,
    })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['class-subjects', 'org-a', 4],
      ['class-subjects', 'org-a', 5],
      ['classes', 'org-a'],
      ['readiness-bases', 'org-a'],
      ['joint-candidates', 'org-a'],
    ]))
  })

  it('invalidates new and old member classes after updating a joint group', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    apiClient.put.mockResolvedValue({ id: 9 })
    const mutation = renderHook(() => useUpdateJointGroup(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({
      groupId: 9,
      classIds: [5, 6],
      previousClassIds: [4],
      moduleIds: [1],
      teacherId: 3,
    }))

    expect(apiClient.put).toHaveBeenCalledWith('/joint-lesson-groups/9', {
      class_ids: [5, 6],
      module_ids: [1],
      teacher_id: 3,
    })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['class-subjects', 'org-a', 5],
      ['class-subjects', 'org-a', 6],
      ['class-subjects', 'org-a', 4],
      ['classes', 'org-a'],
      ['joint-candidates', 'org-a'],
    ]))
  })

  it('invalidates the former member classes after deleting a joint group', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    apiClient.delete.mockResolvedValue(undefined)
    const mutation = renderHook(() => useDeleteJointGroup(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ groupId: 9, classIds: [4, 5] }))

    expect(apiClient.delete).toHaveBeenCalledWith('/joint-lesson-groups/9')
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['class-subjects', 'org-a', 4],
      ['class-subjects', 'org-a', 5],
      ['classes', 'org-a'],
      ['readiness-bases', 'org-a'],
      ['joint-candidates', 'org-a'],
    ]))
  })

  it('sends class_ids when deciding a joint occurrence', async () => {
    const { wrapper } = createHarness()
    const mutation = renderHook(() => useUpdateOccurrence(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({
      id: 9,
      status: 'GAP',
      version: 2,
      classIds: [4, 5],
    }))

    expect(apiClient.patch).toHaveBeenCalledWith('/occurrences/9', {
      status: 'GAP',
      version: 2,
      substitute_teacher_id: null,
      substitute_subject_id: null,
      class_ids: [4, 5],
    })
  })

  it('caches the updated class-subjects response after a module change', async () => {
    const { queryClient, wrapper } = createHarness()
    const payload = { class_id: 4, class_name: 'TEE', subjects: [] }
    apiClient.patch.mockResolvedValue(payload)
    const mutation = renderHook(() => useUpdateClassSubject(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ classId: 4, subjectId: 7, moduleIds: [] }))

    expect(queryClient.getQueryData(['class-subjects', 'org-a', 4])).toEqual(payload)
  })

  it('passes occurrence and debt filters as Axios params and reads pending lesson approvals', async () => {
    apiClient.get.mockImplementation((url) => Promise.resolve(url === '/occurrences/' ? [] : []))
    const { wrapper } = createHarness()
    const reads = renderHook(() => ({
      debts: useDebts({ classId: 4 }),
      occurrences: useOccurrences({
        classId: 4,
        dateFrom: '2026-09-01',
        dateTo: '2026-09-30',
        status: 'OPEN',
      }),
      approvals: useLessonApprovals(),
    }), { wrapper })

    await waitFor(() => expect(reads.result.current.approvals.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/occurrences/', { params: {
      class_id: 4,
      date_from: '2026-09-01',
      date_to: '2026-09-30',
      status: 'OPEN',
    } })
    expect(apiClient.get).toHaveBeenCalledWith('/occurrences/debts', {
      params: { class_id: 4 },
    })
    expect(apiClient.get).toHaveBeenCalledWith('/lesson-approvals/')
  })

  it('reads dashboard insights under the dashboard root so operational changes refresh them', async () => {
    apiClient.get.mockResolvedValue({ weeks: [] })
    const { queryClient, wrapper } = createHarness()
    const insights = renderHook(() => useDashboardInsights(), { wrapper })

    await waitFor(() => expect(insights.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/dashboard/insights')
    expect(queryClient.getQueryData(['dashboard', 'org-a', 'insights'])).toEqual({ weeks: [] })
  })

  it('invalidates operational tenant roots after an occurrence update', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useUpdateOccurrence(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ id: 9, status: 'GAP', version: 2 }))

    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['occurrences', 'org-a'],
      ['debts', 'org-a'],
      ['weekSchedule', 'org-a'],
      ['classes', 'org-a'],
    ]))
  })

  it('invalidates every operational root after cancelling an occurrence', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useCancelOccurrence(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ id: 9, version: 2 }))

    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['occurrences', 'org-a'],
      ['debts', 'org-a'],
      ['weekSchedule', 'org-a'],
      ['classes', 'org-a'],
      ['substitute-recommendations', 'org-a'],
      ['substitute-diagnostics', 'org-a'],
      ['dashboard', 'org-a'],
      ['teacher-progress', 'org-a'],
    ]))
  })

  it('asks for a limited diff, keys it by limit, and keeps the previous rows while the next limit loads', async () => {
    let resolveNext
    const first = { physical: [{ lesson_id: 1 }], groups: [], total_changes: 55 }
    const second = {
      physical: [{ lesson_id: 1 }, { lesson_id: 2 }],
      groups: [],
      total_changes: 55,
    }
    apiClient.get
      .mockResolvedValueOnce(first)
      .mockImplementationOnce(() => new Promise((resolve) => { resolveNext = resolve }))
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(({ limit }) => useScheduleDiff(11, true, limit), {
      wrapper,
      initialProps: { limit: 50 },
    })

    await waitFor(() => expect(read.result.current.data).toEqual(first))
    expect(apiClient.get).toHaveBeenLastCalledWith('/scheduler/drafts/11/diff', {
      params: { limit: 50 },
    })
    expect(queryClient.getQueryCache().find({
      queryKey: ['schedule-diff', 'org-a', 11, 50],
    })).toBeDefined()

    read.rerender({ limit: 100 })
    await waitFor(() => expect(apiClient.get).toHaveBeenCalledTimes(2))
    expect(apiClient.get).toHaveBeenLastCalledWith('/scheduler/drafts/11/diff', {
      params: { limit: 100 },
    })
    expect(read.result.current.data).toEqual(first)
    expect(read.result.current.isPlaceholderData).toBe(true)

    await act(async () => { resolveNext(second) })
    await waitFor(() => expect(read.result.current.data).toEqual(second))
  })

  it('defines scheduling keys, prerequisites, polling, and week params explicitly', async () => {
    apiClient.get.mockImplementation((url) => Promise.resolve(
      url.includes('/scheduler/jobs/') ? { status: 'RUNNING' } : {},
    ))
    const { queryClient, wrapper } = createHarness()
    const reads = renderHook(() => ({
      currentDraft: useCurrentDraftSummary(),
      diff: useScheduleDiff(11),
      horizon: useTeacherScheduleHorizon(),
      job: useScheduleTaskStatus(22),
      status: useSchedulerStatus(),
      week: useWeekSchedule(null, 8, '2026-09-07'),
    }), { wrapper })

    await waitFor(() => expect(reads.result.current.week.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/schedule/week', {
      params: { week_start: '2026-09-07', teacher_id: 8 },
    })
    const jobQuery = queryClient.getQueryCache().find({
      queryKey: ['scheduler-job', 'org-a', 22],
    })
    expect(jobQuery.options.refetchInterval({ state: { data: { status: 'RUNNING' } } })).toBe(5000)
    expect(jobQuery.options.refetchInterval({ state: { data: { status: 'SUCCEEDED' } } })).toBe(false)
    expect(jobQuery.options.refetchInterval({ state: { data: { status: 'STALE' } } })).toBe(false)
  })

  it('polls the teacher schedule horizon only while the window is active', async () => {
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useTeacherScheduleHorizon({ refetchInterval: 30_000 }), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    const query = queryClient.getQueryCache().find({
      queryKey: ['teacherScheduleHorizon', 'org-a'],
    })
    expect(query.options.refetchInterval).toBe(30_000)
    expect(query.options.refetchIntervalInBackground).toBe(false)
  })

  it('sends proposal_id and keys the week query by proposal when a proposal is previewed', async () => {
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useWeekSchedule(null, 8, '2026-09-07', 7), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/schedule/week', {
      params: { week_start: '2026-09-07', teacher_id: 8, proposal_id: 7 },
    })
    expect(queryClient.getQueryCache().find({
      queryKey: ['weekSchedule', 'org-a', null, 8, '2026-09-07', 7],
    })).toBeDefined()
  })

  it('omits proposal_id from the request and the query key when no proposal is previewed', async () => {
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useWeekSchedule(null, 8, '2026-09-07'), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    const [, { params }] = apiClient.get.mock.calls.at(-1)
    expect(params).not.toHaveProperty('proposal_id')
    expect(queryClient.getQueryCache().find({
      queryKey: ['weekSchedule', 'org-a', null, 8, '2026-09-07'],
    })).toBeDefined()
  })

  it('sends room_id and keys the week query by room when filtering by room', async () => {
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useWeekSchedule(null, null, '2026-09-07', null, 5), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/schedule/week', {
      params: { week_start: '2026-09-07', room_id: 5 },
    })
    expect(queryClient.getQueryCache().find({
      queryKey: ['weekSchedule', 'org-a', null, null, '2026-09-07', 'room', 5],
    })).toBeDefined()
  })

  it('keeps polling a job that starts without data after a transient failure and recovers to SUCCEEDED', async () => {
    vi.useFakeTimers()
    focusManager.setFocused(true)
    const { queryClient, wrapper } = createHarness()
    apiClient.get
      .mockRejectedValueOnce(Object.assign(new Error('transient'), { response: { status: 503 } }))
      .mockResolvedValue({ status: 'SUCCEEDED' })
    const read = renderHook(() => useScheduleTaskStatus(77), { wrapper })
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(read.result.current.isError).toBe(true)

      const jobQuery = queryClient.getQueryCache().find({ queryKey: ['scheduler-job', 'org-a', 77] })
      expect(jobQuery.options.refetchInterval(jobQuery)).toBe(5000)

      await act(async () => { await vi.advanceTimersByTimeAsync(5001) })
      expect(read.result.current.data).toEqual({ status: 'SUCCEEDED' })

      const callsAfterSucceeded = apiClient.get.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(10001) })
      expect(apiClient.get.mock.calls.length).toBe(callsAfterSucceeded)
    } finally {
      read.unmount()
      queryClient.clear()
      vi.useRealTimers()
      focusManager.setFocused(undefined)
    }
  })

  it('keeps polling a running job after a transient failure and recovers to SUCCEEDED', async () => {
    vi.useFakeTimers()
    focusManager.setFocused(true)
    const { queryClient, wrapper } = createHarness()
    apiClient.get
      .mockResolvedValueOnce({ status: 'RUNNING' })
      .mockRejectedValueOnce(Object.assign(new Error('transient'), { response: { status: 503 } }))
      .mockResolvedValue({ status: 'SUCCEEDED' })
    const read = renderHook(() => useScheduleTaskStatus(78), { wrapper })
    try {
      await act(async () => { await vi.advanceTimersByTimeAsync(0) })
      expect(read.result.current.data).toEqual({ status: 'RUNNING' })

      await act(async () => { await vi.advanceTimersByTimeAsync(5001) })
      const jobQuery = queryClient.getQueryCache().find({ queryKey: ['scheduler-job', 'org-a', 78] })
      expect(read.result.current.data).toEqual({ status: 'RUNNING' })
      expect(jobQuery.state.error).toBeTruthy()
      expect(jobQuery.options.refetchInterval(jobQuery)).toBe(5000)

      await act(async () => { await vi.advanceTimersByTimeAsync(5001) })
      expect(read.result.current.data).toEqual({ status: 'SUCCEEDED' })

      const callsAfterSucceeded = apiClient.get.mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(10001) })
      expect(apiClient.get.mock.calls.length).toBe(callsAfterSucceeded)
    } finally {
      read.unmount()
      queryClient.clear()
      vi.useRealTimers()
      focusManager.setFocused(undefined)
    }
  })

  it('stops job polling on permanent errors and terminal statuses even after a failed poll', async () => {
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useScheduleTaskStatus(79), { wrapper })
    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))

    const jobQuery = queryClient.getQueryCache().find({ queryKey: ['scheduler-job', 'org-a', 79] })
    const intervalFor = (state) => jobQuery.options.refetchInterval({ state })

    for (const status of [401, 403, 404, 422]) {
      expect(intervalFor({ data: { status: 'RUNNING' }, error: { response: { status } } })).toBe(false)
    }
    for (const status of ['SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE', 'INFEASIBLE', 'INCONCLUSIVE']) {
      expect(intervalFor({ data: { status }, error: { response: { status: 503 } } })).toBe(false)
    }
    for (const status of [undefined, 408, 429, 500, 503]) {
      expect(intervalFor({ data: { status: 'RUNNING' }, error: { response: { status } } })).toBe(5000)
    }
  })

  it('owns draft and cancellation invalidation in scheduling mutations', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const approve = renderHook(() => useApproveDraft(), { wrapper })
    const cancel = renderHook(() => useCancelScheduleTask(), { wrapper })

    await act(() => approve.result.current.mutateAsync({ proposalId: 11 }))
    await act(() => cancel.result.current.mutateAsync(22))

    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
      ['schedule-diff', 'org-a'],
      ['weekSchedule', 'org-a'],
      ['scheduler-job', 'org-a', 22],
    ]))
  })

  it('reads the publication state with and without a target date', async () => {
    apiClient.get.mockResolvedValue({ enabled: true, published_until: null })
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useSchedulerPublication(), { wrapper })
    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenLastCalledWith('/scheduler/publication', { params: undefined })
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['scheduler-publication', 'org-a', null])

    const targeted = renderHook(() => useSchedulerPublication(true, '2026-04-07'), { wrapper })
    await waitFor(() => expect(targeted.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenLastCalledWith('/scheduler/publication', {
      params: { until: '2026-04-07' },
    })
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['scheduler-publication', 'org-a', '2026-04-07'])
  })

  it('publishes and changes the option while refreshing every visibility-dependent read', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const publish = renderHook(() => useSetPublication(), { wrapper })
    const settings = renderHook(() => useSetPublicationSettings(), { wrapper })

    await act(() => publish.result.current.mutateAsync({
      published_until: '2026-04-07',
      expected_published_until: '2026-03-08',
    }))
    expect(apiClient.post).toHaveBeenCalledWith('/scheduler/publication', {
      published_until: '2026-04-07',
      expected_published_until: '2026-03-08',
    })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-publication', 'org-a'],
      ['scheduler-status', 'org-a'],
      ['weekSchedule', 'org-a'],
      ['teacherScheduleHorizon', 'org-a'],
      ['teacher-role-week', 'org-a'],
    ]))

    invalidate.mockClear()
    await act(() => settings.result.current.mutateAsync({ enabled: true }))
    expect(apiClient.put).toHaveBeenCalledWith('/scheduler/publication/settings', { enabled: true })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-publication', 'org-a'],
      ['scheduler-status', 'org-a'],
      ['weekSchedule', 'org-a'],
      ['teacherScheduleHorizon', 'org-a'],
      ['teacher-role-week', 'org-a'],
    ]))
  })

  it('invalidates the weekly teacher roles only for the current organization after approving and saving availability', async () => {
    const runAndAssert = async (hookFactory, mutate) => {
      const { queryClient, wrapper } = createHarness()
      const current = ['teacher-role-week', 'org-a', 7, '2026-01-05']
      const other = ['teacher-role-week', 'org-b', 7, '2026-01-05']
      queryClient.setQueryData(current, { entries: [] })
      queryClient.setQueryData(other, { entries: [] })
      const mutation = renderHook(hookFactory, { wrapper })
      await act(() => mutation.result.current.mutateAsync(mutate))
      expect(queryClient.getQueryState(current).isInvalidated).toBe(true)
      expect(queryClient.getQueryState(other).isInvalidated).toBe(false)
    }

    await runAndAssert(() => useApproveDraft(), { proposalId: 11 })
    await runAndAssert(() => useSaveAvailability(), {
      payload: { alternation_start: null, slots: [], lunch: [] },
    })
    await runAndAssert(() => useSaveTeacherAvailability(), {
      teacherId: 7,
      payload: { alternation_start: null, slots: [], lunch: [] },
    })
  })

  it('clears the pending-draft prevalidation warning after rejecting a draft without touching another organization', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    queryClient.setQueryData(['scheduler-prevalidation', 'org-b', 'ADAPTIVE_REPAIR'], {
      status: 'READY_WITH_WARNINGS',
      issues: [{ code: 'PENDING_DRAFT' }],
    })
    apiClient.get
      .mockResolvedValueOnce({
        status: 'READY_WITH_WARNINGS',
        issues: [{ code: 'PENDING_DRAFT', severity: 'WARNING', message: 'Existe um rascunho pendente.', route: '/schedules' }],
      })
      .mockResolvedValue({ status: 'READY', issues: [] })
    const prevalidation = renderHook(() => usePrevalidation({ strategy: 'ADAPTIVE_REPAIR' }), { wrapper })
    await waitFor(() => expect(prevalidation.result.current.isSuccess).toBe(true))
    expect(prevalidation.result.current.data.issues).toHaveLength(1)

    const reject = renderHook(() => useRejectDraft(), { wrapper })
    await act(() => reject.result.current.mutateAsync(77))

    expect(apiClient.post).toHaveBeenCalledWith('/scheduler/drafts/77/reject')
    await waitFor(() => expect(prevalidation.result.current.data.issues).toHaveLength(0))
    expect(prevalidation.result.current.data.status).toBe('READY')

    const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
    expect(keys).toEqual(expect.arrayContaining([
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
      ['schedule-diff', 'org-a'],
      ['scheduler-prevalidation', 'org-a'],
    ]))
    expect(keys.every((key) => key[1] === 'org-a')).toBe(true)
    expect(keys).not.toEqual(expect.arrayContaining([['weekSchedule', 'org-a']]))
    expect(queryClient.getQueryData(['scheduler-prevalidation', 'org-b', 'ADAPTIVE_REPAIR']))
      .toEqual({ status: 'READY_WITH_WARNINGS', issues: [{ code: 'PENDING_DRAFT' }] })
  })

  it('reads and saves a teacher presence rule by teacher id with member and readiness invalidations', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const presence = { lunch_required: false, minimum_hours: 3, max_gap_hours: 1 }
    apiClient.get.mockResolvedValue(presence)
    apiClient.put.mockResolvedValue(presence)
    const read = renderHook(() => useTeacherPresence({ teacherId: 7 }), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/teachers/7/presence')
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['teacher-presence', 'org-a', 7])
    read.unmount()

    const save = renderHook(() => useSaveTeacherPresence(), { wrapper })
    await act(() => save.result.current.mutateAsync({ teacherId: 7, payload: presence }))

    expect(apiClient.put).toHaveBeenCalledWith('/teachers/7/presence', presence)
    expect(queryClient.getQueryData(['teacher-presence', 'org-a', 7])).toEqual(presence)
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['teacher-presence', 'org-a'],
      ['members', 'org-a'],
      ['readiness-bases', 'org-a'],
    ]))
  })

  it('does not read a teacher presence rule without a teacher id', async () => {
    const { wrapper } = createHarness()
    renderHook(() => useTeacherPresence({ teacherId: undefined }), { wrapper })

    await waitFor(() => expect(apiClient.get).not.toHaveBeenCalled())
  })

  it('reads the authenticated teacher presence rule with a tenant key', async () => {
    const { queryClient, wrapper } = createHarness()
    const presence = { lunch_required: true, minimum_hours: null, max_gap_hours: null }
    apiClient.get.mockResolvedValue(presence)
    const read = renderHook(() => useMyPresence(), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/teachers/me/presence')
    expect(queryClient.getQueryCache().getAll().map(({ queryKey }) => queryKey))
      .toContainEqual(['my-presence', 'org-a'])
  })

  it('invalidates the self presence rule when an admin changes the same teacher rule', async () => {
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    queryClient.setQueryData(['my-presence', 'org-a'], {
      lunch_required: true,
      minimum_hours: null,
      max_gap_hours: null,
    })
    const save = renderHook(() => useSaveTeacherPresence(), { wrapper })
    const presence = { lunch_required: false, minimum_hours: 3, max_gap_hours: 1 }

    await act(() => save.result.current.mutateAsync({ teacherId: 7, payload: presence }))

    expect(invalidate.mock.calls.map(([options]) => options.queryKey))
      .toContainEqual(['my-presence', 'org-a'])
  })

  it('reads, grants, and revokes deadline authorizations with tenant keys and invalidations', async () => {
    const authPayload = { items: [{ id: 1, class_id: 10, class_name: '10.º A' }] }
    apiClient.get.mockResolvedValue(authPayload)
    apiClient.post.mockResolvedValue(authPayload)
    const { queryClient, wrapper } = createHarness()
    queryClient.setQueryData(['scheduler-status', 'org-b'], { owner: 'org-b' })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    const disabledRead = renderHook(() => useDeadlineAuthorizations(false), { wrapper })
    await waitFor(() => expect(apiClient.get).not.toHaveBeenCalled())
    disabledRead.unmount()

    const read = renderHook(() => useDeadlineAuthorizations(), { wrapper })
    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/scheduler/deadline-authorizations')
    expect(queryClient.getQueryData(['scheduler-deadline-authorizations', 'org-a'])).toEqual(authPayload)
    read.unmount()

    const grant = renderHook(() => useGrantDeadlineAuthorizations(), { wrapper })
    await act(() => grant.result.current.mutateAsync([10, 11]))
    expect(apiClient.post).toHaveBeenCalledWith('/scheduler/deadline-authorizations', {
      class_ids: [10, 11],
    })
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-deadline-authorizations', 'org-a'],
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
    ]))
    expect(invalidate).not.toHaveBeenCalledWith(expect.objectContaining({
      queryKey: ['scheduler-status', 'org-b'],
    }))

    invalidate.mockClear()
    const revoke = renderHook(() => useRevokeDeadlineAuthorization(), { wrapper })
    await act(() => revoke.result.current.mutateAsync(10))
    expect(apiClient.delete).toHaveBeenCalledWith('/scheduler/deadline-authorizations/10')
    expect(invalidate.mock.calls.map(([options]) => options.queryKey)).toEqual(expect.arrayContaining([
      ['scheduler-deadline-authorizations', 'org-a'],
      ['scheduler-status', 'org-a'],
      ['scheduler-current-draft', 'org-a'],
    ]))
  })

  it('reads progression with a tenant-scoped key', async () => {
    const payload = { is_estimate: true, classes: [], teachers: [] }
    apiClient.get.mockResolvedValue(payload)
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useProgression(), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/progression')
    expect(queryClient.getQueryData(['progression', 'org-a'])).toEqual(payload)
  })

  it('refreshes progression when a class deadline authorization changes', async () => {
    apiClient.post.mockResolvedValue({ items: [] })
    apiClient.delete.mockResolvedValue(undefined)
    const { queryClient, wrapper } = createHarness()
    queryClient.setQueryData(['progression', 'org-a'], { classes: [] })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')

    const grant = renderHook(() => useGrantDeadlineAuthorizations(), { wrapper })
    await act(() => grant.result.current.mutateAsync([10]))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['progression', 'org-a'] })

    invalidate.mockClear()
    const revoke = renderHook(() => useRevokeDeadlineAuthorization(), { wrapper })
    await act(() => revoke.result.current.mutateAsync(10))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ['progression', 'org-a'] })
  })

  it('does not keep the previous week of places while the new week loads', async () => {
    let resolveNext
    const oldWeek = { lesson: { lesson_id: 11 }, lock: null, places: [{ date: '2026-09-16' }] }
    const newWeek = { lesson: { lesson_id: 11 }, lock: null, places: [{ date: '2026-09-23' }] }
    apiClient.get
      .mockResolvedValueOnce(oldWeek)
      .mockImplementationOnce(() => new Promise((resolve) => { resolveNext = resolve }))
    const { wrapper } = createHarness()
    const read = renderHook(({ weekStart }) => useLessonPlaces(11, weekStart), {
      wrapper,
      initialProps: { weekStart: '2026-09-14' },
    })

    await waitFor(() => expect(read.result.current.data).toEqual(oldWeek))
    expect(apiClient.get).toHaveBeenLastCalledWith('/lesson-edits/places', {
      params: { lesson_id: 11, week_start: '2026-09-14' },
    })

    read.rerender({ weekStart: '2026-09-21' })
    await waitFor(() => expect(apiClient.get).toHaveBeenCalledTimes(2))
    expect(read.result.current.data).toBeUndefined()
    expect(read.result.current.isPending).toBe(true)

    await act(async () => { resolveNext(newWeek) })
    await waitFor(() => expect(read.result.current.data).toEqual(newWeek))
  })

  it('asks for the week offers of a class week under the lesson-edits root', async () => {
    apiClient.get.mockResolvedValue([])
    const { queryClient, wrapper } = createHarness()
    const read = renderHook(() => useWeekOffers(4, '2026-09-14', { enabled: true }), { wrapper })

    await waitFor(() => expect(read.result.current.isSuccess).toBe(true))
    expect(apiClient.get).toHaveBeenCalledWith('/lesson-edits/week-offers', {
      params: { class_id: 4, week_start: '2026-09-14' },
    })
    const query = queryClient.getQueryCache().find({
      queryKey: ['lesson-edits', 'org-a', 'week-offers', 4, '2026-09-14'],
    })
    expect(query.options.staleTime).toBe(0)
    expect(query.options.gcTime).toBe(60_000)
  })

  it('does not ask for week offers until create mode is enabled', async () => {
    const { wrapper } = createHarness()
    renderHook(() => useWeekOffers(4, '2026-09-14', { enabled: false }), { wrapper })

    await waitFor(() => expect(apiClient.get).not.toHaveBeenCalled())
  })

  it('refreshes the week offers after creating a lesson', async () => {
    const key = ['lesson-edits', 'org-a', 'week-offers', 4, '2026-09-14']
    const { queryClient, wrapper } = createHarness()
    queryClient.setQueryData(key, [])
    apiClient.post.mockResolvedValueOnce({ edit_id: 1, lesson: null, notices: [] })
    const mutation = renderHook(() => useCreateLesson(), { wrapper })

    await act(() => mutation.result.current.mutateAsync({ assignment_id: 21 }))

    expect(queryClient.getQueryState(key).isInvalidated).toBe(true)
  })

  it('refreshes the timetable, and not the places, when the lesson to move no longer exists', async () => {
    apiClient.get.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'lesson_changed', message: 'Conflito.' } } },
    })
    const { queryClient, wrapper } = createHarness()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const read = renderHook(() => useLessonPlaces(11, '2026-09-14'), { wrapper })

    await waitFor(() => expect(read.result.current.isError).toBe(true))

    const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
    expect(keys).toContainEqual(['weekSchedule', 'org-a'])
    expect(keys).not.toContainEqual(['lesson-places', 'org-a'])
  })

  it('refreshes every lesson-edit query after moving a lesson', async () => {
    const keys = lessonEditQueries.map((root) => [root, 'org-a'])
    const { queryClient, wrapper } = createHarness()
    keys.forEach((key) => queryClient.setQueryData(key, []))
    apiClient.post.mockResolvedValueOnce({ edit_id: 1, lesson: null, notices: [] })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const mutation = renderHook(() => useMoveLesson(), { wrapper })
    const payload = {
      lesson_id: 11,
      shown_starts_at: '2026-09-15T07:30:00+00:00',
      shown_room_id: 4,
      date: '2026-09-16',
      start_time: '10:30:00',
      end_time: '11:30:00',
      room_id: 7,
    }

    await act(() => mutation.result.current.mutateAsync(payload))

    expect(apiClient.post).toHaveBeenCalledWith('/lesson-edits/move', payload)
    const invalidated = invalidate.mock.calls.map(([options]) => options.queryKey)
    for (const key of keys) {
      expect(invalidated).toContainEqual(key)
      expect(queryClient.getQueryState(key).isInvalidated).toBe(true)
    }
  })

  it('refreshes every lesson-edit query when a lesson edit fails with a stale state', async () => {
    const cases = [
      ['move', () => useMoveLesson(), { lesson_id: 11 }],
      ['create', () => useCreateLesson(), { assignment_id: 21 }],
      ['remove', () => useRemoveLesson(), { lesson_id: 11 }],
      ['undo', () => useUndoLessonEdit(), 7],
    ]

    for (const code of ['lesson_changed', 'lesson_edit_refused', 'lesson_edit_not_last', 'lesson_edit_locked']) {
      for (const [name, hook, variables] of cases) {
        const { queryClient, wrapper } = createHarness()
        const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
        apiClient.post.mockRejectedValueOnce({
          response: { status: 409, data: { detail: { code, message: 'Conflito.' } } },
        })
        const mutation = renderHook(hook, { wrapper })

        await act(async () => {
          await expect(mutation.result.current.mutateAsync(variables)).rejects.toBeDefined()
        })

        const keys = invalidate.mock.calls.map(([options]) => options.queryKey)
        for (const root of lessonEditQueries) {
          expect(keys, `${name}: ${code}: ${root}`).toContainEqual([root, 'org-a'])
        }
      }
    }
  })
})
