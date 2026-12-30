import { keepPreviousData, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useApiClient } from '../../ApiClientContext'
import { invalidatePreparationQueries } from '../readiness/data'
import { DYNAMIC_OPTS, EPHEMERAL_GC_TIME, HEAVY_GC_TIME, invalidateOrgQueries, orgQueryKey } from '../queryKeys'
import { getApiErrorCode } from '../../utils/apiErrors'
import { useOrganization, useAuth } from '@clerk/react'

const JOB_POLL_INTERVAL_MS = 5000
export const TERMINAL_JOB_STATUSES = ['SUCCEEDED', 'FAILED', 'CANCELLED', 'STALE', 'INFEASIBLE', 'INCONCLUSIVE']

// A client error (auth, permission, not found, invalid input) will not recover
// by waiting, so the poll stops. Everything else (offline, 408, 429, 5xx) is
// transient and keeps polling the same way `createQueryClient` retries it.
function isPermanentJobError(error) {
  const status = error?.response?.status
  return typeof status === 'number' && status >= 400 && status < 500
    && status !== 408 && status !== 429
}

export const useSchedulerStatus = () => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('scheduler-status', orgId),
    queryFn: async () => {
      return apiClient.get('/scheduler/status')
    },
    enabled: Boolean(orgId) && isLoaded,
    ...DYNAMIC_OPTS,
  })
}

export const useCurrentDraftSummary = (enabled = true) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('scheduler-current-draft', orgId),
    queryFn: async () => {
      return apiClient.get('/scheduler/drafts/current')
    },
    enabled: Boolean(orgId) && isLoaded && enabled,
    ...DYNAMIC_OPTS,
  })
}

/**
 * Diff entre um rascunho e o horário ativo.
 */
export const useScheduleDiff = (draftId, enabled = true, limit) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('schedule-diff', orgId, draftId, limit),
    queryFn: async () => {
      return apiClient.get(`/scheduler/drafts/${draftId}/diff`, { params: { limit } })
    },
    enabled: Boolean(orgId) && Boolean(draftId) && enabled,
    ...DYNAMIC_OPTS,
    gcTime: EPHEMERAL_GC_TIME,
    placeholderData: keepPreviousData,
  })
}

/**
 * Aprovação de rascunho — substitui o horário ativo pelo rascunho.
 */
export const useApproveDraft = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async ({ proposalId, expectedInputRevision = null }) => {
      return apiClient.post(`/scheduler/drafts/${proposalId}/approve`, {
        expected_input_revision: expectedInputRevision,
      })
    },
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, ['scheduler-status', 'scheduler-current-draft', 'schedule-diff', 'weekSchedule', 'teacher-role-week'])
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

/**
 * Rejeição de rascunho — elimina o rascunho sem alterar o ativo.
 */
export const useRejectDraft = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (draftId) => {
      return apiClient.post(`/scheduler/drafts/${draftId}/reject`)
    },
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, ['scheduler-status', 'scheduler-current-draft', 'schedule-diff'])
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

/**
 * Disparar geração com estratégia escolhida pelo servidor.
 * Retorna o job persistente, a estratégia e o motivo escolhidos pelo servidor.
 */
export const useGenerateSchedule = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async ({ idempotencyKey, expectedInputRevision = 0 } = {}) => {
      const key = idempotencyKey || globalThis.crypto.randomUUID()
      return apiClient.post('/scheduler/generate', {
        idempotency_key: key,
        expected_input_revision: expectedInputRevision,
      })
    },
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, ['scheduler-status', 'scheduler-current-draft', 'weekSchedule'])
    },
  })
}

/**
 * Verificar estado de uma tarefa Celery de geração.
 */
export const useScheduleTaskStatus = (jobId) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('scheduler-job', orgId, jobId),
    queryFn: async () => {
      return apiClient.get(`/scheduler/jobs/${jobId}`)
    },
    enabled: Boolean(orgId) && Boolean(jobId),
    // TanStack Query uses false to disable polling after terminal states.
    refetchInterval: (query) => { // NOSONAR
      if (TERMINAL_JOB_STATUSES.includes(query.state.data?.status)) return false
      if (isPermanentJobError(query.state.error)) return false
      return JOB_POLL_INTERVAL_MS
    },
    ...DYNAMIC_OPTS,
  })
}

