import { useRef, useState, useEffect, useMemo } from 'react'
import { toast } from 'react-hot-toast'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  CCard, CCardBody, CCardHeader, CAlert, CBadge, CSpinner,
  CButton, CButtonGroup, CFormSelect, CFormLabel, CRow, CCol,
  } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import {
  cilReload, cilBan,
  cilPeople, cilRoom, cilUser,
} from '@coreui/icons'
import {
  useSchedulerStatus, useCurrentDraftSummary, useApproveDraft, useRejectDraft,
  useGenerateSchedule, useScheduleTaskStatus, useCancelScheduleTask,
  useWeekSchedule, useDeadlineAuthorizations, useGrantDeadlineAuthorizations,
  useRevokeDeadlineAuthorization, useRemoveLesson, useWeekOffers, useSchedulerPublication,
  TERMINAL_JOB_STATUSES,
} from '../features/scheduling/data'
import { usePrevalidation } from '../features/readiness/data'
import { useBuildings, useClasses, useClassDetails, useRooms, useTimeslots, useWeekGridVersions } from '../features/catalog/data'
import { useCalendarEvents } from '../features/schoolConfig/data'
import { useCurrentMember, useTeachers } from '../features/members/data'
import { useTeacherRoleWeek } from '../features/roles/data'
import { lessonSwitchesOf } from '../features/operations/lessonApprovals'
import { buildTeacherAbsenceUrl } from '../features/operations/absencePeriodModel'
import WeekGrid from '../components/WeekGrid'
import WeekNavigator from '../components/WeekNavigator'
import LessonLogModal from '../components/LessonLogModal'
import LessonPlaces from '../components/schedules/LessonPlaces'
import CreateLessonModal from '../components/schedules/CreateLessonModal'
import LessonHistory from '../components/schedules/LessonHistory'
import KPISidebar from '../components/schedules/KPISidebar'
import DraftPanel, { DeadlineAuthorizationsList } from '../components/schedules/DraftPanel'
import PublicationBar from '../components/schedules/PublicationBar'
import GenerationStatusPanel from '../components/schedules/GenerationStatusPanel'
import ProposalPreviewToggle from '../components/schedules/ProposalPreviewToggle'
import ConfirmationModal from '../components/ConfirmationModal'
import FailureState from '../components/FailureState'
import FeedbackBanner from '../components/FeedbackBanner'
import PageHeader from '../components/PageHeader'
import StatePanel from '../components/StatePanel'
import { useOrganization } from '@clerk/react'
import { addDays, formatDate, getCurrentWeekMonday } from '../utils/formatUtils'
import { collectInternshipDays } from '../utils/internshipDays'
import { getApiErrorMessage, getApiErrorPresentation } from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'
import { readExpiringValue, writeExpiringValue } from '../utils/expiringStorage'
import { hasMemberCapability } from '../roleAccess'

// ---------------------------------------------------------------------------
// Constants
// ---------------------------------------------------------------------------
const ACTIVE_JOB_STORAGE_KEY_PREFIX = 'hz-schedule-active-job-org-'
const VIEW_STORAGE_KEY_PREFIX = 'hz-schedule-view-org-'
const DISMISSED_WARNINGS_STORAGE_KEY_PREFIX = 'cronos-dismissed-schedule-warnings-'
const STALE_DRAFT_MESSAGE = (
  'Existem alterações mais recentes.\n\n'
  + 'Esta proposta já não pode ser aprovada. Gere uma nova proposta para continuar.'
)
const NO_WEEK_OFFERS = []

const ELIGIBILITY_MESSAGES = {
  ACTIVE_JOB: 'Já existe um pedido de geração em curso.',
  PENDING_REVIEWS: 'Existem aulas ou faltas por rever. Aprove ou rejeite antes de gerar um horário.',
}

function eligibilityMessage(eligibility, schoolYear) {
  if (schoolYear && !schoolYear.preferred_end_date) {
    return 'Defina a data preferencial de fim em Configuração antes de gerar o horário.'
  }
  if (!eligibility || eligibility.can_generate) return ''
  if (eligibility.blocker) {
    return ELIGIBILITY_MESSAGES[eligibility.blocker] || 'A geração não está disponível de momento.'
  }
  return ''
}

function isPreviewableProposal(proposal) {
  return Boolean(proposal) && !proposal.is_stale && proposal.status !== 'STALE'
}

function getDraftMutationErrorMessage(error, fallback) {
  const detail = error?.response?.data?.detail
  if (detail?.code === 'proposal_stale' || detail?.context?.proposal_status === 'STALE') {
    return STALE_DRAFT_MESSAGE
  }
  return getApiErrorMessage(error, fallback, 'schedule.approve')
}

function orgStorageKey(prefix, orgId) {
  return orgId ? `${prefix}${orgId}` : null
}

function readStoredValue(storageKey) {
  if (!storageKey) return null
  try {
    return readExpiringValue(localStorage, storageKey)
  } catch {
    return null
  }
}

function writeStoredValue(storageKey, value) {
  if (!storageKey) return
  try {
    writeExpiringValue(localStorage, storageKey, value)
  } catch {
    // no-op for environments without storage access
  }
}

function clearStoredJobId(storageKey) {
  if (!storageKey) return
  try {
    localStorage.removeItem(storageKey)
  } catch {
    // no-op for environments without storage access
  }
}

function readSessionValue(storageKey) {
  if (!storageKey) return null
  try {
    return sessionStorage.getItem(storageKey)
  } catch {
    return null
  }
}

function writeSessionValue(storageKey, value) {
  if (!storageKey) return
  try {
    sessionStorage.setItem(storageKey, value)
  } catch {
    // no-op for environments without storage access
  }
}

function clearSessionValue(storageKey) {
  if (!storageKey) return
  try {
    sessionStorage.removeItem(storageKey)
  } catch {
    // no-op for environments without storage access
  }
}

