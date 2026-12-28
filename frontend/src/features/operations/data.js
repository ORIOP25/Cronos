import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useApiClient } from '../../ApiClientContext'
import { invalidatePreparationQueries } from '../readiness/data'
import { EPHEMERAL_GC_TIME, HEAVY_GC_TIME, invalidateOrgQueries, orgQueryKey } from '../queryKeys'
import { useOrganization, useAuth } from '@clerk/react'

const DYNAMIC_OPTS = {
  staleTime: 1000 * 60 * 5, // 5 minutos de "frescura"
}

export const useOccurrences = ({ classId, dateFrom, dateTo, status, enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const params = {}
  if (classId) params.class_id = classId
  if (dateFrom) params.date_from = dateFrom
  if (dateTo) params.date_to = dateTo
  if (status) params.status = status

  return useQuery({
    queryKey: orgQueryKey('occurrences', orgId, classId, dateFrom, dateTo, status),
    queryFn: async () => {
      const data = await apiClient.get('/occurrences/', { params })
      if (Array.isArray(data)) return { items: data, total: data.length, limit: data.length, offset: 0 }
      return { items: data.items ?? [], total: data.total ?? 0, limit: data.limit ?? 100, offset: data.offset ?? 0 }
    },
    enabled: Boolean(orgId) && enabled,
    ...DYNAMIC_OPTS,
    gcTime: HEAVY_GC_TIME,
  })
}

/**
 * Lista de dívidas de horas agrupadas por turma/disciplina.
 */
export const useDebts = ({ classId } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const params = {}
  if (classId) params.class_id = classId

  return useQuery({
    queryKey: orgQueryKey('debts', orgId, classId),
    queryFn: () => apiClient.get('/occurrences/debts', { params }),
    enabled: Boolean(orgId),
    ...DYNAMIC_OPTS,
  })
}


/**
 * Ranking de recomendações para uma ocorrência específica.
 */
export const useSubstituteRecommendations = ({ occurrenceId } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('substitute-recommendations', orgId, occurrenceId),
    queryFn: async () => {
      return apiClient.get(`/occurrences/${occurrenceId}/substitutes/recommendations`)
    },
    enabled: Boolean(orgId) && Boolean(occurrenceId),
    ...DYNAMIC_OPTS,
    gcTime: EPHEMERAL_GC_TIME,
  })
}

const OCCURRENCE_QUERY_ROOTS = ['occurrences', 'debts', 'weekSchedule', 'classes', 'substitute-recommendations', 'substitute-diagnostics', 'dashboard', 'teacher-progress']

/**
 * Mutation para registar falta (GAP) ou substituição (SUBSTITUTED).
 */
export const useUpdateOccurrence = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async ({ id, status, version, substituteTeacherId, substituteSubjectId, classIds }) => {
      const payload = {
        status,
        version,
        substitute_teacher_id: substituteTeacherId ?? null,
        substitute_subject_id: substituteSubjectId ?? null,
      }
      if (classIds !== undefined) payload.class_ids = classIds
      return apiClient.patch(`/occurrences/${id}`, payload)
    },
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, OCCURRENCE_QUERY_ROOTS)
    },
  })
}

/**
 * Pré-visualiza uma falta de vários dias sem gravar nada.
 */
export const usePreviewAbsencePeriod = () => {
  const apiClient = useApiClient()

  return useMutation({
    mutationFn: (payload) => apiClient.post('/occurrences/absence-period/preview', payload),
  })
}

/**
 * Grava uma falta de vários dias. O lote é tudo ou nada no servidor.
 */
export const useSaveAbsencePeriod = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: (payload) => apiClient.post('/occurrences/absence-period', payload),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, OCCURRENCE_QUERY_ROOTS)
    },
  })
}

/**
 * Cancelar uma ocorrência (OPEN ou decidida), revertendo LessonLog → PENDING.
 */
export const useCancelOccurrence = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async ({ id, version, cancelCompletedSubstituteLog = false }) => {
      return apiClient.post(`/occurrences/${id}/cancel`, {
        version,
        cancel_completed_substitute_log: cancelCompletedSubstituteLog,
      })
    },
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, ['occurrences', 'debts', 'weekSchedule', 'classes', 'substitute-diagnostics', 'dashboard', 'teacher-progress'])
    },
  })
}

/**
 * Registar execução de aula (LessonLog).
 */