/**
 * Solicita cancelamento de uma tarefa de geração em curso.
 */
export const useCancelScheduleTask = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async (jobId) => {
      return apiClient.post(`/scheduler/jobs/${jobId}/cancel`)
    },
    onSuccess: (_data, jobId) => {
      void queryClient.invalidateQueries({ queryKey: orgQueryKey('scheduler-job', orgId, jobId) })
      void invalidateOrgQueries(queryClient, orgId, ['scheduler-status'])
    },
  })
}

/**
 * Horário de uma semana para uma turma, professor ou sala.
 *
 * Retorna os blocos publicados cruzados com as ocorrencias reais.
 * Requer classId, teacherId ou roomId.
 */
export const useTeacherScheduleHorizon = ({ enabled = true, refetchInterval = false } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('teacherScheduleHorizon', orgId),
    queryFn: async () => {
      return apiClient.get('/schedule/me/horizon')
    },
    enabled: Boolean(orgId) && enabled,
    refetchInterval,
    refetchIntervalInBackground: false,
  })
}

export const useWeekSchedule = (classId, teacherId, weekStart, proposalId = null, roomId = null) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const enabled = Boolean(orgId)
    && Boolean(weekStart)
    && (Boolean(roomId) || Boolean(classId) !== Boolean(teacherId))
  const proposalScope = proposalId == null ? [] : [proposalId]
  const roomScope = roomId == null ? [] : ['room', roomId]
  return useQuery({
    queryKey: orgQueryKey('weekSchedule', orgId, classId, teacherId, weekStart, ...proposalScope, ...roomScope),
    queryFn: async () => {
      const params = { week_start: weekStart }
      if (classId) params.class_id = classId
      if (teacherId) params.teacher_id = teacherId
      if (roomId) params.room_id = roomId
      if (proposalId != null) params.proposal_id = proposalId
      return apiClient.get('/schedule/week', { params })
    },
    enabled,
    gcTime: HEAVY_GC_TIME,
  })
}

/**
 * Os sítios de uma semana onde uma aula publicada pode ficar, e porquê.
 * Sem frescura: o servidor volta a julgar cada sítio ao gravar.
 */
export const useLessonPlaces = (lessonId, weekStart) => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('lesson-places', orgId, lessonId, weekStart),
    queryFn: async () => {
      try {
        return await apiClient.get('/lesson-edits/places', {
          params: { lesson_id: lessonId, week_start: weekStart },
        })
      } catch (error) {
        // These places would fail again: only the rest of the timetable is read again.
        if (STALE_LESSON_EDIT_ERRORS.has(getApiErrorCode(error))) {
          void invalidateOrgQueries(
            queryClient, orgId, lessonEditQueries.filter((root) => root !== 'lesson-places'),
          )
        }
        throw error
      }
    },
    enabled: Boolean(orgId) && Boolean(lessonId) && Boolean(weekStart),
    staleTime: 0,
    gcTime: EPHEMERAL_GC_TIME,
  })
}

export const lessonEditQueries = [
  'weekSchedule',
  'lesson-places',
  'lesson-edits',
  'scheduler-status',
  'scheduler-current-draft',
  'schedule-diff',
]

const STALE_LESSON_EDIT_ERRORS = new Set([
  'lesson_changed',
  'lesson_edit_refused',
  'lesson_edit_not_last',
  'lesson_edit_locked',
])

function invalidateLessonEditQueries(queryClient, orgId) {
  void invalidateOrgQueries(queryClient, orgId, lessonEditQueries)
  void invalidatePreparationQueries(queryClient, orgId)
}

function staleLessonEditOnError(queryClient, orgId) {
  return (error) => {
    if (STALE_LESSON_EDIT_ERRORS.has(getApiErrorCode(error))) {
      invalidateLessonEditQueries(queryClient, orgId)
    }
  }
}

/**
 * Mover uma aula publicada à mão.
 */
export const useMoveLesson = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (payload) => apiClient.post('/lesson-edits/move', payload),
    onSuccess: () => {
      invalidateLessonEditQueries(queryClient, orgId)
    },
    onError: staleLessonEditOnError(queryClient, orgId),
  })
}

/**
 * As ofertas de todas as horas vazias de uma semana da turma.
 */
