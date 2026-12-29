import { useEffect, useMemo, useState } from 'react'
import StatePanel from './StatePanel'
import { DAY_LABELS } from '../constants'
import { addDays, formatDate, formatDateShort, formatWeekday, normalizeTimeLabel } from '../utils/formatUtils'
import { getSubjectColor } from '../utils/subjectColors'
import { buildWeekGridModel } from '../utils/weekGridModel'
import { getLessonLogStatus } from '../utils/presentation'
import { lowerFirst, reasonLabel } from '../utils/lessonEditLabels'

const OCCURRENCE_CLASSES = {
  GIVEN:       'zen-state-given',
  GAP:         'zen-state-gap',
  SUBSTITUTED: 'zen-state-substituted',
  REVOKED:     'zen-state-planned',
}

const OPEN_OCCURRENCE_CLASS = 'zen-state-open'
const PLANNED_CLASS = 'zen-state-planned'
const PENDING_APPROVAL_STATUSES = ['SUBMITTED', 'REJECTED']

const OCCURRENCE_LABELS = {
  GIVEN:       'Dada',
  GAP:         'Falta',
  SUBSTITUTED: 'Substituída',
  REVOKED:     'Revertida',
}

const ROLE_KIND_LABELS = {
  protected_role: 'Cargo',
  role: 'Cargo',
  meeting: 'Reunião',
}

const roleKindLabel = (entry) => ROLE_KIND_LABELS[entry?.kind] ?? 'Cargo'
const roleNameOf = (entry) => (
  (entry?.kind === 'meeting' ? entry?.title : entry?.role_type_name) || roleKindLabel(entry)
)
const roleTimeRange = (entry) => {
  const start = normalizeTimeLabel(entry?.start_time)
  const end = normalizeTimeLabel(entry?.end_time)
  if (!start) return ''
  return end ? `${start}–${end}` : start
}
const roleDisplayText = (entry) => [roleKindLabel(entry), roleNameOf(entry), roleTimeRange(entry)]
  .filter(Boolean)
  .join(' ')

function RoleEntries({ entries }) {
  if (!entries?.length) return null
  return (
    <div className="week-grid__roles">
      {entries.map((entry, index) => {
        const range = roleTimeRange(entry)
        return (
          <div
            key={`${entry.kind}-${entry.meeting_id ?? entry.role_id ?? 'r'}-${entry.timeslot_id ?? ''}-${index}`}
            className="week-grid__role"
            data-role-kind={entry.kind}
            title={roleDisplayText(entry)}
          >
            <span className="week-grid__role-kind">{roleKindLabel(entry)}</span>{' '}
            <span className="week-grid__role-name">{roleNameOf(entry)}</span>
            {range && <span className="week-grid__role-time">{range}</span>}
          </div>
        )
      })}
    </div>
  )
}

// Some students of several classes: no module, no sumário, no absence report.
const GROUP_LESSON_LABEL = 'Aula de grupo'
const isGroupLesson = (slot) => slot?.block_source === 'group'

const dayNumber = (dateStr) => (typeof dateStr === 'string' ? dateStr.slice(8, 10) : '')

const MAX_CREATE_SUBJECTS = 2
const EMPTY_WEEK_OFFERS = []
const UNPUBLISHED_DAY_LABEL = 'Dia ainda não publicado'

const createAriaLabel = (date, time, subjects = []) => {
  const base = `Criar aula, ${formatWeekday(date)} ${dayNumber(date)}, ${time}`
  return subjects.length ? `${base}, ${subjects.join(', ')}` : base
}
const reasonAriaLabel = (date, time) => `Ver motivo, ${formatWeekday(date)} ${dayNumber(date)}, ${time}`
const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1)
const hasPossibleOffer = (offer) => (offer?.reasons?.length ?? 0) === 0
const subjectNamesOf = (offers) => [...new Set(offers.map((offer) => offer.subject_name).filter(Boolean))]
const subjectSummary = (subjects) => {
  if (subjects.length <= MAX_CREATE_SUBJECTS) return subjects.join(', ')
  return `${subjects.slice(0, MAX_CREATE_SUBJECTS).join(', ')} +${subjects.length - MAX_CREATE_SUBJECTS}`
}
const impossibleOffersOf = (offers) => offers.filter((offer) => !hasPossibleOffer(offer))
const impossibleReasonsText = (offers) => offers.map((offer) => {
  const reasons = (offer.reasons ?? []).map((code) => lowerFirst(reasonLabel(code))).join(', ')
  return offer.subject_name ? `${offer.subject_name} (${reasons})` : reasons
}).join(', ')