export const useUpsertLessonLog = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async ({ operationalBlockId, schedulerLessonId, payload }) => {
      let endpoint
      if (schedulerLessonId) {
        endpoint = `/schedule/lessons/${schedulerLessonId}/log`
      } else if (operationalBlockId) {
        endpoint = `/schedule/operational-blocks/${operationalBlockId}/log`
      } else {
        throw new Error('Não foi possível identificar a aula deste registo.')
      }
      return apiClient.put(endpoint, payload)
    },
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, ['weekSchedule', 'classes', 'occurrences', 'debts', 'dashboard', 'teacher-progress', 'lessonApprovals'])
    },
  })
}

// ============================================================
//  Aprovação de aulas (aula a aula)
// ============================================================

/**
 * Aulas dadas que aguardam a decisão do administrador.
 */
export const useLessonApprovals = () => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('lessonApprovals', orgId),
    queryFn: () => apiClient.get('/lesson-approvals/'),
    enabled: Boolean(orgId),
    ...DYNAMIC_OPTS,
  })
}

/**
 * Aprova ou rejeita uma ou mais aulas num único pedido.
 */
export const useDecideLessonApprovals = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id

  return useMutation({
    mutationFn: async (payload) => apiClient.post('/lesson-approvals/decisions', payload),
    onSuccess: () => {
      void invalidateOrgQueries(queryClient, orgId, ['lessonApprovals', 'weekSchedule', 'dashboard', 'classes', 'debts', 'teacher-progress', 'occurrences', 'scheduler-status'])
    },
  })
}

// ============================================================
//  Rascunhos e Diff de Horários
// ============================================================

/**
 * Lista rascunhos pendentes de aprovação para a organização do user.
 */
export const useDashboard = ({ enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('dashboard', orgId),
    queryFn: async () => {
      const data = await apiClient.get('/dashboard')
      if (!data || !['PREPARATION', 'OPERATIONAL'].includes(data.mode)) {
        throw new Error('Dashboard contract error: mode is missing or unknown.')
      }
      if (data.mode === 'PREPARATION' && (!data.bases || typeof data.bases !== 'object')) {
        throw new Error('Dashboard contract error: preparation bases are missing.')
      }
      if (data.mode === 'PREPARATION' && (!data.prevalidation || typeof data.prevalidation !== 'object')) {
        throw new Error('Dashboard contract error: preparation prevalidation is missing.')
      }
      return data
    },
    enabled: Boolean(orgId) && enabled,
    ...DYNAMIC_OPTS,
    refetchOnWindowFocus: false,
  })
}

/**
 * Tendências semanais, dívida ao longo do ano e rankings do painel operacional.
 */
export const useDashboardInsights = ({ enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('dashboard', orgId, 'insights'),
    queryFn: () => apiClient.get('/dashboard/insights'),
    enabled: Boolean(orgId) && enabled,
    ...DYNAMIC_OPTS,
    refetchOnWindowFocus: false,
  })
}

/**
 * Progresso curricular do professor autenticado.
 * Retorna turmas com disciplinas e módulos + progresso.
 */
export const useTeacherProgress = ({ enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('teacher-progress', orgId),
    queryFn: async () => {
      return apiClient.get('/teachers/me/progress')
    },
    enabled: Boolean(orgId) && enabled,
    ...DYNAMIC_OPTS,
    gcTime: HEAVY_GC_TIME,
  })
}

/**
 * Disponibilidade do professor autenticado.
 */
export const useMyAvailability = ({ enabled = true, buildingId } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('my-availability', orgId, ...(buildingId ? [buildingId] : [])),
    queryFn: async () => {
      if (!buildingId) return apiClient.get('/teachers/me/availability')
      return apiClient.get('/teachers/me/availability', { params: { building_id: buildingId } })
    },
    enabled: Boolean(orgId) && isLoaded && enabled,
  })
}

/**
 * Regra de presença do professor autenticado, só de leitura (D13).
 */
