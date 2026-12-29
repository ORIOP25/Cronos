import { useState, useMemo, useCallback, memo } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import {
  CCard, CCardBody, CCardHeader, CCol, CRow, CButton,
  CBadge, CSpinner, CFormInput, CFormSelect, CFormFeedback, CProgress, CProgressBar,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import {
  cilArrowLeft, cilPencil, cilSave,
  cilPeople, cilBook, cilCheckCircle,
  cilBookmark, cilChevronRight, cilSettings, cilCalendar,
} from '@coreui/icons'

import {
  useBuildings,
  useClassBuildingDays,
  useClassDetails,
  useCreateClassBuildingDay,
  useDeleteClassBuildingDay,
  useUpdateCourseClass,
  useUpdateClassProgress,
  useClassSubjects,
  useClassAvailability,
  useRooms,
} from '../features/catalog/data'
import Breadcrumbs from '../components/Breadcrumbs'
import ConfirmationModal from '../components/ConfirmationModal'
import FeedbackBanner from '../components/FeedbackBanner'
import ProgressiveDetails from '../components/ProgressiveDetails'
import RoomTypeBadge from '../components/RoomTypeBadge'
import ClassAvailabilityModal from '../components/ClassAvailabilityModal'
import { useTeachers } from '../features/members/data'
import { DAY_LABELS } from '../constants'
import { getApiErrorCode, getApiErrorMessage, getClassHomeRoomErrorMessage, joinNames } from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'
import { formatDate, formatDurationHours } from '../utils/formatUtils'
import { TXT } from '../utils/terminology'
import { formatGradeLevel, homeRoomHeading, homeRoomSentenceSubject } from '../utils/presentation'

// ==========================================
//  HELPERS
// ==========================================

/** Cor da barra de progresso conforme percentagem (exception: red→green gradient) */
const getProgressColor = (pct) => {
  if (pct >= 100) return 'var(--rs-progress-green)'
  if (pct >= 60)  return 'var(--rs-progress-yellow)'
  if (pct >= 30)  return 'var(--rs-progress-orange)'
  return 'var(--rs-progress-red)'
}

/** Resumo das marcas da turma. Sem proposta, a turma está disponível a qualquer hora. */
const summarizeClassAvailability = (availability) => {
  if (!availability?.submitted) return 'Sem proposta: disponível a qualquer hora.'
  const slots = availability.slots ?? []
  const aulas = slots.filter((row) => row.score === 2).length
  const adicionais = slots.filter((row) => row.score === 0).length
  const parts = []
  if (aulas) parts.push(`${aulas} em Aulas`)
  if (adicionais) parts.push(`${adicionais} em Adicionais`)
  return parts.join(' · ')
}

const AUTOMATIC_HOME_ROOM = ''

/**
 * Salas que a turma pode escolher: ativas e com lugares para os alunos.
 * A sala da turma atual entra sempre, para o campo mostrar o valor guardado
 * e uma gravação sem mudança não a apague.
 */
const homeRoomChoices = (rooms, { classSize, currentHomeRoom }) => {
  const currentId = currentHomeRoom?.id
  const choices = rooms.filter(room => room.id === currentId || (!room.is_archived && room.capacity >= classSize))
  const listed = choices.some(room => room.id === currentId)
  return currentHomeRoom && !listed ? [currentHomeRoom, ...choices] : choices
}

/**
 * Corpo do PATCH da turma. A sala só entra quando muda: a sala guardada que
 * ficou pequena não pode bloquear o aumento da turma (D13).
 */
const classHeaderPayload = ({
  name,
  size,
  homeRoomId,
  currentHomeRoomId,
  buildingId,
  currentBuildingId,
  directorTeacherId,
  currentDirectorTeacherId,
}) => {
  const nextDirectorId = directorTeacherId === '' ? null : Number(directorTeacherId)
  return {
    ...(buildingId !== undefined && buildingId !== currentBuildingId ? { building_id: buildingId } : {}),
    ...(homeRoomId === currentHomeRoomId
      ? { name, size }
      : { name, size, home_room_id: homeRoomId }),
    ...(nextDirectorId === (currentDirectorTeacherId ?? null)
      ? {}
      : { director_teacher_id: nextDirectorId }),
  }
}

const buildingDayErrorMessage = (error) => {
  if (getApiErrorCode(error) === 'building_day_overlap') {
    return 'Já existe outro dia noutro edifício para esta turma e dia da semana neste período.'
  }
  return getApiErrorMessage(error, 'Não foi possível guardar o dia noutro edifício. Tente novamente.')
}

const buildingDayRange = (day) => {
  if (day.valid_from && day.valid_until) return `de ${formatDate(day.valid_from)} a ${formatDate(day.valid_until)}`
  if (day.valid_from) return `a partir de ${formatDate(day.valid_from)}`
  if (day.valid_until) return `até ${formatDate(day.valid_until)}`
  return ''
}

const homeRoomOptionLabel = (room, classId) => {
  const otherClasses = (room.home_classes ?? []).filter(turma => turma.id !== classId).map(turma => turma.name)
  const base = `${room.name} · ${room.room_type?.name ?? '—'} · ${room.capacity} lugares`
  return otherClasses.length ? `${base} · também é sala da turma ${joinNames(otherClasses)}` : base
}

// ==========================================
//  SUB-COMPONENT: Linha de módulo com progresso editável
// ==========================================
const moduleTeacherText = (module) => {
  if (module.teacher_is_active === false) return 'Sem professor ativo'
  if (module.teacher_id === null) return 'Sem professor'
  return module.teacher_name || ''
}

const ModuleRow = memo(function ModuleRow({ module, isEditing, editValue, onChangeHours, beforeCronosUntil }) {
  // Quando editValue é 0, mostramos string vazia para UX limpa
  const rawEditValue = editValue === 0 ? '' : editValue
  const numericValue = editValue || 0
  const activeHours = isEditing ? numericValue : module.hours_completed
  const pct = module.hours_total > 0
    ? Math.round((activeHours / module.hours_total) * 100)
    : 0
  const displayPct = Math.min(pct, 100)
  const displayHours = activeHours

  const handleInputChange = (e) => {
    const raw = e.target.value
    // Permitir campo vazio (interpretado como 0)
    if (raw === '') {
      onChangeHours(module.id, 0)
      return
    }
    const parsed = Number.parseInt(raw, 10)
    if (!Number.isNaN(parsed)) {
      onChangeHours(module.id, parsed)
    }
  }

  return (
    <div className="py-2 border-bottom">
      <div className="d-flex justify-content-between align-items-center mb-1">
        <div className="d-flex align-items-center gap-2" style={{ minWidth: 0, flex: 1 }}>
          {module.is_completed && !isEditing && (
            <CIcon icon={cilCheckCircle} className="text-success flex-shrink-0" size="sm" />
          )}
          <span className="text-truncate fw-medium" style={{ fontSize: 'var(--cronos-text-body)' }}>
            {module.code && <span className="text-muted me-1">{module.code}</span>}
            {module.name}
          </span>
          {moduleTeacherText(module) && (
            <span className="text-muted text-truncate" style={{ fontSize: 'var(--cronos-text-small)' }}>
              {moduleTeacherText(module)}
            </span>
          )}
        </div>
        <div className="d-flex align-items-center gap-2 flex-shrink-0 ms-2">
          {isEditing ? (
            <div className="d-flex align-items-center gap-1">
              <CFormInput
                type="number"
                min={0}
                max={module.hours_total}
                value={rawEditValue}
                placeholder="0"
                onChange={handleInputChange}
                size="sm"
                aria-label={`Horas de ${module.name}`}
                aria-describedby="progress-total-help"
                style={{ width: '70px', textAlign: 'center' }}
              />
              <span className="text-muted fw-medium" style={{ fontSize: 'var(--cronos-text-small)', whiteSpace: 'nowrap' }}>
                / {module.hours_total}h
              </span>
            </div>
          ) : (
            <span className="text-muted" style={{ fontSize: 'var(--cronos-text-small)', whiteSpace: 'nowrap' }}>
              {displayHours}/{module.hours_total}h
            </span>
          )}
          <CBadge
            shape="rounded-pill"
            className="zen-badge-progress"
            style={{ backgroundColor: getProgressColor(displayPct) }}
          >
            {displayPct}%
          </CBadge>
        </div>
      </div>
      {module.hours_before_cronos > 0 && (
        <div className="text-muted mt-1" style={{ fontSize: 'var(--cronos-text-small)' }}>
          {formatDurationHours(module.hours_before_cronos)} antes do Cronos
          {beforeCronosUntil ? `, até ${formatDate(beforeCronosUntil)}` : ''}
        </div>
      )}
      <CProgress thin className="mt-1">
        <CProgressBar value={displayPct} style={{ width: `${displayPct}%`, backgroundColor: getProgressColor(displayPct) }} />
      </CProgress>
    </div>
  )
})

// ==========================================
//  SUB-COMPONENT: Card de disciplina com accordion
// ==========================================
const subjectCardPropsEqual = (previous, next) => {
  if (
    previous.subject !== next.subject
    || previous.isEditing !== next.isEditing
    || previous.onChangeHours !== next.onChangeHours
    || previous.beforeCronosUntil !== next.beforeCronosUntil
  ) return false
  if (!next.isEditing) return true
  return next.subject.modules.every(
    (module) => previous.editMap?.[module.id] === next.editMap?.[module.id],
  )
}

const SubjectCard = memo(function SubjectCard({ subject, isEditing, editMap, onChangeHours, beforeCronosUntil }) {
  const pct = Math.round(subject.overall_percentage)
  const sortedModules = useMemo(
    () => [...subject.modules].sort((a, b) => a.order - b.order),
    [subject.modules],
  )

  return (
    <ProgressiveDetails
      className="compact-disclosure"
      open={isEditing}
      summary={(
        <div className="flex-grow-1">
        <div className="d-flex justify-content-between align-items-center">
          <div className="d-flex align-items-center gap-2">
            <CIcon icon={cilBook} className="text-info" size="sm" />
            <strong style={{ fontSize: 'var(--cronos-text-body)' }}>{subject.name}</strong>
            <RoomTypeBadge roomType={subject.room_type} />
          </div>
          <div className="d-flex align-items-center gap-2">
            <span className="text-muted" style={{ fontSize: 'var(--cronos-text-small)' }}>
              {subject.completed_hours}/{subject.total_hours}h
            </span>
            <CBadge
              shape="rounded-pill"
              className="zen-badge-progress"
              style={{ backgroundColor: getProgressColor(pct) }}
            >
              {pct}%
            </CBadge>
          </div>
        </div>
        <CProgress thin className="mt-2">
          <CProgressBar value={Math.min(pct, 100)} style={{ width: `${Math.min(pct, 100)}%`, backgroundColor: getProgressColor(pct) }} />
        </CProgress>
        </div>
      )}
    >
      <div className="compact-disclosure__body">
        {sortedModules.map(mod => (
          <ModuleRow
            key={mod.id}
            module={mod}
            isEditing={isEditing}
            editValue={editMap[mod.id] ?? mod.hours_completed}
            onChangeHours={onChangeHours}
            beforeCronosUntil={beforeCronosUntil}
          />
        ))}
        {subject.modules.length === 0 && (
          <p className="text-muted text-center py-2 mb-0" style={{ fontSize: 'var(--cronos-text-small)' }}>
            Nenhum módulo selecionado para esta turma.
          </p>
        )}
      </div>
    </ProgressiveDetails>
  )
}, subjectCardPropsEqual)

// ==========================================
//  COMPONENT PRINCIPAL: ClassDetails
// ==========================================
const ClassDetails = () => {
  const { courseId, classId } = useParams()
  const navigate = useNavigate()
  const numClassId = Number(classId)
  const numCourseId = Number(courseId)

  // --- DATA ---
  const { data: classData, isLoading, error } = useClassDetails(numClassId)
  const { data: classSubjects, isLoading: subjectsLoading } = useClassSubjects(numClassId)
  const classAvailabilityQuery = useClassAvailability({ classId: numClassId })
  const { data: rooms = [], isLoading: roomsLoading, isError: roomsError, refetch: refetchRooms } = useRooms()
  const { data: teachers = [] } = useTeachers()
  const { data: buildings = [] } = useBuildings()
  const multiBuilding = buildings.length >= 2
  const classBuildingDaysQuery = useClassBuildingDays(numClassId, { enabled: multiBuilding })
  const createClassBuildingDay = useCreateClassBuildingDay()
  const deleteClassBuildingDay = useDeleteClassBuildingDay()
  const updateClass = useUpdateCourseClass()
  const updateProgress = useUpdateClassProgress()
  const attemptScope = useAttemptScope()

  // --- STATE: Edição do header ---
  const [editingHeader, setEditingHeader] = useState(false)
  const [headerForm, setHeaderForm] = useState({
    name: '',
    size: 25,
    homeRoomId: AUTOMATIC_HOME_ROOM,
    buildingId: '',
    directorTeacherId: '',
  })
  const [homeRoomError, setHomeRoomError] = useState('')
  const [headerError, setHeaderError] = useState('')

  // --- STATE: Dias noutro edifício ---
  const [buildingDayForm, setBuildingDayForm] = useState({
    buildingId: '',
    weekday: '0',
    validFrom: '',
    validUntil: '',
  })
  const [buildingDayError, setBuildingDayError] = useState('')
  const [buildingDayToDelete, setBuildingDayToDelete] = useState(null)

  // --- STATE: Disponibilidade da turma ---
  const [availabilityOpen, setAvailabilityOpen] = useState(false)

  const availabilitySummary = useMemo(() => {
    if (classAvailabilityQuery.isLoading) return 'A carregar disponibilidade…'
    if (classAvailabilityQuery.error) return 'Não foi possível carregar a disponibilidade.'
    return summarizeClassAvailability(classAvailabilityQuery.data)
  }, [classAvailabilityQuery.isLoading, classAvailabilityQuery.error, classAvailabilityQuery.data])

  // --- STATE: Edição de progresso ---
  const [editingProgress, setEditingProgress] = useState(false)
  const [progressEdit, setProgressEdit] = useState({})

  // --- MEMOIZED: Totais globais ---
  // eslint-disable-next-line react-hooks/preserve-manual-memoization
  const globalStats = useMemo(() => {
    if (!classData?.subjects) return { totalHours: 0, completedHours: 0, pct: 0, totalModules: 0, completedModules: 0 }
    let totalH = 0, completedH = 0, totalM = 0, completedM = 0
    for (const s of classData.subjects) {
      totalH += s.total_hours
      completedH += s.completed_hours
      for (const m of s.modules) {
        totalM++
        if (m.is_completed) completedM++
      }
    }
    return {
      totalHours: totalH,
      completedHours: completedH,
      pct: totalH > 0 ? Math.round((completedH / totalH) * 100) : 0,
      totalModules: totalM,
      completedModules: completedM,
    }
    }, [classData?.subjects])

  // ==========================================
  //  HANDLERS: Header
  // ==========================================
  const startEditHeader = useCallback(() => {
    setHeaderForm({
      name: classData.name,
      size: classData.size,
      homeRoomId: String(classData.home_room?.id ?? AUTOMATIC_HOME_ROOM),
      buildingId: String(classData.building_id ?? ''),
      directorTeacherId: classData.director_teacher_id != null ? String(classData.director_teacher_id) : '',
    })
    setHomeRoomError('')
    setHeaderError('')
    setEditingHeader(true)
  }, [classData])

  const cancelEditHeader = () => {
    setHomeRoomError('')
    setHeaderError('')
    setEditingHeader(false)
  }

  const saveHeader = () => {
    const trimName = headerForm.name.trim()
    const size = Number.parseInt(headerForm.size, 10)
    if (!trimName) {
      setHeaderError('Indique o nome da turma.')
      return
    }
    if (Number.isNaN(size) || size <= 0) {
      setHeaderError('Indique uma capacidade válida, maior que zero.')
      return
    }
    setHeaderError('')
    const homeRoomId = headerForm.homeRoomId === AUTOMATIC_HOME_ROOM ? null : Number(headerForm.homeRoomId)
    const data = classHeaderPayload({
      name: trimName,
      size,
      homeRoomId,
      currentHomeRoomId: classData.home_room?.id ?? null,
      buildingId: multiBuilding && headerForm.buildingId !== '' ? Number(headerForm.buildingId) : undefined,
      currentBuildingId: classData.building_id ?? null,
      directorTeacherId: headerForm.directorTeacherId,
      currentDirectorTeacherId: classData.director_teacher_id ?? null,
    })

    updateClass.mutate(
      { courseId: numCourseId, classId: numClassId, data },
      attemptScope.guard({
        onSuccess: () => {
          setHomeRoomError('')
          setEditingHeader(false)
          toast.success('Turma atualizada.')
        },
        onError: (error) => {
          const roomMessage = Object.hasOwn(data, 'home_room_id') ? getClassHomeRoomErrorMessage(error) : null
          if (roomMessage) {
            setHomeRoomError(roomMessage)
            return
          }
          toast.error(getApiErrorMessage(error, 'Não foi possível guardar a turma. Tente novamente.'))
        },
      })
    )
  }

  // ==========================================
  //  HANDLERS: Progresso
  // ==========================================
  const startEditProgress = useCallback(() => {
    // Preencher editMap com valores atuais
    const map = {}
    for (const s of classData.subjects || []) {
      for (const m of s.modules) {
        map[m.id] = m.hours_completed
      }
    }
    setProgressEdit(map)
    setEditingProgress(true)
  }, [classData])

  const cancelEditProgress = () => {
    setEditingProgress(false)
    setProgressEdit({})
  }

  const handleChangeHours = useCallback((moduleId, value) => {
    setProgressEdit(prev => ({ ...prev, [moduleId]: value }))
  }, [])

  const saveProgress = () => {
    // Filtrar apenas módulos cujo valor mudou
    const changes = []
    for (const s of classData.subjects || []) {
      for (const m of s.modules) {
        const newVal = progressEdit[m.id]
        if (newVal !== undefined && newVal !== m.hours_completed) {
          changes.push({ module_id: m.id, hours_completed: Math.max(0, Math.min(newVal, m.hours_total)) })
        }
      }
    }

    if (changes.length === 0) {
      setEditingProgress(false)
      return
    }

    updateProgress.mutate(
      { classId: numClassId, progress: changes },
      attemptScope.guard({
        onSuccess: () => {
          setEditingProgress(false)
          setProgressEdit({})
          toast.success('Progresso atualizado.')
        },
        onError: (error) => toast.error(getApiErrorMessage(error, 'Não foi possível atualizar o progresso. Tente novamente.')),
      })
    )
  }

  // ==========================================
  //  HANDLERS: Dias noutro edifício
  // ==========================================
  const buildingName = (id) => buildings.find((building) => building.id === id)?.name ?? '—'
  const classBuildingDays = classBuildingDaysQuery.data ?? []
  const selectedBuildingDayBuildingId = buildingDayForm.buildingId === ''
    ? String(buildings[0]?.id ?? '')
    : String(buildingDayForm.buildingId)

  const addBuildingDay = async () => {
    const buildingId = Number(selectedBuildingDayBuildingId)
    if (!buildingId) {
      setBuildingDayError('Escolha um edifício.')
      return
    }
    setBuildingDayError('')
    try {
      await createClassBuildingDay.mutateAsync({
        classId: numClassId,
        payload: {
          building_id: buildingId,
          weekday: Number(buildingDayForm.weekday),
          valid_from: buildingDayForm.validFrom || null,
          valid_until: buildingDayForm.validUntil || null,
        },
      })
      setBuildingDayForm({ buildingId: '', weekday: '0', validFrom: '', validUntil: '' })
      toast.success('Dia noutro edifício adicionado.')
    } catch (error) {
      setBuildingDayError(buildingDayErrorMessage(error))
    }
  }

  const confirmDeleteBuildingDay = async () => {
    if (!buildingDayToDelete) return
    try {
      await deleteClassBuildingDay.mutateAsync({ classId: numClassId, dayId: buildingDayToDelete.id })
      setBuildingDayToDelete(null)
      toast.success('Dia noutro edifício removido.')
    } catch (error) {
      setBuildingDayToDelete(null)
      toast.error(getApiErrorMessage(error, 'Não foi possível remover o dia noutro edifício.'))
    }
  }

  // --- MEMOIZED: Valores derivados para o header e a lista de disciplinas ---
  const classSize = classData?.size
  const homeRoom = classData?.home_room
  const classSubjectsList = classData?.subjects
  const directorTeacherId = classData?.director_teacher_id

  const sortedSubjects = useMemo(() => (
    classSubjectsList
      ? [...classSubjectsList].sort((a, b) => a.name.localeCompare(b.name))
      : []
  ), [classSubjectsList])

  const roomChoices = useMemo(() => {
    const typedSize = Number.parseInt(headerForm.size, 10)
    return homeRoomChoices(rooms, {
      classSize: Number.isNaN(typedSize) || typedSize <= 0 ? (classSize ?? 0) : typedSize,
      currentHomeRoom: homeRoom,
    })
  }, [rooms, headerForm.size, classSize, homeRoom])

  const directorOptions = useMemo(() => {
    const options = teachers
      .filter((teacher) => teacher.is_active !== false)
      .sort((left, right) => left.name.localeCompare(right.name))
    if (directorTeacherId != null && !options.some((teacher) => teacher.id === directorTeacherId)) {
      const currentDirector = teachers.find((teacher) => teacher.id === directorTeacherId)
      options.push(currentDirector ?? {
        id: directorTeacherId,
        name: `Professor ${directorTeacherId}`,
      })
    }
    return options
  }, [teachers, directorTeacherId])

  const directorName = useMemo(() => {
    if (directorTeacherId == null) return null
    return teachers.find((teacher) => teacher.id === directorTeacherId)?.name
      ?? `Professor ${directorTeacherId}`
  }, [teachers, directorTeacherId])

  // ==========================================
  //  RENDER: Loading / Error
  // ==========================================
  if (isLoading) {
    return (
      <div className="py-4 text-center">
        <CSpinner color="primary" />
        <p className="text-muted mt-2">A carregar turma...</p>
      </div>
    )
  }

  if (error || !classData) {
    return (
      <div>
        <div className="mb-3"><FeedbackBanner tone="danger">
          <strong>Erro:</strong> {getApiErrorMessage(error, 'Turma não encontrada.')}
        </FeedbackBanner></div>
        <CButton type="button" color="secondary" variant="outline" onClick={() => navigate(`/courses/${numCourseId}`)}>
          <CIcon icon={cilArrowLeft} className="me-1" /> Voltar ao Curso
        </CButton>
      </div>
    )
  }

  const yearLabel = `${classData.start_year}/${classData.end_year}`
  const homeRoomTooSmall = Boolean(homeRoom) && homeRoom.capacity < classData.size

  // ==========================================
  //  RENDER: Page
  // ==========================================
  return (
    <div>
      <Breadcrumbs items={[
        { label: 'Cursos', to: '/courses' },
        { label: classData.course?.abbreviation || classData.course?.name || `Curso ${numCourseId}`, to: `/courses/${numCourseId}` },
        { label: classData.name },
      ]} />

      {/* ==== HEADER DA TURMA ==== */}
      <CCard className="mb-4 border-0 shadow-sm">
        <CCardBody>
          {editingHeader ? (
            /* --- MODO EDIÇÃO --- */
            <>
            <CRow className="g-3 align-items-end">
              <CCol md={4}>
                <label htmlFor="header-name" className="form-label fw-semibold">Nome da turma</label>
                <CFormInput
                  id="header-name"
                  value={headerForm.name}
                  onChange={(e) => {
                    setHeaderError('')
                    setHeaderForm(prev => ({ ...prev, name: e.target.value }))
                  }}
                  placeholder="Ex: TGEI 25/28"
                  autoFocus
                  aria-invalid={headerError ? true : undefined}
                  aria-describedby={headerError ? 'header-validation-error' : undefined}
                />
              </CCol>
              <CCol md={2}>
                <label htmlFor="header-size" className="form-label fw-semibold">Capacidade (alunos)</label>
                <CFormInput
                  id="header-size"
                  type="number"
                  min={1}
                  max={200}
                  value={headerForm.size}
                  onChange={(e) => {
                    setHeaderError('')
                    setHeaderForm(prev => ({ ...prev, size: e.target.value }))
                  }}
                  aria-invalid={headerError ? true : undefined}
                  aria-describedby={headerError ? 'header-validation-error' : undefined}
                />
              </CCol>
              {multiBuilding && (
                <CCol md={3}>
                  <CFormSelect
                    id="header-building"
                    label="Edifício"
                    value={headerForm.buildingId}
                    onChange={(e) => setHeaderForm(prev => ({ ...prev, buildingId: e.target.value }))}
                  >
                    {buildings.map((building) => (
                      <option key={building.id} value={building.id}>{building.name}</option>
                    ))}
                  </CFormSelect>
                </CCol>
              )}
              <CCol md={3}>
                <CFormSelect
                  id="header-home-room"
                  label="Sala da turma"
                  value={headerForm.homeRoomId}
                  onChange={(e) => {
                    setHomeRoomError('')
                    setHeaderForm(prev => ({ ...prev, homeRoomId: e.target.value }))
                  }}
                  invalid={Boolean(homeRoomError)}
                  aria-describedby={homeRoomError ? 'header-home-room-error' : undefined}
                >
                  <option value={AUTOMATIC_HOME_ROOM}>Automática (o Cronos escolhe)</option>
                  {roomChoices.map(room => (
                    <option key={room.id} value={String(room.id)}>{homeRoomOptionLabel(room, numClassId)}</option>
                  ))}
                </CFormSelect>
                {roomsLoading && <div role="status" className="form-text">A carregar salas…</div>}
                {roomsError && (
                  <div>
                    <CFormFeedback id="header-home-room-rooms-error" invalid className="d-block" role="alert">
                      Não foi possível carregar as salas.
                    </CFormFeedback>
                    <CButton type="button" color="secondary" variant="ghost" size="sm" onClick={() => refetchRooms()}>
                      Tentar novamente
                    </CButton>
                  </div>
                )}
                {homeRoomError && (
                  <CFormFeedback id="header-home-room-error" invalid className="d-block" role="alert">{homeRoomError}</CFormFeedback>
                )}
              </CCol>
              <CCol md={3}>
                <CFormSelect
                  id="header-director"
                  label="Diretor de turma"
                  value={headerForm.directorTeacherId}
                  onChange={(e) => setHeaderForm(prev => ({ ...prev, directorTeacherId: e.target.value }))}
                >
                  <option value="">Sem diretor</option>
                  {directorOptions.map(teacher => (
                    <option key={teacher.id} value={String(teacher.id)}>{teacher.name}</option>
                  ))}
                </CFormSelect>
              </CCol>
              <CCol md={3} className="form-actions">
                <CButton type="button" color="secondary" variant="outline" onClick={cancelEditHeader} disabled={updateClass.isPending}>
                  Cancelar
                </CButton>
                <CButton type="button" color="primary" onClick={saveHeader} disabled={updateClass.isPending}>
                  {updateClass.isPending ? <CSpinner size="sm" /> : <CIcon icon={cilSave} className="me-1" />}
                  {TXT.SAVE_CHANGES}
                </CButton>
              </CCol>
            </CRow>
            {headerError && (
              <CFormFeedback id="header-validation-error" invalid className="d-block mt-2" role="alert">{headerError}</CFormFeedback>
            )}
            </>
          ) : (
            /* --- MODO VISUALIZAÇÃO --- */
            <div className="d-flex justify-content-between align-items-start">
              <div>
                <div className="d-flex align-items-center gap-2 mb-2">
                  <h3 className="mb-0 fw-bold">{classData.name}</h3>
                  <CBadge color="primary" shape="rounded-pill">{yearLabel}</CBadge>
                  <CBadge color="secondary" shape="rounded-pill">
                    {formatGradeLevel(classData.grade_level)}
                  </CBadge>
                </div>
                {classData.course && (
                  <div className="d-flex align-items-center gap-1 mb-2 text-muted" style={{ fontSize: 'var(--cronos-text-body)' }}>
                    <CIcon icon={cilBookmark} size="sm" />
                    <span>{classData.course.name}</span>
                    <CBadge color="light" className="text-dark ms-1">{classData.course.abbreviation}</CBadge>
                  </div>
                )}
                {/* --- STATS RÁPIDOS --- */}
                <div className="d-flex flex-wrap gap-4 mt-1" style={{ fontSize: 'var(--cronos-text-small)' }}>
                  <div className="d-flex align-items-center gap-1 text-muted">
                    <CIcon icon={cilPeople} size="sm" />
                    <span>{classData.size} alunos</span>
                  </div>
                  <div className="d-flex align-items-center gap-1 text-muted">
                    <span>{homeRoom ? homeRoomHeading(homeRoom.name) : 'Sala automática'}</span>
                  </div>
                  {multiBuilding && (
                    <div className="d-flex align-items-center gap-1 text-muted">
                      <span>{`Edifício: ${buildingName(classData.building_id)}`}</span>
                    </div>
                  )}
                  <div className="d-flex align-items-center gap-1 text-muted">
                    <span>{`Diretor de turma: ${directorName ?? 'Sem diretor'}`}</span>
                  </div>
                </div>
                {homeRoomTooSmall && (
                  <div className="mt-2">
                    <FeedbackBanner tone="warning">
                      {`${homeRoomSentenceSubject(homeRoom.name)} tem ${homeRoom.capacity} lugares e a turma tem ${classData.size} alunos. Até corrigir, o Cronos escolhe a sala.`}
                    </FeedbackBanner>
                  </div>
                )}
              </div>
              <div className="d-flex gap-2">
                <CButton
                  type="button"
                  color="primary"
                  variant="outline"
                  size="sm"
                  onClick={startEditHeader}
                  title="Editar nome, capacidade e diretor"
                  aria-description="Altera o nome, a capacidade e o diretor de turma."
                >
                  <CIcon icon={cilPencil} className="me-1" />
                  Editar
                </CButton>
              </div>
            </div>
          )}
        </CCardBody>
      </CCard>

      {/* ==== DISPONIBILIDADE DA TURMA ==== */}
      <CCard className="mb-4 border-0 shadow-sm">
        <CCardHeader className="bg-transparent d-flex justify-content-between align-items-center">
          <div className="d-flex align-items-center gap-2">
            <CIcon icon={cilCalendar} className="text-primary" />
            <strong>Disponibilidade</strong>
          </div>
          {!classData.is_archived && (
            <CButton
              type="button"
              color="primary"
              variant="outline"
              size="sm"
              onClick={() => setAvailabilityOpen(true)}
            >
              <CIcon icon={cilPencil} size="sm" className="me-1" />
              Editar disponibilidade
            </CButton>
          )}
        </CCardHeader>
        <CCardBody className="py-2">
          <p className="text-muted mb-0" role={classAvailabilityQuery.isLoading ? 'status' : undefined}>{availabilitySummary}</p>
        </CCardBody>
      </CCard>

      {/* ==== DIAS NOUTRO EDIFÍCIO ==== */}
      {multiBuilding && (
        <CCard className="mb-4 border-0 shadow-sm">
          <CCardHeader className="bg-transparent d-flex align-items-center gap-2">
            <CIcon icon={cilCalendar} className="text-primary" />
            <strong>Dias noutro edifício</strong>
          </CCardHeader>
          <CCardBody>
            {buildingDayError && (
              <div className="mb-3"><FeedbackBanner tone="danger">{buildingDayError}</FeedbackBanner></div>
            )}
            {classBuildingDaysQuery.isLoading ? (
              <p className="text-muted mb-3" role="status">A carregar dias…</p>
            ) : classBuildingDays.length === 0 ? (
              <p className="text-muted mb-3">Esta turma está sempre no seu edifício.</p>
            ) : (
              <ul className="list-unstyled mb-3">
                {classBuildingDays.map((day) => (
                  <li
                    key={day.id}
                    className="d-flex justify-content-between align-items-center gap-2 py-2 border-bottom"
                  >
                    <span>
                      <strong>{DAY_LABELS[day.weekday] ?? day.weekday}</strong>
                      {' · '}
                      {buildingName(day.building_id)}
                      {buildingDayRange(day) && (
                        <span className="text-muted">{` · ${buildingDayRange(day)}`}</span>
                      )}
                    </span>
                    <CButton
                      type="button"
                      color="danger"
                      variant="outline"
                      size="sm"
                      aria-label={`Remover ${DAY_LABELS[day.weekday] ?? ''} em ${buildingName(day.building_id)}`}
                      onClick={() => setBuildingDayToDelete(day)}
                    >
                      Remover
                    </CButton>
                  </li>
                ))}
              </ul>
            )}
            <CRow className="g-3 align-items-end">
              <CCol md={3}>
                <CFormSelect
                  id="class-building-day-building"
                  label="Edifício"
                  value={selectedBuildingDayBuildingId}
                  onChange={(e) => setBuildingDayForm(prev => ({ ...prev, buildingId: e.target.value }))}
                >
                  {buildings.map((building) => (
                    <option key={building.id} value={building.id}>{building.name}</option>
                  ))}
                </CFormSelect>
              </CCol>
              <CCol md={2}>
                <CFormSelect
                  id="class-building-day-weekday"
                  label="Dia da semana"
                  value={buildingDayForm.weekday}
                  onChange={(e) => setBuildingDayForm(prev => ({ ...prev, weekday: e.target.value }))}
                >
                  {DAY_LABELS.map((label, index) => (
                    <option key={label} value={index}>{label}</option>
                  ))}
                </CFormSelect>
              </CCol>
              <CCol md={2}>
                <CFormInput
                  id="class-building-day-valid-from"
                  type="date"
                  label="Data de início"
                  value={buildingDayForm.validFrom}
                  onChange={(e) => setBuildingDayForm(prev => ({ ...prev, validFrom: e.target.value }))}
                />
              </CCol>
              <CCol md={2}>
                <CFormInput
                  id="class-building-day-valid-until"
                  type="date"
                  label="Data de fim"
                  value={buildingDayForm.validUntil}
                  onChange={(e) => setBuildingDayForm(prev => ({ ...prev, validUntil: e.target.value }))}
                />
              </CCol>
              <CCol md={3}>
                <CButton
                  type="button"
                  color="primary"
                  variant="outline"
                  onClick={() => { void addBuildingDay() }}
                  disabled={createClassBuildingDay.isPending}
                >
                  {createClassBuildingDay.isPending ? 'A adicionar…' : 'Adicionar dia'}
                </CButton>
              </CCol>
            </CRow>
          </CCardBody>
        </CCard>
      )}

      {/* ==== RESUMO DISCIPLINAS & PROFESSORES (inline) ==== */}
      <CCard className="mb-4 border-0 shadow-sm">
        <CCardHeader className="bg-transparent d-flex justify-content-between align-items-center">
          <div className="d-flex align-items-center gap-2">
            <CIcon icon={cilSettings} className="text-primary" />
            <strong>Disciplinas &amp; Professores</strong>
          </div>
          <CButton
            type="button"
            color="primary"
            variant="outline"
            size="sm"
            onClick={() => navigate(`/courses/${numCourseId}/classes/${numClassId}/subjects`)}
          >
            Gerir
            <CIcon icon={cilChevronRight} size="sm" className="ms-1" />
          </CButton>
        </CCardHeader>
        <CCardBody className="py-2">
          {subjectsLoading ? (
            <p className="text-muted mb-0 py-2" role="status">A carregar disciplinas…</p>
          ) : (classSubjects?.subjects || []).length === 0 ? (
            <p className="text-muted text-center mb-0 py-2">
              Nenhuma disciplina atribuída. Clique em &quot;Gerir&quot; para adicionar disciplinas e atribuir professores.
            </p>
          ) : (
            <div className="table-responsive">
              <table className="table table-sm table-hover mb-0 align-middle" style={{ fontSize: 'var(--cronos-text-body)' }}>
                <thead>
                  <tr className="text-muted">
                    <th style={{ fontWeight: 600 }}>Disciplina</th>
                    <th style={{ fontWeight: 600 }}>Professor</th>
                    <th style={{ fontWeight: 600 }}>Módulos</th>
                  </tr>
                </thead>
                <tbody>
                  {classSubjects.subjects.map(s => {
                    const modules = s.modules || []
                    const selectedCount = modules.filter(module => module.selected).length
                    const jointOtherNames = (s.joint_group?.classes || [])
                      .filter(cls => cls.class_id !== numClassId)
                      .map(cls => cls.class_name)
                      .join(', ')
                    return (
                      <tr key={s.id}>
                        <td>
                          <div className="d-flex align-items-center gap-2">
                            <CIcon icon={cilBook} className="text-info" size="sm" />
                            <span className="fw-medium">{s.subject_name}</span>
                            {jointOtherNames && (
                              <CBadge
                                color="info"
                                title={`Aula conjunta com ${jointOtherNames}`}
                                aria-label={`Aula conjunta com ${jointOtherNames}`}
                              >
                                Conjunta
                              </CBadge>
                            )}
                          </div>
                        </td>
                        <td>
                          {s.teacher_name ? (
                            <span className="text-success">
                              <CIcon icon={cilCheckCircle} size="sm" className="me-1" />
                              {s.teacher_name}
                            </span>
                          ) : (
                            <span className="text-warning fst-italic">Sem professor</span>
                          )}
                        </td>
                        <td>{selectedCount}/{modules.length}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CCardBody>
      </CCard>

      {/* ==== SECÇÃO DE DISCIPLINAS + MÓDULOS ==== */}
      <CCard className="border-0 shadow-sm">
        <CCardHeader className="bg-transparent d-flex justify-content-between align-items-center">
          <div className="d-flex align-items-center gap-2">
            <CIcon icon={cilBook} className="text-info" />
            <strong>Progresso por Disciplina</strong>
          </div>
          {editingProgress ? (
            <div className="form-actions">
              <CButton type="button" color="secondary" variant="outline" size="sm" onClick={cancelEditProgress} disabled={updateProgress.isPending}>
                Cancelar
              </CButton>
              <CButton type="button" color="primary" size="sm" onClick={saveProgress} disabled={updateProgress.isPending}>
                {updateProgress.isPending ? <CSpinner size="sm" /> : <CIcon icon={cilSave} size="sm" className="me-1" />}
                {TXT.SAVE_CHANGES}
              </CButton>
            </div>
          ) : (
            <CButton
              type="button"
              color="primary" variant="outline"
              size="sm"
              onClick={startEditProgress}
              disabled={(classData.subjects || []).length === 0}
            >
              <CIcon icon={cilPencil} size="sm" className="me-1" />
              Editar progresso
            </CButton>
          )}
        </CCardHeader>
        <CCardBody>
          {(classData.subjects || []).length === 0 ? (
            <p className="text-muted text-center mb-0">
              Nenhuma disciplina associada ao curso desta turma.
            </p>
          ) : (
            <>
              {editingProgress && (
                <p className="text-muted small" id="progress-total-help">
                  Escreva o total de horas já dadas em cada módulo. Inclua as aulas que ainda não têm sumário:
                  um sumário entregue depois não soma horas.
                </p>
              )}
              <div className="mb-4">
                <div className="d-flex justify-content-between align-items-center mb-2">
                  <strong style={{ fontSize: 'var(--cronos-text-body)' }}>Progresso Global</strong>
                  <CBadge
                    shape="rounded-pill"
                    className="zen-badge-progress"
                    style={{ fontSize: 'var(--cronos-text-small)', backgroundColor: getProgressColor(globalStats.pct) }}
                  >
                    {globalStats.pct}%
                  </CBadge>
                </div>
                <div
                  className="mb-1"
                  role="progressbar"
                  aria-label="Progresso global da turma"
                  aria-valuemin="0"
                  aria-valuemax="100"
                  aria-valuenow={Math.min(Math.max(Number(globalStats.pct) || 0, 0), 100)}
                  style={{ height: '12px', borderRadius: '6px', backgroundColor: 'var(--color-bg-muted)', overflow: 'hidden' }}
                >
                  <div
                    style={{
                      height: '100%',
                      width: `${Math.min(Math.max(Number(globalStats.pct) || 0, 0), 100)}%`,
                      backgroundColor: getProgressColor(globalStats.pct),
                      borderRadius: '6px',
                      transition: 'width 0.5s ease',
                    }}
                  />
                </div>
                <small className="text-muted">
                  {globalStats.completedHours} de {globalStats.totalHours} horas · {globalStats.completedModules} de {globalStats.totalModules} módulos concluídos
                </small>
              </div>
              <div className="compact-list">
              {sortedSubjects.map(subject => (
                <SubjectCard
                  key={subject.id}
                  subject={subject}
                  isEditing={editingProgress}
                  editMap={progressEdit}
                  onChangeHours={handleChangeHours}
                  beforeCronosUntil={classData.before_cronos_until}
                />
              ))}
              </div>
            </>
          )}
        </CCardBody>
      </CCard>

      {availabilityOpen && (
        <ClassAvailabilityModal
          schoolClass={classData}
          onClose={() => setAvailabilityOpen(false)}
        />
      )}

      <ConfirmationModal
        visible={Boolean(buildingDayToDelete)}
        onClose={() => setBuildingDayToDelete(null)}
        onConfirm={() => { void confirmDeleteBuildingDay() }}
        title="Remover dia noutro edifício"
        message={buildingDayToDelete
          ? `Remover ${DAY_LABELS[buildingDayToDelete.weekday] ?? ''} em ${buildingName(buildingDayToDelete.building_id)}?`
          : ''}
        confirmText="Remover"
        pendingText="A remover…"
        isLoading={deleteClassBuildingDay.isPending}
      />
    </div>
  )
}

export default ClassDetails