function buildOfferMap(weekOffers) {
  const map = new Map()
  if (!Array.isArray(weekOffers)) return map
  weekOffers.forEach((slot) => {
    if (!slot?.date) return
    const start = normalizeTimeLabel(slot.start_time)
    if (!start) return
    map.set(`${slot.date}:${start}`, {
      date: slot.date,
      startTime: start,
      endTime: normalizeTimeLabel(slot.end_time),
      offers: Array.isArray(slot.offers) ? slot.offers : [],
    })
  })
  return map
}

// ---------------------------------------------------------------------------
// Pure helpers — outside component (SonarQube S7721)
// ---------------------------------------------------------------------------

function slotClassNames(slot) {
  if (Array.isArray(slot?.class_infos) && slot.class_infos.length > 0) {
    return slot.class_infos
      .map((item) => item.class_name ?? item.name)
      .filter(Boolean)
      .join(' + ')
  }
  return slot?.class_info?.name ?? ''
}

function jointOtherClassNames(slot) {
  return (slot?.joint_classes ?? [])
    .map((item) => item.name)
    .filter(Boolean)
    .join(', ')
}

function buildTooltipLines(slot, showBuilding = false, showRoom = true) {
  const classNames = slotClassNames(slot)
  const jointNames = jointOtherClassNames(slot)
  return [
    slot.module ? `Módulo: ${slot.module.name} (${slot.module.hours_total}h)` : '',
    slot.teacher ? `Professor: ${slot.teacher.name}` : '',
    showRoom && slot.room ? `Sala: ${slot.room.name}` : '',
    classNames ? `Turma: ${classNames}` : '',
    showBuilding && slot.building ? `Edifício: ${slot.building.name}` : '',
    jointNames ? `Em conjunto com: ${jointNames}` : '',
    slot.hours_given == null ? '' : `Horas dadas: ${slot.hours_given}h`,
  ].filter(Boolean)
}

function groupLessonName(slot) {
  const name = slot.student_group?.name
  return name ? `${GROUP_LESSON_LABEL} ${name}` : GROUP_LESSON_LABEL
}

const groupCounterpart = (slot, perspective) => (
  perspective === 'teacher' ? slotClassNames(slot) : slot.teacher?.name
)

const groupDetails = (slot, perspective) => (
  perspective === 'room'
    ? [slotClassNames(slot), slot.teacher?.name].filter(Boolean).join(' · ')
    : [groupCounterpart(slot, perspective), slot.room?.name].filter(Boolean).join(' · ')
)

function groupAriaLabel(slot, perspective, showBuilding) {
  if (perspective === 'room') {
    return [
      groupLessonName(slot),
      showBuilding && slot.building ? `Edifício ${slot.building.name}` : '',
      slotClassNames(slot),
      slot.teacher?.name,
      slot.status_label,
    ].filter(Boolean).join(', ')
  }
  return [
    groupLessonName(slot),
    showBuilding && slot.building ? `Edifício ${slot.building.name}` : '',
    groupCounterpart(slot, perspective),
    slot.room?.name,
    slot.status_label,
  ].filter(Boolean).join(', ')
}

function BuildingBadge({ building }) {
  return (
    <span className="badge text-bg-light week-grid__building-badge" title={building.name}>
      {building.code || building.name}
    </span>
  )
}

// Never a button: a group lesson has nothing to record.
function GroupEntries({ entries, perspective, showBuilding }) {
  if (!entries.length) return null
  return (
    <div className="week-grid__groups">
      {entries.map((slot, index) => (
        <div
          key={`${slot.student_group?.id ?? 'group'}-${index}`}
          className={`week-grid__card week-grid__card--group${slot.is_draft ? ' is-draft' : ''}${slot.is_cancelled ? ' is-muted' : ''}`}
        >
          <div className="week-grid__subject">
            <span className="week-grid__subject-name">{slot.student_group?.name ?? GROUP_LESSON_LABEL}</span>
          </div>
          {slot.student_group ? <div className="week-grid__secondary">{GROUP_LESSON_LABEL}</div> : null}
          <div className="week-grid__details">
            <span className="week-grid__secondary">
              {groupDetails(slot, perspective)}
            </span>
            {showBuilding && slot.building ? <BuildingBadge building={slot.building} /> : null}
            {slot.status_label ? <span className="week-grid__action">{slot.status_label}</span> : null}
          </div>
          {slot.is_draft ? <div className="badge text-bg-secondary mt-1">Rascunho</div> : null}
        </div>
      ))}
    </div>
  )
}