export const useMyPresence = ({ enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const { isLoaded } = useAuth()
  return useQuery({
    queryKey: orgQueryKey('my-presence', orgId),
    queryFn: async () => {
      return apiClient.get('/teachers/me/presence')
    },
    enabled: Boolean(orgId) && isLoaded && enabled,
  })
}

/**
 * Guardar disponibilidade do professor.
 */
export const useSaveAvailability = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async ({ payload, buildingId }) => {
      if (!buildingId) return apiClient.put('/teachers/me/availability', payload)
      return apiClient.put('/teachers/me/availability', payload, { params: { building_id: buildingId } })
    },
    onSuccess: (_, { payload, buildingId }) => {
      queryClient.setQueryData(
        orgQueryKey('my-availability', orgId, ...(buildingId ? [buildingId] : [])),
        { ...payload, submitted: true },
      )
      void invalidateOrgQueries(queryClient, orgId, ['my-availability', 'teacher-role-week', 'heatmap'])
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

const teacherAvailabilityKey = (orgId, teacherId, onDate, buildingId) => orgQueryKey(
  'teacher-availability',
  orgId,
  teacherId,
  onDate ?? null,
  ...(buildingId ? [buildingId] : []),
)

const teacherAvailabilityParams = (onDate, buildingId) => ({
  params: {
    ...(onDate ? { on_date: onDate } : {}),
    ...(buildingId ? { building_id: buildingId } : {}),
  },
})

/**
 * Disponibilidade de um professor vista pela Direção.
 */
export const useTeacherAvailability = ({ teacherId, onDate, buildingId, enabled = true } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: teacherAvailabilityKey(orgId, teacherId, onDate, buildingId),
    queryFn: async () => apiClient.get(
      `/teachers/${teacherId}/availability`,
      teacherAvailabilityParams(onDate, buildingId),
    ),
    enabled: Boolean(orgId) && Boolean(teacherId) && enabled,
    ...DYNAMIC_OPTS,
    gcTime: HEAVY_GC_TIME,
  })
}

/**
 * Direção edita a disponibilidade de um professor sem convite.
 */
export const useSaveTeacherAvailability = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async ({ teacherId, payload, onDate, buildingId }) => (
      apiClient.put(
        `/teachers/${teacherId}/availability`,
        payload,
        teacherAvailabilityParams(onDate, buildingId),
      )
    ),
    onSuccess: (_, { teacherId, payload, onDate, buildingId }) => {
      queryClient.setQueryData(
        teacherAvailabilityKey(orgId, teacherId, onDate, buildingId),
        { ...payload, submitted: true },
      )
      void invalidateOrgQueries(queryClient, orgId, [
        'teacher-availability',
        'substitute-recommendations',
        'substitute-diagnostics',
        'occurrences',
        'dashboard',
        'teacher-progress',
        'teacher-role-week',
        'heatmap',
      ])
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

/**
 * Regra de presença de um professor, ligada ao `teacher.id` (T02).
 */
export const useTeacherPresence = ({ teacherId } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('teacher-presence', orgId, teacherId),
    queryFn: async () => apiClient.get(`/teachers/${teacherId}/presence`),
    enabled: Boolean(orgId) && Boolean(teacherId),
    ...DYNAMIC_OPTS,
  })
}

/**
 * Direção define a regra de presença. Conta como alteração de disponibilidade:
 * invalida a Equipa, a vista do próprio professor e as consultas de preparação,
 * como a gravação da grelha.
 */
export const useSaveTeacherPresence = () => {
  const apiClient = useApiClient()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async ({ teacherId, payload }) => (
      apiClient.put(`/teachers/${teacherId}/presence`, payload)
    ),
    onSuccess: (data, { teacherId }) => {
      queryClient.setQueryData(orgQueryKey('teacher-presence', orgId, teacherId), data)
      void invalidateOrgQueries(queryClient, orgId, [
        'teacher-presence',
        'my-presence',
        'members',
        'teacher-availability',
        'substitute-recommendations',
        'substitute-diagnostics',
        'occurrences',
        'dashboard',
        'teacher-progress',
      ])
      void invalidatePreparationQueries(queryClient, orgId)
    },
  })
}

/**
 * Diagnóstico estruturado de candidatos a substituto.
 */
export const useSubstituteDiagnostics = ({ occurrenceId } = {}) => {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  return useQuery({
    queryKey: orgQueryKey('substitute-diagnostics', orgId, occurrenceId),
    queryFn: async () => (
      apiClient.get(`/occurrences/${occurrenceId}/substitutes/diagnostics`)
    ),
    enabled: Boolean(orgId) && Boolean(occurrenceId),
    ...DYNAMIC_OPTS,
    gcTime: EPHEMERAL_GC_TIME,
  })
}