export const useWeekOffers = (classId, weekStart, { enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('lesson-edits', orgId, 'week-offers', classId, weekStart),
    queryFn: async () => apiClient.get('/lesson-edits/week-offers', {
      params: { class_id: classId, week_start: weekStart },
    }),
    enabled: Boolean(orgId) && Boolean(classId) && Boolean(weekStart) && Boolean(enabled),
    staleTime: 0,
    gcTime: EPHEMERAL_GC_TIME,
  })
}

/**
 * As disciplinas com horas por dar para uma hora vazia da turma, e porquê.
 */
export const useClassOffers = ({ classId, date, startTime, endTime } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('lesson-edits', orgId, 'offers', classId, date, startTime, endTime),
    queryFn: async () => apiClient.get('/lesson-edits/offers', {
      params: { class_id: classId, date, start_time: startTime, end_time: endTime },
    }),
    enabled: Boolean(orgId) && Boolean(classId) && Boolean(date) && Boolean(startTime) && Boolean(endTime),
    staleTime: 0,
    gcTime: EPHEMERAL_GC_TIME,
  })
}

/**
 * Criar uma aula numa hora vazia com horas por dar.
 */
export const useCreateLesson = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (payload) => apiClient.post('/lesson-edits/create', payload),
    onSuccess: () => {
      invalidateLessonEditQueries(queryClient, orgId)
    },
    onError: staleLessonEditOnError(queryClient, orgId),
  })
}

/**
 * Remover uma aula publicada: as horas voltam a ficar por colocar.
 */
export const useRemoveLesson = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (payload) => apiClient.post('/lesson-edits/remove', payload),
    onSuccess: () => {
      invalidateLessonEditQueries(queryClient, orgId)
    },
    onError: staleLessonEditOnError(queryClient, orgId),
  })
}

/**
 * Desfazer a última mudança de uma aula publicada.
 */
export const useUndoLessonEdit = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (editId) => apiClient.post(`/lesson-edits/${editId}/undo`),
    onSuccess: () => {
      invalidateLessonEditQueries(queryClient, orgId)
    },
    onError: staleLessonEditOnError(queryClient, orgId),
  })
}

/**
 * As últimas mudanças feitas à mão no horário publicado.
 */
export const useLessonEdits = (enabled = false) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('lesson-edits', orgId),
    queryFn: async () => apiClient.get('/lesson-edits'),
    enabled: Boolean(orgId) && Boolean(enabled),
    staleTime: 0,
    gcTime: EPHEMERAL_GC_TIME,
  })
}

const PUBLICATION_QUERIES = [
  'scheduler-publication',
  'scheduler-status',
  'weekSchedule',
  'teacherScheduleHorizon',
  'teacher-role-week',
  'lesson-edits',
  'occurrences',
  'dashboard',
]

export const useSchedulerPublication = (enabled = true, until = null) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('scheduler-publication', orgId, until ?? null),
    queryFn: async () => apiClient.get('/scheduler/publication', {
      params: until ? { until } : undefined,
    }),
    enabled: Boolean(orgId) && isLoaded && Boolean(enabled),
    ...DYNAMIC_OPTS,
  })
}

export const useSetPublication = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async (payload) => apiClient.post('/scheduler/publication', payload),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, PUBLICATION_QUERIES)
    },
  })
}

export const useSetPublicationSettings = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async (payload) => apiClient.put('/scheduler/publication/settings', payload),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, PUBLICATION_QUERIES)
    },
  })
}

export const useDeadlineAuthorizations = (enabled = true) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('scheduler-deadline-authorizations', orgId),
    queryFn: async () => apiClient.get('/scheduler/deadline-authorizations'),
    enabled: Boolean(orgId) && isLoaded && enabled,
    ...DYNAMIC_OPTS,
  })
}

export const useGrantDeadlineAuthorizations = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (classIds) => apiClient.post('/scheduler/deadline-authorizations', {
      class_ids: classIds,
    }),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, [
        'scheduler-deadline-authorizations',
        'scheduler-status',
        'scheduler-current-draft',
        'progression',
      ])
    },
  })
}

export const useRevokeDeadlineAuthorization = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (classId) => apiClient.delete(`/scheduler/deadline-authorizations/${classId}`),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, [
        'scheduler-deadline-authorizations',
        'scheduler-status',
        'scheduler-current-draft',
        'progression',
      ])
    },
  })
}