function buildCellTitle(slotEntries, showBuilding = false, showRoom = true) {
  if (slotEntries.length <= 1) {
    return buildTooltipLines(slotEntries[0], showBuilding, showRoom).join('\n')
  }

  const sections = slotEntries.map((entry, idx) => {
    const lessonLabel = isGroupLesson(entry)
      ? groupLessonName(entry)
      : entry.subject?.name ?? `Aula ${idx + 1}`
    const details = buildTooltipLines(entry, showBuilding, showRoom)
    return [`[${idx + 1}] ${lessonLabel}`, ...details].join('\n')
  })
  return sections.join('\n\n')
}

/** Compute the CSS class and style for a cell based on occurrence status. */
function getCellVisuals(slot) {
  if (!slot) return { className: '', style: {} }
  const color = getSubjectColor(slot.subject?.id ?? 0)

  // 0. Public timetable: a lesson that does not happen
  if (slot.is_cancelled) {
    return { className: `zen-state-card ${OCCURRENCE_CLASSES.GAP} is-muted`, style: {} }
  }

  // 1. Lesson log waiting for approval or sent back by the administrator
  if (PENDING_APPROVAL_STATUSES.includes(slot.lesson_log_status)) {
    return {
      className: `zen-state-card ${getLessonLogStatus(slot.lesson_log_status).stateClass}`,
      style: {},
    }
  }

  // 1b. Completed lesson log
  if (slot.lesson_log_status === 'COMPLETED') {
    return {
      className: `zen-state-card ${getLessonLogStatus('COMPLETED').stateClass} is-muted`,
      style: {},
    }
  }

  // 2. Teacher registered OCCURRENCE (undecided)
  if (slot.lesson_log_status === 'OCCURRENCE') {
    return {
      className: `zen-state-card ${getLessonLogStatus('OCCURRENCE').stateClass} is-muted`,
      style: {},
    }
  }

  // Future/Current slots: Use subject color with opacity
  if (!slot.is_past) {
    return {
      className: 'zen-state-card',
      style: { '--slot-color': color },
    }
  }

  // Past slots with active (undecided) occurrence
  if (slot.occurrence_id && !slot.occurrence_decided_at) {
    return {
      className: `zen-state-card ${OPEN_OCCURRENCE_CLASS} is-muted`,
      style: {},
    }
  }

  // Past slots with decided occurrence
  if (slot.occurrence_status && slot.occurrence_decided_at && OCCURRENCE_CLASSES[slot.occurrence_status]) {
    const cls = OCCURRENCE_CLASSES[slot.occurrence_status]
    if (slot.occurrence_status === 'REVOKED') {
      return {
        className: `zen-state-card ${cls} is-revoked`,
        style: {},
      }
    }
    return {
      className: `zen-state-card ${cls} is-muted`,
      style: {},
    }
  }

  // Past but no occurrence registered yet (Planned/Pending)
  return {
    className: `zen-state-card ${PLANNED_CLASS}`,
    style: { '--slot-color': color },
  }
}