function roomOptionLabel(room, buildings, multiBuilding) {
  if (!multiBuilding) return room.name
  const buildingName = room.building?.name
    ?? buildings.find((building) => building.id === room.building_id)?.name
  return buildingName ? `${room.name}, ${buildingName}` : room.name
}

function PrevalidationIssueList({ issues }) {
  return (
    <ul className="mb-0 mt-1 ps-3">
      {issues.map((issue, index) => (
        <li key={`${issue.code}-${index}`}>
          <Link to={issue.route}>{issue.message}</Link>
        </li>
      ))}
    </ul>
  )
}

// ---------------------------------------------------------------------------
// Schedules — Main Page
// ---------------------------------------------------------------------------
const Schedules = ({ initialClassId = '', initialWeekStart, persistView = true, readOnly = false, allowedActions, referenceDate }) => {
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const { organization } = useOrganization()
  const orgId = organization?.id ?? null
  const isTutorial = Array.isArray(allowedActions)
  const canGenerate = !readOnly && (!isTutorial || allowedActions.includes('GENERATE_SCHEDULE'))
  const canApprove = !readOnly && (!isTutorial || allowedActions.includes('APPROVE_SCHEDULE') || allowedActions.includes('APPROVE_RECOVERY'))
  const canReject = !readOnly && !isTutorial
  const canAuthorize = !readOnly && !isTutorial && canApprove
  const jobStorageKey = persistView ? orgStorageKey(ACTIVE_JOB_STORAGE_KEY_PREFIX, orgId) : null
  const viewStorageKey = orgStorageKey(VIEW_STORAGE_KEY_PREFIX, orgId)

  // Parse query params for cross-navigation
  const urlTeacherId = searchParams.get('teacherId')
  const urlClassId = searchParams.get('classId')
  const urlRoomId = searchParams.get('roomId')
  const urlWeekStart = searchParams.get('weekStart')
  const urlViewMode = searchParams.get('viewMode')
  const [openedWithUrlParams] = useState(
    () => Boolean(urlTeacherId || urlClassId || urlRoomId || urlWeekStart || urlViewMode),
  )

  // Restore persisted view state (admin only, URL params take priority)
  const [storedView] = useState(
    () => (persistView && !openedWithUrlParams ? readStoredValue(viewStorageKey) : null),
  )

  // Generation job state
  const [activeJobId, setActiveJobId]         = useState(() => {
    const storedJobId = readStoredValue(jobStorageKey)
    return storedJobId ? Number(storedJobId) : null
  })

  // Week view state
  const [viewMode, setViewMode]                   = useState(() => {
    if (urlTeacherId || urlViewMode === 'teacher') return 'teacher'
    if (urlRoomId || urlViewMode === 'room') return 'room'
    if (urlClassId || urlViewMode === 'class') return 'class'
    return storedView?.viewMode || 'class'
  })
  const [selectedClassId, setSelectedClassId]     = useState(
    String(urlTeacherId || urlRoomId ? '' : urlClassId || initialClassId || storedView?.selectedClassId || '')
  )
  const [selectedTeacherId, setSelectedTeacherId] = useState(
    () => urlTeacherId || storedView?.selectedTeacherId || ''
  )
  const [selectedRoomId, setSelectedRoomId]       = useState(
    () => urlRoomId || storedView?.selectedRoomId || ''
  )
  const [weekStart, setWeekStart]                 = useState(() => {
    if (urlWeekStart && /^\d{4}-\d{2}-\d{2}$/.test(urlWeekStart)) {
      return urlWeekStart
    }
    return initialWeekStart || getCurrentWeekMonday()
  })
  // Keep weekStart in sync with external URL query param changes (cross-navigation).
  const lastUrlWeekStart = useRef(urlWeekStart)
  useEffect(() => {
    if (urlWeekStart === lastUrlWeekStart.current) return
    lastUrlWeekStart.current = urlWeekStart
    if (urlWeekStart && /^\d{4}-\d{2}-\d{2}$/.test(urlWeekStart) && urlWeekStart !== weekStart) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setWeekStart(urlWeekStart)
    }
  }, [urlWeekStart, weekStart])
  const [adminLessonLogSlot, setAdminLessonLogSlot] = useState(null)
  const [movingLesson, setMovingLesson] = useState(null)
  const [creatingLesson, setCreatingLesson] = useState(null)
  const [createMode, setCreateMode] = useState(false)
  const [generationActionError, setGenerationActionError] = useState(null)
  const [generationConfirmation, setGenerationConfirmation] = useState(null)
  const [previewedProposalId, setPreviewedProposalId] = useState(null)
  const timetableRef = useRef(null)
  const wasMovingLesson = useRef(false)

  // Generation data
  const { data: schedulerStatus, refetch: refetchSchedulerStatus } = useSchedulerStatus()
  const { data: publication, refetch: refetchPublication } = useSchedulerPublication(!readOnly && !isTutorial)
  const hasPendingDraft = Boolean(schedulerStatus?.pending_proposal)
  const { data: currentDraft, refetch: refetchCurrentDraft } = useCurrentDraftSummary(
    hasPendingDraft
  )
  const { data: deadlineAuthResponse, isError: deadlineAuthError } = useDeadlineAuthorizations()
  const deadlineAuthorizations = Array.isArray(deadlineAuthResponse?.items) ? deadlineAuthResponse.items : []
  const generateMutation = useGenerateSchedule()
  const cancelGenerationMutation = useCancelScheduleTask()
  const approveMutation  = useApproveDraft()
  const rejectMutation   = useRejectDraft()
  const removeLessonMutation = useRemoveLesson()
  const grantAuthorizationsMutation = useGrantDeadlineAuthorizations()
  const revokeAuthorizationMutation = useRevokeDeadlineAuthorization()
  const attemptScope = useAttemptScope()
  const serverJobId = schedulerStatus?.active_job?.id ?? null
  const effectiveJobId = activeJobId ?? serverJobId
  const { data: jobData } = useScheduleTaskStatus(effectiveJobId)
  const eligibility = schedulerStatus?.eligibility
  const schoolYear = schedulerStatus?.school_year
  const canGenerateNow = Boolean(eligibility?.can_generate && schoolYear?.preferred_end_date)
  const isFirstGeneration = schedulerStatus?.publication_state !== 'PUBLISHED'
  const pendingProposal = schedulerStatus?.pending_proposal
  // The tutorial adapter has no proposal lessons to preview.
  const previewableProposalId = canGenerate && !isTutorial && isPreviewableProposal(pendingProposal)
    ? pendingProposal.proposal_id
    : null
  const showingProposal = previewableProposalId != null && previewedProposalId === previewableProposalId

  // Validate the same operation that the generator will run.
  const {
    data: prevalidation,
    isFetching: prevalidationLoading,
    isError: prevalidationError,
    refetch: refetchPrevalidation,
  } = usePrevalidation({
    enabled: canGenerate && Boolean(schedulerStatus),
    strategy: schedulerStatus?.default_strategy === 'ADAPTIVE_RECOVERY' ? 'ADAPTIVE_REPAIR' : 'COMPLETE_GENERATION',
  })
  const prevalidationIssues = Array.isArray(prevalidation?.issues) ? prevalidation.issues : []
  const prevalidationBlocked = prevalidation?.status === 'BLOCKED'
  const prevalidationNotReady = prevalidationLoading || prevalidationBlocked || prevalidationError
  const warningStorageKey = orgStorageKey(DISMISSED_WARNINGS_STORAGE_KEY_PREFIX, orgId)
  const warningSignature = prevalidationIssues
    .map((issue) => `${issue.code}:${issue.message}`)
    .join('|')
  const warningDismissKey = orgId && warningSignature ? `${orgId}:${warningSignature}` : ''
  const [dismissedState, setDismissedState] = useState(() => ({
    storageKey: warningStorageKey,
    value: readSessionValue(warningStorageKey),
  }))
  const dismissedWarningKey = dismissedState.storageKey === warningStorageKey
    ? dismissedState.value
    : readSessionValue(warningStorageKey)
  const hasWarnings = prevalidationIssues.length > 0 && !prevalidationBlocked
  const warningsDismissed = hasWarnings && Boolean(warningDismissKey) && dismissedWarningKey === warningDismissKey

  const dismissWarnings = () => {
    if (!warningDismissKey) return
    setDismissedState({ storageKey: warningStorageKey, value: warningDismissKey })
    writeSessionValue(warningStorageKey, warningDismissKey)
  }

  const showWarnings = () => {
    setDismissedState({ storageKey: warningStorageKey, value: null })
    clearSessionValue(warningStorageKey)
  }

  // Week view data
  const { data: classes  = [] } = useClasses()
  const { data: teachers = [] } = useTeachers()
  const { data: rooms    = [] } = useRooms()
  const { data: currentMember } = useCurrentMember()
  const isAdmin = hasMemberCapability(currentMember, 'admin')
  const { data: timeslots = [] } = useTimeslots()
  const { data: buildings = [] } = useBuildings()
  const multiBuilding = buildings.length >= 2

  // Apply URL query params for cross-navigation
  useEffect(() => {
    if (!urlTeacherId) return
    const teacherExists = teachers.some((t) => String(t.id) === urlTeacherId)
    if (teacherExists) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setViewMode('teacher')
      setSelectedTeacherId(urlTeacherId)
      setSelectedClassId('')
    }
  }, [urlTeacherId, teachers])

  useEffect(() => {
    if (urlTeacherId || urlRoomId || !urlClassId) return
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setViewMode('class')
    setSelectedClassId(urlClassId)
  }, [urlClassId, urlTeacherId, urlRoomId])

  useEffect(() => {
    if (!urlRoomId || urlTeacherId) return
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setViewMode('room')
    setSelectedRoomId(urlRoomId)
    setSelectedClassId('')
    setSelectedTeacherId('')
  }, [urlRoomId, urlTeacherId])

  useEffect(() => {
    if (!urlViewMode || urlTeacherId || urlClassId || urlRoomId) return
    if (urlViewMode === 'class' || urlViewMode === 'teacher' || urlViewMode === 'room') {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setViewMode(urlViewMode)
    }
  }, [urlViewMode, urlTeacherId, urlClassId, urlRoomId])

  // Drop a persisted class that no longer belongs to the current organization.
  useEffect(() => {
    if (!selectedClassId || classes.length === 0) return
    if (!classes.some((row) => String(row.id) === String(selectedClassId))) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setSelectedClassId('')
    }
  }, [classes, selectedClassId])

  // Drop a persisted room that no longer belongs to the current organization.
  useEffect(() => {
    if (!selectedRoomId || rooms.length === 0) return
    if (!rooms.some((row) => String(row.id) === String(selectedRoomId))) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setSelectedRoomId('')
    }
  }, [rooms, selectedRoomId])

  // The room view is for the school management only.
  useEffect(() => {
    if (!currentMember) return
    if (!isAdmin && (viewMode === 'room' || selectedRoomId)) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setViewMode('class')
      setSelectedRoomId('')
    }
  }, [currentMember, isAdmin, viewMode, selectedRoomId])

  // Persist the class/teacher/room selection; the week always opens on the current one
  useEffect(() => {
    if (openedWithUrlParams || !persistView) return
    writeStoredValue(viewStorageKey, {
      viewMode,
      selectedClassId,
      selectedTeacherId,
      selectedRoomId,
    })
  }, [openedWithUrlParams, persistView, viewStorageKey, viewMode, selectedClassId, selectedTeacherId, selectedRoomId])

  // Mirror the selection in the URL, preserving unrelated query parameters.
  useEffect(() => {
    if (!persistView) return
    lastUrlWeekStart.current = weekStart
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous)
      next.set('viewMode', viewMode)
      next.set('weekStart', weekStart)
      const classParam = viewMode === 'class' ? selectedClassId : ''
      const teacherParam = viewMode === 'teacher' ? selectedTeacherId : ''
      const roomParam = viewMode === 'room' ? selectedRoomId : ''
      if (classParam) next.set('classId', classParam)
      else next.delete('classId')
      if (teacherParam) next.set('teacherId', teacherParam)
      else next.delete('teacherId')
      if (roomParam) next.set('roomId', roomParam)
      else next.delete('roomId')
      if (next.toString() === previous.toString()) return previous
      return next
    }, { replace: true })
  }, [persistView, setSearchParams, viewMode, selectedClassId, selectedTeacherId, selectedRoomId, weekStart])

  const classId   = viewMode === 'class'   && selectedClassId   ? Number.parseInt(selectedClassId, 10)   : null
  const teacherId = viewMode === 'teacher' && selectedTeacherId ? Number.parseInt(selectedTeacherId, 10) : null
  const roomId    = isAdmin && viewMode === 'room' && selectedRoomId ? Number.parseInt(selectedRoomId, 10) : null
  const weekEnd = addDays(weekStart, 6)
  const showPublicationBar = !readOnly && !isTutorial && publication?.enabled === true
  const weekIsUnpublished = showPublicationBar
    && (!publication.published_until || weekEnd > publication.published_until)
  const roomBuildingId = useMemo(
    () => rooms.find((room) => room.id === roomId)?.building_id,
    [rooms, roomId],
  )
  const sortedClasses = useMemo(
    () => [...classes].sort((a, b) => a.name.localeCompare(b.name)),
    [classes],
  )
  const sortedTeachers = useMemo(
    () => [...teachers].sort((a, b) => a.name.localeCompare(b.name)),
    [teachers],
  )
  const sortedRooms = useMemo(
    () => [...rooms].sort((a, b) => a.name.localeCompare(b.name)),
    [rooms],
  )
  const { data: weekGridVersions } = useWeekGridVersions(weekStart, {
    classId,
    buildingId: buildings.find((row) => row.id === roomBuildingId && row.has_own_grid !== false)?.id ?? null,
  })

  const { data: calendarEvents = [] } = useCalendarEvents()
  const internshipDays = useMemo(
    () => collectInternshipDays(calendarEvents, classId, weekStart, weekEnd),
    [calendarEvents, classId, weekStart, weekEnd],
  )

  const weekArgs = roomId != null
    ? [classId, teacherId, weekStart, showingProposal ? previewableProposalId : null, roomId]
    : [classId, teacherId, weekStart, showingProposal ? previewableProposalId : null]
  const {
    data: weekSlots = [],
    isFetching: loadingWeek,
    error: weekLoadError,
    refetch: refetchWeekSchedule,
  } = useWeekSchedule(...weekArgs)
  const {
    data: classDetails,
    isLoading: loadingClassDetails,
    isError: classDetailsError,
  } = useClassDetails(classId)
  const rolesEnabled = Boolean(teacherId) && !showingProposal
  const {
    data: roleWeek,
    isError: rolesLoadError,
    isLoading: rolesLoading,
  } = useTeacherRoleWeek(teacherId, weekStart, { enabled: rolesEnabled })
  const roleEntries = rolesEnabled && !rolesLoadError ? roleWeek?.entries ?? [] : []

  const classSubjects = classDetails?.subjects ?? []

  // Refresh scheduler state after a durable generation job finishes.
  useEffect(() => {
    const status = jobData?.status
    if (effectiveJobId && TERMINAL_JOB_STATUSES.includes(status)) {
      void refetchSchedulerStatus()
      void refetchCurrentDraft()
      clearStoredJobId(jobStorageKey)
      if (classId || teacherId || roomId) void refetchWeekSchedule()
      if (jobData?.result_code === 'INVALID_INPUT') {
        void refetchPrevalidation()
      }
    }
  }, [
    jobData,
    effectiveJobId,
    classId,
    teacherId,
    roomId,
    refetchSchedulerStatus,
    refetchCurrentDraft,
    refetchPrevalidation,
    refetchWeekSchedule,
    jobStorageKey,
  ])

  useEffect(() => {
    if (activeJobId) {
      writeStoredValue(jobStorageKey, String(activeJobId))
    }
  }, [activeJobId, jobStorageKey])

  // A stale generation error must not follow the user into another organization.
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setGenerationActionError(null)
  }, [orgId])

  const runGeneration = async () => {
    if (!canGenerate || !canGenerateNow) return
    setGenerationConfirmation(null)
    setGenerationActionError(null)
    const attempt = attemptScope.capture()
    try {
      const result = await generateMutation.mutateAsync({
        idempotencyKey: globalThis.crypto.randomUUID(),
        expectedInputRevision: schedulerStatus?.revisions?.input ?? 0,
      })
      if (!attemptScope.isCurrent(attempt)) return
      const jobId = result?.job?.id
      if (jobId) {
        setActiveJobId(jobId)
        toast.success('Geração pedida. Acompanhe o progresso nesta página.')
      }
    } catch (err) {
      if (!attemptScope.isCurrent(attempt)) return
      const detail = err?.response?.data?.detail
      if (detail?.code === 'active_job' && detail?.context?.job_id) {
        setActiveJobId(detail.context.job_id)
        return
      }
      if (['scheduler_state_changed', 'NO_ELIGIBLE_ROOM', 'TEACHER_PRESENCE_IMPOSSIBLE'].includes(detail?.code)) {
        void refetchSchedulerStatus()
        void refetchPrevalidation()
      }
      setGenerationActionError(getApiErrorPresentation(err, 'schedule.generate'))
    }
  }

  const handleGenerate = () => {
    if (!canGenerate) return
    setGenerationConfirmation(hasPendingDraft ? 'regenerate' : 'generate')
  }

  const generationConfirmationMessage = () => {
    const preferredEnd = schedulerStatus?.school_year?.preferred_end_date
    const yearLabel = preferredEnd
      ? `Ano letivo com fim previsto em ${formatDate(preferredEnd)}. `
      : ''
    const versionLabel = schedulerStatus?.active_version_id
      ? 'Já existe um horário publicado. '
      : 'Ainda não existe horário publicado. '
    const effect = hasPendingDraft
      ? 'A proposta pendente é substituída apenas quando a nova geração terminar com sucesso.'
      : isFirstGeneration
        ? 'Cria a primeira versão publicada do horário.'
        : 'Cria uma nova versão do horário; a versão atual mantém-se no histórico.'
    return `Âmbito: toda a escola. ${yearLabel}${versionLabel}${effect}`
  }

  const handleCancelGeneration = () => {
    if (!effectiveJobId) {
      return
    }

    cancelGenerationMutation.mutate(effectiveJobId, attemptScope.guard({
      onError: () => {
        toast.error('Não foi possível cancelar a geração. Tente novamente.')
      },
    }))
  }

  const handleAuthorizeClasses = async (classIds) => {
    if (!canAuthorize || !Array.isArray(classIds) || classIds.length === 0) return
    const attempt = attemptScope.capture()
    try {
      await grantAuthorizationsMutation.mutateAsync(classIds)
      if (!attemptScope.isCurrent(attempt)) return
      toast.success(classIds.length === 1
        ? 'Autorização de mais dias registada.'
        : 'Autorizações de mais dias registadas.')
    } catch (err) {
      if (!attemptScope.isCurrent(attempt)) return
      toast.error(getApiErrorMessage(err, 'Não foi possível autorizar mais dias.'))
    }
  }

  const handleRevokeAuthorization = async (classId) => {
    if (!canAuthorize || !classId) return
    const attempt = attemptScope.capture()
    try {
      await revokeAuthorizationMutation.mutateAsync(classId)
      if (!attemptScope.isCurrent(attempt)) return
      toast.success('Autorização retirada.')
    } catch (err) {
      if (!attemptScope.isCurrent(attempt)) return
      toast.error(getApiErrorMessage(err, 'Não foi possível retirar a autorização.'))
    }
  }

  const isGenerating = ['QUEUED', 'RUNNING', 'VALIDATING'].includes(jobData?.status)
  const isCancelling = cancelGenerationMutation.isPending || Boolean(jobData?.cancellation_requested)
  const hasSelection = Boolean(classId || teacherId || roomId)
  const canRegisterAbsence = !readOnly && !isTutorial && viewMode === 'teacher' && Boolean(selectedTeacherId)
  const registerAbsenceUrl = canRegisterAbsence
    ? buildTeacherAbsenceUrl({ teacherId: selectedTeacherId, weekStart })
    : null

  useEffect(() => {
    if (movingLesson) {
      wasMovingLesson.current = true
      return
    }
    if (!wasMovingLesson.current) return
    wasMovingLesson.current = false
    const region = timetableRef.current ?? document.querySelector('[data-tutorial-target="schedule-grid"]')
    region?.focus()
  }, [movingLesson])

  const openMoveScreen = (slot) => {
    if (!slot) return
    const targetClassId = viewMode === 'class'
      ? classId
      : (slot.class_info?.id ?? slot.class_infos?.[0]?.id ?? null)
    setAdminLessonLogSlot(null)
    setMovingLesson({
      lessonId: slot.scheduler_lesson_id,
      classId: targetClassId,
      weekStart,
    })
  }

  const closeMoveScreen = (result) => {
    setMovingLesson(null)
    if (result?.weekStart) setWeekStart(result.weekStart)
  }

  const openCreateOccurrenceModal = (slot) => {
    setAdminLessonLogSlot(slot)
  }

  const openCreateLesson = (cell) => {
    if (!classId || !cell) return
    const selectedClass = classes.find((row) => String(row.id) === String(classId))
    setCreatingLesson({
      classId,
      className: selectedClass?.name ?? classDetails?.name ?? '',
      date: cell.date,
      startTime: cell.startTime,
      endTime: cell.endTime,
    })
  }

  const handleRemoveLesson = (slot) => removeLessonMutation.mutateAsync({
    lesson_id: slot.scheduler_lesson_id,
    shown_starts_at: slot.starts_at,
    shown_room_id: slot.room.id,
  })

  const createModeAllowed = viewMode === 'class'
    && Boolean(classId)
    && !readOnly
    && !isTutorial
    && !showingProposal
    && schedulerStatus?.publication_state === 'PUBLISHED'
  const canCreateLesson = createModeAllowed && Boolean(weekGridVersions)
  const createModeActive = createMode && createModeAllowed
  const gridCreateMode = createModeActive && canCreateLesson

  useEffect(() => {
    if (!createModeAllowed && createMode) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setCreateMode(false)
    }
  }, [createModeAllowed, createMode])

  const {
    data: weekOffers,
    isFetching: loadingWeekOffers,
    isError: weekOffersError,
    refetch: refetchWeekOffers,
  } = useWeekOffers(classId, weekStart, { enabled: createModeActive })
  const weekOfferSlots = Array.isArray(weekOffers) ? weekOffers : NO_WEEK_OFFERS
  const hasPossibleWeekOffer = weekOfferSlots.some((slot) => (
    (slot.offers ?? []).some((offer) => (offer.reasons?.length ?? 0) === 0)
  ))
  const showNoPossibleOffer = createModeActive
    && !loadingWeekOffers
    && Array.isArray(weekOffers)
    && !hasPossibleWeekOffer

  let weekGridContent = <StatePanel state="empty" title="Escolha uma seleção" description="Selecione uma turma, professor ou sala para visualizar o horário da semana." />

  if (hasSelection) {
    weekGridContent = (
      <WeekGrid
        slots={weekSlots}
        isLoading={loadingWeek}
        baseTimeslots={timeslots}
        weekStart={weekStart}
        dayGrids={weekGridVersions?.days ?? null}
        gridTransitionDate={weekGridVersions?.transition_date ?? ''}
        isOperationalEnabled={!showingProposal}
        onOpenOperationalAction={showingProposal ? undefined : openCreateOccurrenceModal}
        internshipDays={internshipDays}
        perspective={viewMode}
        showBuilding={buildings.length >= 2}
        roleEntries={roleEntries}
        rolesLoading={rolesEnabled && Boolean(rolesLoading)}
        rolesError={rolesEnabled && Boolean(rolesLoadError)}
        fitViewport
        {...(canCreateLesson ? { onCreateLesson: openCreateLesson } : {})}
        createMode={gridCreateMode}
        weekOffers={gridCreateMode ? weekOfferSlots : NO_WEEK_OFFERS}
        publishedUntil={showPublicationBar ? (publication?.published_until ?? null) : null}
      />
    )
  }

  if (hasSelection && weekLoadError) {
    weekGridContent = (
      <FailureState
        variant="inline"
        presentation={{
          ...getApiErrorPresentation(weekLoadError, 'schedule.week'),
          title: 'Não foi possível carregar o horário',
          message: 'A seleção mantém-se. Verifique a ligação e tente novamente.',
        }}
        onRetry={() => refetchWeekSchedule()}
      />
    )
  }

  if (movingLesson) {
    return (
      <div className="schedules-page">
        <LessonPlaces
          lessonId={movingLesson.lessonId}
          classId={movingLesson.classId}
          initialWeekStart={movingLesson.weekStart}
          onClose={closeMoveScreen}
        />
      </div>
    )
  }

  const canMoveLesson = !readOnly && !isTutorial && !showingProposal

  return (
    <div className="schedules-page">

      {adminLessonLogSlot ? (
        <LessonLogModal
          key={adminLessonLogSlot.operational_block_id ?? adminLessonLogSlot.id}
          onClose={() => setAdminLessonLogSlot(null)}
          slot={adminLessonLogSlot}
          isAdmin
          {...lessonSwitchesOf(currentMember)}
          readOnly={readOnly}
          allowedActions={allowedActions}
          referenceDate={referenceDate}
          {...(canMoveLesson ? { onMove: openMoveScreen, onRemove: handleRemoveLesson } : {})}
        />
      ) : null}

      {creatingLesson ? (
        <CreateLessonModal
          classId={creatingLesson.classId}
          className={creatingLesson.className}
          date={creatingLesson.date}
          startTime={creatingLesson.startTime}
          endTime={creatingLesson.endTime}
          onCreated={() => setCreateMode(false)}
          onClose={() => setCreatingLesson(null)}
        />
      ) : null}

      <ConfirmationModal
        visible={Boolean(generationConfirmation)}
        onClose={() => setGenerationConfirmation(null)}
        onConfirm={() => { void runGeneration() }}
        title={generationConfirmation === 'regenerate' ? 'Confirmar nova geração' : 'Confirmar geração'}
        message={generationConfirmationMessage()}
        confirmText="Iniciar geração"
        pendingText="A iniciar…"
        isLoading={generateMutation.isPending}
        variant="warning"
      />

      <PageHeader
        title="Horários Escolares"
      >
        {/* Status-driven generation controls */}
        <div className="d-flex align-items-center gap-2 flex-wrap">
                {canRegisterAbsence && (
                  <CButton
                    type="button"
                    color="secondary"
                    variant="outline"
                    size="sm"
                    onClick={() => navigate(registerAbsenceUrl)}
                  >
                    Registar falta
                  </CButton>
                )}
                {warningsDismissed && (
                  <CButton
                    type="button"
                    color="secondary"
                    variant="outline"
                    size="sm"
                    onClick={showWarnings}
                  >
                    Avisos ({prevalidationIssues.length})
                  </CButton>
                )}
                {canGenerateNow && !isGenerating && canGenerate && (
                  <CButton
                    color="primary" size="sm"
                    disabled={generateMutation.isPending || prevalidationNotReady}
                    onClick={handleGenerate}
                    data-tutorial-target={isFirstGeneration ? 'generate-schedule' : 'regenerate-schedule'}
                  >
                    <CIcon icon={cilReload} className="me-1" />
                    {isFirstGeneration ? 'Gerar horário' : 'Atualizar horário'}
                  </CButton>
                )}
                {effectiveJobId && isGenerating && canGenerate && (
                    <CButton
                      color="danger"
                      variant="outline"
                      size="sm"
                      disabled={isCancelling}
                      onClick={handleCancelGeneration}
                    >
                      {isCancelling
                        ? <><CSpinner size="sm" className="me-1" />A cancelar…</>
                        : <><CIcon icon={cilBan} className="me-1" />Cancelar geração</>
                      }
                    </CButton>
                )}
        </div>
      </PageHeader>

      <div data-tutorial-target="schedule-draft">
          {typeof generationActionError === 'string' && (
            <div className="mb-4">
              <FeedbackBanner tone="danger">{generationActionError}</FeedbackBanner>
            </div>
          )}
          {generationActionError && typeof generationActionError === 'object' && (
            <div className="mb-4">
              <FailureState
                variant="inline"
                presentation={generationActionError}
                navigationTo={generationActionError.code === 'NO_ELIGIBLE_ROOM' ? '/rooms' : generationActionError.code === 'TEACHER_PRESENCE_IMPOSSIBLE' ? '/members' : undefined}
                navigationLabel={generationActionError.code === 'TEACHER_PRESENCE_IMPOSSIBLE' ? 'Abrir Equipa' : 'Abrir Salas'}
              />
            </div>
          )}
          {prevalidationIssues.length > 0 && prevalidationBlocked && (
            <CAlert color="danger" className="mb-4">
              <strong>Geração bloqueada antes de começar</strong>
              <PrevalidationIssueList issues={prevalidationIssues} />
            </CAlert>
          )}
          {hasWarnings && !warningsDismissed && (
            <CAlert color="warning" className="mb-4">
              <div className="d-flex align-items-center justify-content-between gap-2">
                <strong>Avisos antes de gerar</strong>
                <CButton
                  type="button"
                  color="secondary"
                  variant="ghost"
                  size="sm"
                  aria-label="Dispensar avisos"
                  onClick={dismissWarnings}
                >
                  Fechar
                </CButton>
              </div>
              <PrevalidationIssueList issues={prevalidationIssues} />
            </CAlert>
          )}
          {prevalidationError && (
            <div className="mb-4">
              <FailureState
                variant="inline"
                presentation={{
                  title: 'Não foi possível verificar a preparação',
                  message: 'Não foi possível confirmar se a escola está pronta para gerar. Repita a verificação.',
                }}
                onRetry={() => void refetchPrevalidation()}
                retryLabel="Repetir verificação"
              />
            </div>
          )}
          {effectiveJobId && <GenerationStatusPanel jobId={effectiveJobId} />}
          {!hasPendingDraft && !isGenerating && eligibilityMessage(eligibility, schoolYear) && (
            <div className="mb-4">
              <FeedbackBanner tone="info">
                {eligibilityMessage(eligibility, schoolYear)}
              </FeedbackBanner>
            </div>
          )}
          {hasPendingDraft && (currentDraft || schedulerStatus?.pending_proposal) && (
            <DraftPanel
              classes={classes}
              draft={currentDraft || schedulerStatus.pending_proposal}
              onApprove={async (proposalId) => {
                const attempt = attemptScope.capture()
                try {
                  await approveMutation.mutateAsync({
                    proposalId,
                    expectedInputRevision: schedulerStatus?.revisions?.input ?? null,
                  })
                  if (!attemptScope.isCurrent(attempt)) return
                  toast.success('Proposta aprovada.')
                }
                catch (err) {
                  if (!attemptScope.isCurrent(attempt)) return
                  const message = getDraftMutationErrorMessage(err, 'Não foi possível aprovar proposta.')
                  if (message === STALE_DRAFT_MESSAGE) setGenerationActionError(message)
                  else toast.error(message)
                }
              }}
              onReject={async (proposalId) => {
                const attempt = attemptScope.capture()
                try {
                  await rejectMutation.mutateAsync(proposalId)
                  if (!attemptScope.isCurrent(attempt)) return
                  toast.success('Proposta rejeitada.')
                }
                catch (err) {
                  if (!attemptScope.isCurrent(attempt)) return
                  const message = getDraftMutationErrorMessage(err, 'Não foi possível rejeitar proposta.')
                  if (message === STALE_DRAFT_MESSAGE) setGenerationActionError(message)
                  else toast.error(message)
                }
              }}
              isApproving={approveMutation.isPending}
              isRejecting={rejectMutation.isPending}
              allowApprove={canApprove}
              allowReject={canReject}
              deadlineAuthorizations={deadlineAuthorizations}
              onAuthorizeClasses={handleAuthorizeClasses}
              onRevokeAuthorization={handleRevokeAuthorization}
              isAuthorizing={grantAuthorizationsMutation.isPending}
              isRevoking={revokeAuthorizationMutation.isPending}
              allowAuthorize={canAuthorize}
            />
          )}
          {deadlineAuthError && (
            <div className="mb-4" data-testid="deadline-authorizations-error">
              <FeedbackBanner tone="warning">
                Não foi possível carregar as autorizações de prazo.
              </FeedbackBanner>
            </div>
          )}
          {!(hasPendingDraft && (currentDraft || schedulerStatus?.pending_proposal)) && deadlineAuthorizations.length > 0 && (
            <div className="mb-4">
              <DeadlineAuthorizationsList
                authorizations={deadlineAuthorizations}
                onRevokeAuthorization={handleRevokeAuthorization}
                isRevoking={revokeAuthorizationMutation.isPending}
                allowRevoke={canAuthorize}
                hasPendingProposal={false}
              />
            </div>
          )}
      </div>

      {showPublicationBar && (
        <PublicationBar publication={publication} refetchPublication={refetchPublication} />
      )}

      {/* ── View controls ── */}
      <CCard className="border-0 mb-3 schedule-controls">
        <CCardBody className="py-2 px-3">
          <CRow className="g-3 align-items-end flex-wrap">

            {/* View mode toggle */}
            <CCol xs="auto">
                <div className="small text-muted mb-1">Vista por</div>
                <CButtonGroup size="sm">
                  <CButton
                    color={viewMode === 'class' ? 'primary' : 'secondary'}
                    variant={viewMode === 'class' ? undefined : 'outline'}
                    onClick={() => setViewMode('class')}
                  >
                    <CIcon icon={cilPeople} className="me-1" />
                    Turma
                  </CButton>
                  <CButton
                    color={viewMode === 'teacher' ? 'primary' : 'secondary'}
                    variant={viewMode === 'teacher' ? undefined : 'outline'}
                    onClick={() => setViewMode('teacher')}
                  >
                    <CIcon icon={cilUser} className="me-1" />
                    Professor
                  </CButton>
                  {isAdmin && (
                    <CButton
                      color={viewMode === 'room' ? 'primary' : 'secondary'}
                      variant={viewMode === 'room' ? undefined : 'outline'}
                      onClick={() => setViewMode('room')}
                    >
                      <CIcon icon={cilRoom} className="me-1" />
                      Sala
                    </CButton>
                  )}
                </CButtonGroup>
              </CCol>

            {/* Class selector */}
            {viewMode === 'class' && (
              <CCol xs="auto">
                <CFormLabel htmlFor="classSelect" className="small mb-1 text-muted">Turma</CFormLabel>
                <CFormSelect
                  id="classSelect"
                  size="sm"
                  value={selectedClassId}
                  onChange={(e) => setSelectedClassId(e.target.value)}
                  style={{ minWidth: '200px' }}
                >
                  <option value="">Selecionar turma</option>
                  {sortedClasses.map(c => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </CFormSelect>
              </CCol>
            )}

            {/* Teacher selector */}
            {viewMode === 'teacher' && (
              <CCol xs="auto">
                <CFormLabel htmlFor="teacherSelect" className="small mb-1 text-muted">Professor</CFormLabel>
                <CFormSelect
                  id="teacherSelect"
                  size="sm"
                  value={selectedTeacherId}
                  onChange={(e) => setSelectedTeacherId(e.target.value)}
                  style={{ minWidth: '200px' }}
                >
                  <option value="">Selecionar professor</option>
                  {sortedTeachers.map(t => (
                    <option key={t.id} value={t.id}>{t.name}</option>
                  ))}
                </CFormSelect>
              </CCol>
            )}

            {/* Room selector */}
            {viewMode === 'room' && isAdmin && (
              <CCol xs="auto">
                <CFormLabel htmlFor="roomSelect" className="small mb-1 text-muted">Sala</CFormLabel>
                <CFormSelect
                  id="roomSelect"
                  size="sm"
                  value={selectedRoomId}
                  onChange={(e) => setSelectedRoomId(e.target.value)}
                  style={{ minWidth: '200px' }}
                >
                  <option value="">Selecionar sala</option>
                  {sortedRooms.map(r => (
                    <option key={r.id} value={r.id}>{roomOptionLabel(r, buildings, multiBuilding)}</option>
                  ))}
                </CFormSelect>
              </CCol>
            )}

            {/* Week navigation */}
            <CCol xs="auto" className="ms-auto">
              <WeekNavigator value={weekStart} onChange={setWeekStart} />
            </CCol>
          </CRow>
        </CCardBody>
      </CCard>

      <CCard
        ref={timetableRef}
        tabIndex={-1}
        className="border-0 mb-4 schedule-grid-card"
        data-tutorial-target="schedule-grid"
      >
        <CCardHeader className="bg-transparent fw-semibold d-flex align-items-center justify-content-between py-2">
          <span>
            Grelha semanal
            {hasPendingDraft && <CBadge color="warning" className="ms-2">Proposta pendente</CBadge>}
            {weekIsUnpublished && <span className="small text-muted fw-normal ms-2">Por publicar</span>}
          </span>
          <div className="d-flex align-items-center gap-2">
            {createModeActive && loadingWeekOffers && (
              <span
                role="status"
                aria-label="A procurar horas possíveis…"
                className="d-inline-flex align-items-center gap-2 small text-muted fw-normal"
              >
                <CSpinner
                  size="sm"
                  className="text-secondary"
                  role="presentation"
                  aria-hidden="true"
                  visuallyHiddenLabel=""
                />
                A procurar horas possíveis…
              </span>
            )}
            {loadingWeek && <CSpinner size="sm" className="text-secondary" />}
            {(createModeActive || canCreateLesson) && (
              <CButton
                type="button"
                color="primary"
                variant="outline"
                size="sm"
                aria-pressed={createModeActive}
                onClick={() => setCreateMode((active) => !active)}
              >
                {createModeActive ? 'Fechar' : 'Criar aula'}
              </CButton>
            )}
          </div>
        </CCardHeader>
        <CCardBody className="p-0">
          {previewableProposalId != null && (
            <ProposalPreviewToggle
              showingProposal={showingProposal}
              onChange={(show) => setPreviewedProposalId(show ? previewableProposalId : null)}
            />
          )}
          {showNoPossibleOffer && (
            <div className="p-3 pb-0">
              <FeedbackBanner tone="info">
                Nenhuma hora desta semana aceita uma aula
              </FeedbackBanner>
            </div>
          )}
          {createModeActive && weekOffersError && (
            <div className="p-3 pb-0">
              <FeedbackBanner
                tone="danger"
                action={(
                  <CButton
                    type="button"
                    color="secondary"
                    variant="outline"
                    size="sm"
                    onClick={() => void refetchWeekOffers()}
                  >
                    Tentar novamente
                  </CButton>
                )}
              >
                Não foi possível carregar as horas possíveis desta semana.
              </FeedbackBanner>
            </div>
          )}
          {rolesLoadError && rolesEnabled && (
            <div className="p-3 pb-0">
              <FeedbackBanner tone="warning">
                Não foi possível carregar os cargos e reuniões desta semana.
              </FeedbackBanner>
            </div>
          )}
          {weekGridContent}
        </CCardBody>
      </CCard>

      {!readOnly && !isTutorial && <LessonHistory />}

      {viewMode === 'class' && Boolean(classId) && (
        <CCard className="border-0">
          <CCardHeader className="bg-transparent fw-semibold">Progresso por disciplina</CCardHeader>
          <CCardBody>
            <KPISidebar
              subjects={classSubjects}
              isLoading={loadingClassDetails}
              isError={classDetailsError}
            />
          </CCardBody>
        </CCard>
      )}
    </div>
  )
}

export default Schedules