// ---------------------------------------------------------------------------
// SlotCell — individual table cell
// ---------------------------------------------------------------------------
const SlotCell = ({
  slotEntries,
  roleEntries = [],
  isOperationalEnabled,
  onOpenOperationalAction,
  perspective,
  showBuilding = false,
  createSlot = null,
  onCreateLesson,
  onSelectReason,
  unpublishedDay = false,
}) => {
  const hasLessons = Array.isArray(slotEntries) && slotEntries.length > 0
  if (!hasLessons && roleEntries.length === 0) {
    if (createSlot?.kind === 'possible') {
      return (
        <td className="week-grid__cell week-grid__empty week-grid__cell--create">
          <button
            type="button"
            className="week-grid__create"
            aria-label={createAriaLabel(createSlot.date, createSlot.startTime, createSlot.subjects)}
            onClick={() => onCreateLesson?.({
              date: createSlot.date,
              startTime: createSlot.startTime,
              endTime: createSlot.endTime,
            })}
          >
            <span className="week-grid__create-title">Criar aula</span>
            {createSlot.subjectLabel ? (
              <span className="week-grid__create-subjects">{createSlot.subjectLabel}</span>
            ) : null}
          </button>
        </td>
      )
    }
    if (createSlot?.kind === 'impossible') {
      return (
        <td className="week-grid__cell week-grid__empty">
          <button
            type="button"
            className="week-grid__reason-trigger"
            aria-label={reasonAriaLabel(createSlot.date, createSlot.startTime)}
            aria-pressed={createSlot.selected}
            onClick={() => onSelectReason?.(createSlot.key)}
          >
            Ver motivo
          </button>
        </td>
      )
    }
    return (
      <td
        className="week-grid__cell week-grid__empty"
        title={unpublishedDay ? UNPUBLISHED_DAY_LABEL : undefined}
        aria-label={unpublishedDay ? UNPUBLISHED_DAY_LABEL : undefined}
      >
        <span>—</span>
      </td>
    )
  }

  const roleAriaLabel = roleEntries.map(roleDisplayText).join(', ')
  const isRoom = perspective === 'room'
  const showRoom = !isRoom

  if (!hasLessons) {
    return (
      <td
        title={roleAriaLabel}
        className="week-grid__cell week-grid__cell--roles"
        role="gridcell"
        aria-label={roleAriaLabel}
      >
        <RoleEntries entries={roleEntries} />
      </td>
    )
  }

  // A group lesson runs beside the subject of a linked class: that is not a conflict.
  const lessonEntries = slotEntries.filter((entry) => !isGroupLesson(entry))
  const groupEntries = slotEntries.filter(isGroupLesson)
  const groupAria = groupEntries.map((entry) => groupAriaLabel(entry, perspective, showBuilding)).join(', ')
  const groupCards = <GroupEntries entries={groupEntries} perspective={perspective} showBuilding={showBuilding} />

  if (lessonEntries.length === 0) {
    return (
      <td
        title={buildCellTitle(slotEntries, showBuilding, showRoom)}
        className="week-grid__cell week-grid__cell--groups"
        role="gridcell"
        aria-label={[groupAria, roleAriaLabel].filter(Boolean).join(', ')}
      >
        {groupCards}
        <RoleEntries entries={roleEntries} />
      </td>
    )
  }

  const buildLessonView = (slot, { hasCollision = false } = {}) => {
    const canCreateOccurrence = slot.can_create_occurrence !== false
    const canDecideOccurrence = Boolean(slot.can_decide_occurrence)

    // V4.1: All slots with valid context are clickable.
    // The LessonLogModal handles read-only/edit mode based on slot state.
    const canOpenOperationalAction = Boolean(
      isOperationalEnabled
      && !hasCollision
      && (slot.operational_block_id || slot.scheduler_lesson_id)
      && slot.date
      && typeof onOpenOperationalAction === 'function'
    )

    let operationalBlockReason = ''
    if (isOperationalEnabled && !canOpenOperationalAction) {
      if (hasCollision) {
        operationalBlockReason = 'Conflito neste bloco. Use a página Faltas para análise.'
      } else if (!(slot.scheduler_lesson_id || slot.operational_block_id) || !slot.date) {
        operationalBlockReason = 'Este bloco ainda não pode ser registado.'
      }
    }

    const { className: cellClassName, style: cellStyle } = getCellVisuals(slot)
    const isSubstituteBlock = slot.is_substituted_block === true
    let statusLabel = null
    if (slot.status_label) {
      statusLabel = slot.status_label
    } else if (isSubstituteBlock) {
      statusLabel = 'Substituição'
    } else if (slot.counted_automatically && slot.lesson_log_status === 'COMPLETED') {
      statusLabel = 'Contada automaticamente'
    } else if (slot.lesson_log_status === 'COMPLETED') {
      statusLabel = 'Concluído'
    } else if (slot.lesson_log_status === 'OCCURRENCE') {
      statusLabel = getLessonLogStatus('OCCURRENCE').label
    } else if (PENDING_APPROVAL_STATUSES.includes(slot.lesson_log_status)) {
      statusLabel = getLessonLogStatus(slot.lesson_log_status).label
    } else if (slot.occurrence_status && slot.occurrence_decided_at) {
      statusLabel = OCCURRENCE_LABELS[slot.occurrence_status] ?? slot.occurrence_status
    } else if (slot.occurrence_id && !slot.occurrence_decided_at) {
      statusLabel = 'Ocorrência'
    }

    const handleOpenOperationalAction = () => {
      if (!canOpenOperationalAction) {
        return
      }
      onOpenOperationalAction({
        ...slot,
        can_create_occurrence: canCreateOccurrence,
        can_decide_occurrence: canDecideOccurrence,
      })
    }

    const isDraft = slot.is_draft === true
    // A teacher's own grid names the class; a class grid names the teacher.
    const showsClass = perspective === 'teacher'
    const multiClassNames = Array.isArray(slot.class_infos) && slot.class_infos.length > 1
      ? slotClassNames(slot)
      : ''
    let jointDisplay = ''
    if (perspective === 'class') jointDisplay = multiClassNames || jointOtherClassNames(slot)
    const classesOnOwnLine = isRoom && slot.class_infos?.length > 1
    if (classesOnOwnLine) jointDisplay = slotClassNames(slot)
    const counterpart = showsClass ? slotClassNames(slot) : slot.teacher?.name
    const detailsText = isRoom
      ? [jointDisplay ? '' : slotClassNames(slot), slot.teacher?.name].filter(Boolean).join(' · ')
      : [counterpart, slot.room?.name].filter(Boolean).join(' · ')

    const cardContent = (
        <div
          className={`${cellClassName} week-grid__card${isDraft ? ' is-draft' : ''}${classesOnOwnLine ? ' week-grid__card--lines' : ''}`}
          style={cellStyle}
        >
        <div className="week-grid__subject">
          <span className="week-grid__subject-name">{slot.subject?.name ?? '—'}</span>
          {jointDisplay ? <span className="week-grid__classes">{jointDisplay}</span> : null}
        </div>
        <div className="week-grid__details">
          <span className="week-grid__secondary">
            {detailsText}
          </span>
          {showBuilding && slot.building ? <BuildingBadge building={slot.building} /> : null}
          {statusLabel ? (
            <span className={`week-grid__action${slot.lesson_log_status === 'COMPLETED' ? ' week-grid__action--completed' : ''}`}>
              {statusLabel}
            </span>
          ) : canOpenOperationalAction ? (
            <span className="week-grid__action">
              Registar
            </span>
          ) : null}
        </div>
        {hasCollision ? (
          <div className="badge text-bg-danger mt-1">
            Conflito x{lessonEntries.length}
          </div>
        ) : null}
        {isDraft ? (
          <div className="badge text-bg-secondary mt-1">
            Rascunho
          </div>
        ) : null}
        {!canOpenOperationalAction && operationalBlockReason ? (
          <div className="week-grid__secondary">
            {operationalBlockReason}
          </div>
        ) : null}
      </div>
    )

    const ariaStatus = slot?.lesson_log_status === 'COMPLETED' && !slot.counted_automatically
      ? 'Concluída'
      : (statusLabel ?? 'Planeado')

    let ariaLabel = ''
    if (isRoom) {
      const ariaBuilding = showBuilding && slot.building ? `Edifício ${slot.building.name}` : ''
      ariaLabel = [
        slot.subject?.name ?? 'Sem disciplina',
        ariaBuilding,
        slotClassNames(slot),
        slot.teacher?.name,
        ariaStatus,
      ].filter(Boolean).join(', ')
    } else {
      const jointClassNames = jointOtherClassNames(slot)
      const ariaClassNames = showsClass ? '' : multiClassNames
      const ariaBuilding = showBuilding && slot.building ? `Edifício ${slot.building.name}, ` : ''
      ariaLabel = `${slot.subject?.name ?? 'Sem disciplina'}, ${ariaBuilding}${ariaClassNames ? `${ariaClassNames}, ` : ''}${jointClassNames ? `em conjunto com ${jointClassNames}, ` : ''}${counterpart ?? ''}, ${slot.room?.name ?? ''}, ${ariaStatus}`
    }

    return { slot, canOpenOperationalAction, handleOpenOperationalAction, cardContent, ariaLabel }
  }

  const entryViews = isRoom
    ? lessonEntries.map((entry) => buildLessonView(entry))
    : [buildLessonView(lessonEntries[0], { hasCollision: lessonEntries.length > 1 })]

  const titleText = buildCellTitle(slotEntries, showBuilding, showRoom)

  const baseAria = isRoom
    ? entryViews.map((view) => view.ariaLabel).join('; ')
    : entryViews[0].ariaLabel
  const ariaLabel = `${baseAria}${groupAria ? `${isRoom ? '; ' : ', '}${groupAria}` : ''}${roleAriaLabel ? `${isRoom ? '; ' : ', '}${roleAriaLabel}` : ''}`

  const lessonButtonLabel = (slot) => {
    const subjectName = slot.subject?.name ?? 'aula'
    if (!isRoom) return `Abrir registo de ${subjectName}`
    return `Abrir registo de ${[subjectName, slotClassNames(slot), slot.teacher?.name].filter(Boolean).join(', ')}`
  }

  const lessonKey = (slot, index) => {
    if (slot.scheduler_lesson_id != null) return `lesson-${slot.scheduler_lesson_id}`
    if (slot.operational_block_id != null) return `block-${slot.operational_block_id}`
    return `entry-${index}`
  }

  const renderLessonButton = (view, key) => (
    <button
      key={key}
      type="button"
      onClick={view.handleOpenOperationalAction}
      disabled={!view.canOpenOperationalAction}
      className="week-grid__button"
      aria-label={view.canOpenOperationalAction ? lessonButtonLabel(view.slot) : undefined}
    >
      {view.cardContent}
    </button>
  )

  return (
    <td
      title={titleText}
      className={`week-grid__cell${groupEntries.length ? ' week-grid__cell--groups' : ''}`}
      role="gridcell"
      aria-label={ariaLabel}
    >
      {isRoom && entryViews.length > 1 ? (
        <div className="week-grid__lessons">
          {entryViews.map((view, index) => renderLessonButton(
            view,
            lessonKey(view.slot, index),
          ))}
        </div>
      ) : renderLessonButton(entryViews[0])}
      {groupCards}
      <RoleEntries entries={roleEntries} />
    </td>
  )
}

// ---------------------------------------------------------------------------
// WeekGrid — main component
// ---------------------------------------------------------------------------
const WeekGrid = ({
  slots,
  isLoading,
  baseTimeslots = [],
  weekStart = '',
  isOperationalEnabled = false,
  onOpenOperationalAction,
  fitViewport = false,
  dayGrids = null,
  gridTransitionDate = '',
  internshipDays = [],
  emptyTitle,
  emptyDescription,
  perspective = 'class',
  showBuilding = false,
  roleEntries = [],
  rolesLoading = false,
  rolesError = false,
  onCreateLesson,
  createMode = false,
  weekOffers = EMPTY_WEEK_OFFERS,
  publishedUntil = null,
}) => {
  const [reasonKey, setReasonKey] = useState(null)
  const {
    slotMap,
    uniqueTimes,
    activeDays,
    endTimeMap,
    endTimeByDay,
    dayDateMap,
    versionByDay = {},
    rowEndTime = null,
  } = useMemo(
    () => buildWeekGridModel(slots, baseTimeslots, weekStart, dayGrids, roleEntries),
    [slots, baseTimeslots, weekStart, dayGrids, roleEntries],
  )
  const dayEndTimes = useMemo(() => {
    if (Array.isArray(dayGrids) && dayGrids.length > 0) return endTimeByDay ?? {}
    const map = {}
    baseTimeslots.forEach((timeslot) => {
      if (timeslot?.day_of_week == null) return
      const day = Number(timeslot.day_of_week)
      const start = normalizeTimeLabel(timeslot.start_time)
      const end = normalizeTimeLabel(timeslot.end_time)
      if (!Number.isInteger(day) || !start || !end) return
      map[day] ??= {}
      map[day][start] ??= end
    })
    return map
  }, [dayGrids, endTimeByDay, baseTimeslots])
  const roleMap = useMemo(() => {
    const map = {}
    roleEntries.forEach((entry) => {
      if (entry.day_of_week == null || !entry.start_time) return
      const key = `${Number(entry.day_of_week)}:${normalizeTimeLabel(entry.start_time)}`
      map[key] ??= []
      map[key].push(entry)
    })
    return map
  }, [roleEntries])

  const internshipSet = useMemo(() => new Set(internshipDays), [internshipDays])
  const offerMap = useMemo(() => buildOfferMap(weekOffers), [weekOffers])

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setReasonKey(null)
  }, [createMode, weekStart, weekOffers])

  const transitionInWeek = Boolean(
    gridTransitionDate
    && weekStart
    && gridTransitionDate >= weekStart
    && gridTransitionDate <= addDays(weekStart, 6)
  )

  if (isLoading) {
    return <StatePanel state="loading" title="A carregar o horário" />
  }

  // An empty week ahead still offers its hours to new lessons.
  const canCreateInWeek = Boolean(createMode && onCreateLesson && offerMap.size > 0)
  if (!slots.length && !roleEntries.length && !canCreateInWeek) {
    if (rolesLoading) {
      return <StatePanel state="loading" title="A carregar os cargos e reuniões" description="Estamos a confirmar os cargos e reuniões desta semana." />
    }
    if (rolesError) {
      return <StatePanel state="error" title="Não foi possível carregar os cargos e reuniões" description="Não foi possível confirmar a semana." />
    }
    const emptyCopy = perspective === 'room'
      ? { title: 'Sem aulas nesta sala', description: 'Escolha outra sala ou outra semana.' }
      : { title: 'Sem aulas nesta seleção', description: 'Escolha outra turma, professor ou semana para consultar o horário.' }
    return (
      <StatePanel
        state="empty"
        title={emptyTitle ?? emptyCopy.title}
        description={emptyDescription ?? emptyCopy.description}
      />
    )
  }

  const selectedOfferSlot = createMode && reasonKey ? offerMap.get(reasonKey) : null
  const selectedImpossibleOffers = selectedOfferSlot
    ? impossibleOffersOf(selectedOfferSlot.offers)
    : []

  const gridTable = (
    <section
      className="week-grid-scroll"
      tabIndex="0" // NOSONAR: a scrollable region must be keyboard focusable (WCAG 2.1.1)
      aria-label="Grelha semanal de horários. Use Shift e roda do rato para deslocar horizontalmente."
    >
      {transitionInWeek ? (
        <output className="week-grid__transition-notice d-block">
          Nova grelha em vigor a partir de {formatDate(gridTransitionDate)}
        </output>
      ) : null}
      <table
        className={`week-grid${fitViewport ? ' week-grid--fit-viewport' : ''}`}
        style={{
          '--week-grid-min-width': `${76 + activeDays.length * 132}px`,
          '--week-grid-row-count': Math.max(uniqueTimes.length, 1),
        }}
        aria-label="Grelha semanal de horários"
      >
        <thead>
          <tr>
            <th
              className="week-grid__time-header"
              scope="col"
            >
              Horário
            </th>
            {activeDays.map((d, dayIndex) => {
              const version = versionByDay[d]
              const previousVersionId = dayIndex > 0
                ? versionByDay[activeDays[dayIndex - 1]]?.versionId ?? null
                : null
              const showVersionBadge = Boolean(
                version?.effectiveDate
                && dayIndex > 0
                && version.versionId !== previousVersionId
                // Another building on this day is not a new grid.
                && version.effectiveDate > dayDateMap[activeDays[dayIndex - 1]]
              )
              const versionLabel = version?.effectiveDate
                ? `Nova grelha em vigor a partir de ${formatDate(version.effectiveDate)}`
                : ''
              const dayUnpublished = Boolean(
                publishedUntil
                && dayDateMap[d]
                && dayDateMap[d] > publishedUntil
              )
              return (
                <th
                  key={d}
                  className="week-grid__day-header"
                  scope="col"
                  aria-label={`${DAY_LABELS[d]} ${formatDateShort(dayDateMap[d])}`}
                >
                  <div>{DAY_LABELS[d]}</div>
                  <div className="fw-normal" style={{ fontSize: '0.72rem' }}>
                    {formatDateShort(dayDateMap[d])}
                  </div>
                  {showVersionBadge ? (
                    <span
                      className="badge text-bg-info week-grid__version-badge"
                      title={versionLabel}
                      aria-label={versionLabel}
                    >
                      Nova grelha
                    </span>
                  ) : null}
                  {internshipSet.has(dayDateMap[d]) ? (
                    <span
                      className="badge text-bg-warning week-grid__internship-badge"
                      title="Dia de estágio previsto para esta turma"
                    >
                      Estágio
                    </span>
                  ) : null}
                  {dayUnpublished ? (
                    <span
                      className="badge text-bg-secondary week-grid__unpublished-badge"
                      title={UNPUBLISHED_DAY_LABEL}
                    >
                      Por publicar
                    </span>
                  ) : null}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {uniqueTimes.map(time => {
            const rowEnd = rowEndTime ? rowEndTime[time] : endTimeMap[time]
            const timeAriaLabel = rowEndTime && rowEnd == null
              ? time
              : `${time} – ${rowEnd ?? ''}`
            return (
              <tr key={time}>
                <td
                  className="week-grid__time"
                  aria-label={timeAriaLabel}
                >
                  <span className="week-grid__time-start">{time}</span>
                  <span className="week-grid__time-end">{rowEnd ?? ''}</span>
                </td>
                {activeDays.map(dayIdx => {
                  const slotEntries = slotMap[`${dayIdx}:${time}`] ?? []
                  const date = dayDateMap[dayIdx] ?? ''
                  const dayUnpublished = Boolean(
                    publishedUntil
                    && date
                    && date > publishedUntil
                  )
                  const endTime = dayEndTimes[dayIdx]?.[time]
                  const offerSlot = createMode ? offerMap.get(`${date}:${time}`) : null
                  const possibleOffers = offerSlot ? offerSlot.offers.filter(hasPossibleOffer) : []
                  const impossibleOffers = offerSlot ? impossibleOffersOf(offerSlot.offers) : []
                  const createEndTime = offerSlot?.endTime || endTime
                  const slotKey = `${date}:${time}`
                  const canCreate = Boolean(
                    onCreateLesson
                    && createMode
                    && slotEntries.length === 0
                    && date
                    && createEndTime
                    && offerSlot
                    && !internshipSet.has(date)
                  )
                  let createSlot = null
                  if (canCreate && possibleOffers.length > 0) {
                    const subjects = subjectNamesOf(possibleOffers)
                    createSlot = {
                      kind: 'possible',
                      key: slotKey,
                      date,
                      startTime: offerSlot.startTime || time,
                      endTime: createEndTime,
                      subjects,
                      subjectLabel: subjectSummary(subjects),
                    }
                  } else if (canCreate && impossibleOffers.length > 0) {
                    createSlot = {
                      kind: 'impossible',
                      key: slotKey,
                      date,
                      startTime: offerSlot.startTime || time,
                      selected: reasonKey === slotKey,
                    }
                  }
                  return (
                    <SlotCell
                      key={`${dayIdx}:${time}`}
                      slotEntries={slotEntries}
                      roleEntries={roleMap[`${dayIdx}:${time}`] ?? []}
                      isOperationalEnabled={isOperationalEnabled}
                      onOpenOperationalAction={onOpenOperationalAction}
                      perspective={perspective}
                      showBuilding={showBuilding}
                      createSlot={createSlot}
                      onCreateLesson={onCreateLesson}
                      onSelectReason={(key) => setReasonKey((current) => (current === key ? null : key))}
                      unpublishedDay={dayUnpublished}
                    />
                  )
                })}
              </tr>
            )
          })}
        </tbody>
      </table>
    </section>
  )

  return (
    <>
      {gridTable}
      {selectedOfferSlot && selectedImpossibleOffers.length > 0 ? (
        <div className="week-grid__reason" role="status">
          <strong>
            {`${capitalize(formatWeekday(selectedOfferSlot.date))} ${dayNumber(selectedOfferSlot.date)}, ${selectedOfferSlot.startTime} não aceita aula.`}
          </strong>{' '}
          <span>{`${impossibleReasonsText(selectedImpossibleOffers)}.`}</span>
        </div>
      ) : null}
    </>
  )
}

export default WeekGrid
