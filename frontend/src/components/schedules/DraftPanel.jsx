import { useMemo, useState } from 'react'
import { CBadge, CButton, CSpinner } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilBan, cilCheckCircle, cilList, cilWarning } from '@coreui/icons'
import { useScheduleDiff } from '../../features/scheduling/data'
import { SCHEDULE_PRIORITY_CRITERIA } from '../../features/schoolConfig/schedulePriorities'
import { useShowMore } from '../../hooks/useShowMore'
import { formatDate, formatDateTime, formatDurationMinutes, formatTimeRange } from '../../utils/formatUtils'
import { SCHEDULE_RULE_CAUSE_LABELS } from '../../utils/terminology'
import FeedbackBanner from '../FeedbackBanner'
import ProgressiveDetails from '../ProgressiveDetails'

// The finish date is a measure of the proposal, not a school criterion, so it is listed here only.
const FINISH_DATE_ROW = { key: 'finish_early', title: 'Data da última aula' }
const PRIORITY_SUMMARY_ROWS = [FINISH_DATE_ROW, ...SCHEDULE_PRIORITY_CRITERIA]

const CHANGE_LABELS = {
  ADDED: 'Adicionado',
  MOVED: 'Movido',
  REMOVED: 'Removido',
  ROOM_CHANGED: 'Sala alterada',
}

const TRAVEL_BETWEEN_BUILDINGS_LABEL = 'Viagem entre edifícios'
const TEACHER_NO_MARKS_IN_BUILDING_LABEL = 'Professor sem disponibilidade marcada num edifício'

const WARNING_LABELS = {
  COMPLETION_AFTER_PREFERENCE:
    'Algumas turmas terminam depois da data preferencial. O aviso mantém-se enquanto a situação existir.',
  SEARCH_INTERRUPTED:
    'A pesquisa foi interrompida pelo limite de segurança. A proposta é válida, mas pode ser possível melhorá-la.',
  TRAVEL_BETWEEN_BUILDINGS:
    `${TRAVEL_BETWEEN_BUILDINGS_LABEL}: o tempo de viagem entre edifícios impediu colocar algumas aulas. Reveja a disponibilidade e os dias noutro edifício.`,
  TEACHER_NO_MARKS_IN_BUILDING:
    `${TEACHER_NO_MARKS_IN_BUILDING_LABEL}: peça ao professor que marque a disponibilidade nesse edifício.`,
}

const CLASS_HOURS_PLACE = 'em Configuração, «Horas das turmas»'
// What follows "… por colocar" for each rule cause; the others only state the fact.
const RULE_CAUSE_ADVICE = {
  CLASS_HOUR_LIMIT: `. Pode aumentar o máximo ${CLASS_HOURS_PLACE}.`,
  SHORT_DAY: ` para não ficar com um dia curto. Reveja os mínimos ${CLASS_HOURS_PLACE}.`,
  CLASS_LUNCH: `. Reveja os turnos de almoço ${CLASS_HOURS_PLACE}.`,
}
const EXCEPTION_LABELS = { SHORT_DAY: 'Dia curto', SWAP_GAP: 'Tempo livre aberto por uma troca de dia' }
const EXTRA_LESSON_REASON = 'as horas da disciplina já estão todas ocupadas. A aula mantém-se'

const pastLessonsWithoutCreditLabel = (count) => (count === 1
  ? 'Uma aula passada sem registo ficou no histórico e não conta horas.'
  : `${count} aulas passadas sem registo ficaram no histórico e não contam horas.`)

// The engine reports PAST_LESSON_WITHOUT_CREDIT once per lesson: show it once, with the count.
function warningLines(warnings) {
  const counts = new Map()
  for (const warning of warnings || []) counts.set(warning, (counts.get(warning) || 0) + 1)
  return [...counts].map(([warning, count]) => ({
    warning,
    text: warning === 'PAST_LESSON_WITHOUT_CREDIT'
      ? pastLessonsWithoutCreditLabel(count)
      : WARNING_LABELS[warning] || 'Existem avisos sobre esta proposta.',
  }))
}

const avoidableRoomChangesLabel = (count) => (count === 1 ? 'mudança de sala evitável' : 'mudanças de sala evitáveis')
const homeRoomMissesLabel = (count) => (count === 1 ? 'aula fora da sala da turma' : 'aulas fora da sala da turma')
const preferenceHoursFormatter = new Intl.NumberFormat('pt-PT', { maximumFractionDigits: 1 })

const STALE_TEXT =
  'Existem alterações mais recentes. Esta proposta já não pode ser aprovada. Gere uma nova proposta.'

function formatModuleList(items) {
  const labels = []
  const seen = new Set()
  for (const item of items) {
    const label = [item.subject_name, item.module_name ? `(${item.module_name})` : null]
      .filter(Boolean)
      .join(' ')
    if (!label || seen.has(label)) continue
    seen.add(label)
    labels.push(label)
  }
  return labels.join(', ')
}

function toPositiveClassId(value) {
  if (value == null || value === '') return null
  const id = Number(value)
  return Number.isInteger(id) && id > 0 ? id : null
}

function groupClassTimeCauses(unplacedModules) {
  const byClass = new Map()
  for (const item of unplacedModules) {
    if (item.cause_code !== 'INSUFFICIENT_CLASS_TIME') continue
    const classId = toPositiveClassId(item.class_id)
    if (classId == null) continue
    const existing = byClass.get(classId)
    if (existing) {
      existing.totalMinutes += Number(item.unplaced_minutes ?? 0)
      existing.items.push(item)
    } else {
      byClass.set(classId, {
        classId,
        className: item.class_name || `Turma ${classId}`,
        totalMinutes: Number(item.unplaced_minutes ?? 0),
        items: [item],
      })
    }
  }
  return [...byClass.values()]
}

function groupOtherCauses(unplacedModules) {
  const grouped = []
  const byJointKey = new Map()
  for (const [index, item] of unplacedModules.entries()) {
    if (item.cause_code === 'INSUFFICIENT_CLASS_TIME') continue
    const unitKey = item.teaching_unit_key
    if (unitKey) {
      const groupKey = `${unitKey}::${item.module_id ?? 'none'}::${item.cause_code ?? 'none'}`
      const existing = byJointKey.get(groupKey)
      if (existing) {
        if (item.class_name && !existing.classNames.includes(item.class_name)) {
          existing.classNames.push(item.class_name)
        }
        continue
      }
      const entry = {
        key: `${unitKey}-${item.module_id ?? 'none'}-${item.cause_code ?? 'none'}`,
        item,
        classNames: item.class_name ? [item.class_name] : [],
      }
      byJointKey.set(groupKey, entry)
      grouped.push(entry)
    } else {
      grouped.push({
        key: item.assignment_id != null && item.module_id != null
          ? `${item.assignment_id}-${item.module_id}-${item.class_id ?? index}-${item.cause_code ?? 'none'}`
          : `other-${index}`,
        item,
        classNames: item.class_name ? [item.class_name] : [],
      })
    }
  }
  return grouped
}

function otherCauseLine({ item, classNames }) {
  const duration = formatDurationMinutes(item.unplaced_minutes)
  const classLabel = classNames.length > 0 ? classNames.join(', ') : (item.class_name || 'indicada')
  const classPhrase = classNames.length > 1 ? `as turmas ${classLabel}` : `a turma ${classLabel}`
  if (item.cause_code === 'INSUFFICIENT_TEACHER_TIME') {
    return {
      text: `O professor ${item.teacher_name || 'atribuído'} não tem horas livres suficientes para ${classPhrase} (${duration} por colocar).`,
      showModuleSubtext: true,
    }
  }
  if (item.cause_code === 'JOINT_NO_COMMON_TIME') {
    return {
      text: classNames.length > 1
        ? `As turmas ${classLabel} não têm horas livres em comum para ${item.subject_name || 'a aula conjunta'} (${duration} por colocar).`
        : `A aula conjunta de ${item.subject_name || 'disciplina'} da turma ${classLabel} não tem horas livres em comum (${duration} por colocar).`,
      showModuleSubtext: true,
    }
  }
  if (item.cause_code === 'INSUFFICIENT_INTERSECTION') {
    return {
      text: `Não há horas livres em comum entre ${classPhrase} e o professor ${item.teacher_name || 'atribuído'} (${duration} por colocar).`,
      showModuleSubtext: true,
    }
  }
  if (item.cause_code === 'TEACHER_PRESENCE_RULES') {
    return {
      text: `As regras de presença do professor ${item.teacher_name || 'atribuído'} impedem colocar aulas para ${classPhrase} (${duration} por colocar).`,
      showModuleSubtext: true,
    }
  }
  if (item.cause_code === 'MODULE_WITHOUT_ACTIVE_TEACHER') {
    return {
      text: `O professor ${item.teacher_name || 'atribuído'} está inativo; as horas de ${classPhrase} ficam por colocar (${duration} por colocar).`,
      showModuleSubtext: true,
    }
  }
  if (item.cause_code === 'TRAVEL_BETWEEN_BUILDINGS') {
    return {
      text: `${TRAVEL_BETWEEN_BUILDINGS_LABEL}: o tempo de viagem impediu colocar ${duration} de ${classPhrase}. Reveja a disponibilidade e os dias noutro edifício.`,
      showModuleSubtext: true,
    }
  }
  if (item.cause_code === 'TEACHER_NO_MARKS_IN_BUILDING') {
    return {
      text: `${TEACHER_NO_MARKS_IN_BUILDING_LABEL}: ${classPhrase} tem ${duration} por colocar.`,
      showModuleSubtext: true,
    }
  }
  if (Object.hasOwn(SCHEDULE_RULE_CAUSE_LABELS, item.cause_code)) {
    const verb = classNames.length > 1 ? 'têm' : 'tem'
    return {
      text: `${SCHEDULE_RULE_CAUSE_LABELS[item.cause_code]}: ${classPhrase} ${verb} ${duration} por colocar${RULE_CAUSE_ADVICE[item.cause_code] ?? '.'}`,
      showModuleSubtext: true,
    }
  }
  return {
    text: `${classNames.length > 0 ? classLabel : 'Turma'}${item.subject_name ? ` · ${item.subject_name}` : ''}${item.module_name ? ` (${item.module_name})` : ''}: ${duration} por colocar.`,
    showModuleSubtext: false,
  }
}

export const DeadlineAuthorizationsList = ({
  authorizations = [],
  onRevokeAuthorization,
  isRevoking = false,
  allowRevoke = true,
  hasPendingProposal = false,
}) => {
  const validAuthorizations = Array.isArray(authorizations)
    ? authorizations.filter((item) => toPositiveClassId(item?.class_id) !== null)
    : []
  if (validAuthorizations.length === 0) return null
  return (
    <div className="border rounded p-3 mt-3" data-testid="deadline-authorizations-list">
      <div className="fw-semibold small mb-2">Turmas com autorização de mais dias</div>
      {hasPendingProposal && (
        <div className="small text-warning-emphasis mb-2">
          Retirar uma autorização invalida a proposta pendente atual.
        </div>
      )}
      <div className="d-flex flex-column gap-2">
        {validAuthorizations.map((item) => {
          const classId = toPositiveClassId(item.class_id)
          return (
            <div
              key={classId}
              className="d-flex justify-content-between align-items-center flex-wrap gap-2 small border-top pt-2"
            >
              <div>
                <strong>{item.class_name || `Turma ${classId}`}</strong>
                {' · '}
                Autorizado por {item.authorized_by_name || 'Direção'}
                {item.authorized_at ? ` em ${formatDateTime(item.authorized_at)}` : ''}
              </div>
              {allowRevoke && onRevokeAuthorization && (
                <CButton
                  color="danger"
                  variant="outline"
                  size="sm"
                  data-testid={`revoke-authorization-${classId}`}
                  disabled={isRevoking}
                  onClick={() => onRevokeAuthorization(classId)}
                >
                  Retirar autorização
                </CButton>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}

const PartialProposalSummary = ({
  unplacedTotalMinutes,
  incompleteClassIds,
  extraSchoolDaysByClass,
  unplacedModules,
  authorizedClassIds,
  onAuthorizeClasses,
  isAuthorizing,
  allowAuthorize,
}) => {
  const classTimeGroups = useMemo(() => groupClassTimeCauses(unplacedModules), [unplacedModules])
  const otherCauses = useMemo(() => groupOtherCauses(unplacedModules), [unplacedModules])
  const classTimeMore = useShowMore(classTimeGroups.length)
  const otherCausesMore = useShowMore(otherCauses.length)
  const affectedClassCount = incompleteClassIds.length > 0
    ? incompleteClassIds.length
    : new Set(unplacedModules.map((item) => toPositiveClassId(item.class_id)).filter(Boolean)).size
  const unauthorizedClassIds = classTimeGroups
    .map((group) => group.classId)
    .filter((classId) => !authorizedClassIds.has(classId))

  return (
    <div className="border rounded p-3 mb-3 bg-body-tertiary" data-testid="partial-proposal-summary">
      <div className="small mb-2">
        Ficaram <strong>{formatDurationMinutes(unplacedTotalMinutes)}</strong> por colocar
        {affectedClassCount > 0 ? (
          <> em <strong>{affectedClassCount}</strong> {affectedClassCount === 1 ? 'turma' : 'turmas'}</>
        ) : null}
        .
      </div>
      <div className="d-flex flex-column gap-2">
        {classTimeGroups.slice(0, classTimeMore.visibleCount).map((group) => {
          const extraDays = Number(extraSchoolDaysByClass[String(group.classId)] ?? 0)
          const extraDaysText = extraDays > 0
            ? ` (cerca de ${extraDays} ${extraDays === 1 ? 'dia letivo extra' : 'dias letivos extra'})`
            : ''
          const moduleText = formatModuleList(group.items)
          const isAuthorized = authorizedClassIds.has(group.classId)
          return (
            <div
              key={`class-${group.classId}`}
              className="d-flex justify-content-between align-items-start flex-wrap gap-2 small border-top pt-2"
            >
              <div>
                <div>
                  A turma <strong>{group.className}</strong> precisa de mais{' '}
                  <strong>{formatDurationMinutes(group.totalMinutes)}</strong>
                  {extraDaysText}.
                </div>
                {moduleText && <div className="text-muted">{moduleText}</div>}
              </div>
              {isAuthorized ? (
                <CBadge color="info">Mais dias autorizados</CBadge>
              ) : (
                allowAuthorize && onAuthorizeClasses && (
                  <CButton
                    color="primary"
                    variant="outline"
                    size="sm"
                    data-testid={`authorize-class-${group.classId}`}
                    disabled={isAuthorizing}
                    onClick={() => onAuthorizeClasses([group.classId])}
                  >
                    Autorizar mais dias
                  </CButton>
                )
              )}
            </div>
          )
        })}
        {classTimeMore.hasMore && (
          <CButton
            type="button"
            color="secondary"
            variant="outline"
            size="sm"
            className="align-self-start"
            aria-label="Mostrar mais turmas com horas por colocar"
            onClick={classTimeMore.showMore}
          >
            Mostrar mais
          </CButton>
        )}
        {otherCauses.slice(0, otherCausesMore.visibleCount).map((group) => {
          const { text, showModuleSubtext } = otherCauseLine(group)
          const moduleText = showModuleSubtext ? formatModuleList([group.item]) : ''
          return (
            <div
              key={group.key}
              className="small border-top pt-2"
            >
              <div>{text}</div>
              {group.item.cause_detail && <div className="text-muted">{group.item.cause_detail}</div>}
              {moduleText && <div className="text-muted">{moduleText}</div>}
            </div>
          )
        })}
        {otherCausesMore.hasMore && (
          <CButton
            type="button"
            color="secondary"
            variant="outline"
            size="sm"
            className="align-self-start"
            aria-label="Mostrar mais causas"
            onClick={otherCausesMore.showMore}
          >
            Mostrar mais
          </CButton>
        )}
      </div>
      {allowAuthorize && onAuthorizeClasses && unauthorizedClassIds.length >= 2 && (
        <div className="mt-3">
          <CButton
            color="secondary"
            variant="outline"
            size="sm"
            data-testid="authorize-all-missing-classes"
            disabled={isAuthorizing}
            onClick={() => onAuthorizeClasses(unauthorizedClassIds)}
          >
            Autorizar todas as turmas em falta
          </CButton>
        </div>
      )}
    </div>
  )
}

function changeSummary(diff) {
  const counts = diff?.counts || {}
  const rows = [
    ['added', 'Adicionado'],
    ['moved', 'Movido'],
    ['removed', 'Removido'],
    ['room_changed', 'Sala alterada'],
  ]
  return [...rows, ['group_changes', 'Aulas de grupo']]
    .filter(([key]) => Number(counts[key] || 0) > 0)
    .map(([key, label]) => `${label}: ${counts[key]}`)
}

const rowClassName = (row) => row.class_name || `Turma ${row.class_id}`
const rowSubjectName = (row) => row.subject_name || `Disciplina ${row.subject_id}`

/** Lesson rows of the diff; a group lesson is named by its group, not by class and subject. */
const lessonChanges = (diff) => [
  ...(diff?.physical || []).map((row) => ({
    ...row,
    key: `physical-${row.lesson_id}-${row.change_type}`,
    name: `${rowClassName(row)} · ${rowSubjectName(row)}`,
  })),
  ...(diff?.groups || []).map((row, index) => ({
    ...row,
    key: `group-${row.group_id}-${index}`,
    name: ['Aula de grupo', row.group_name].filter(Boolean).join(' '),
  })),
]

function publishedPlace(view) {
  if (!view) return ''
  const when = [formatDate(view.date), formatTimeRange(view.start, view.end)].filter(Boolean).join(' ')
  return [when, view.room_name, view.teacher_name].filter(Boolean).join(', ')
}

function publishedChangeText(row) {
  const className = row.class_name || (row.class_id ? `Turma ${row.class_id}` : '')
  const subject = row.group_name || row.subject_name || ''
  const title = [className, subject].filter(Boolean).join(', ')
  const before = publishedPlace(row.before) || '—'
  const after = row.change_type === 'GROUP_ON_CLOSED_DAY'
    ? 'Mantém-se marcada'
    : (row.after ? publishedPlace(row.after) : 'Retirada')
  const reason = row.reason_label ? ` ${row.reason_label}.` : ''
  return `${title ? `${title}. ` : ''}Antes: ${before}. Depois: ${after}.${reason}`
}

function deferredDebtText(row) {
  const className = row.class_name || `Turma ${row.class_id}`
  const subject = row.subject_name ? `, ${row.subject_name}` : ''
  return `${className}${subject}: ${formatDurationMinutes(row.minutes)}. ${row.message}`
}

function formatPriorityMeasure(key, value) {
  if (value == null) return '—'
  if (key === 'finish_early') return value
  if (key === 'teacher_gaps' || key === 'class_gaps'
    || key === 'teacher_preferences' || key === 'class_preferences') {
    return `${preferenceHoursFormatter.format(value / 60)} h`
  }
  if (key === 'subject_pace') {
    const days = preferenceHoursFormatter.format(value)
    return `${days} ${value === 1 ? 'dia' : 'dias'}`
  }
  if (key === 'subject_together') {
    return `${value} ${value === 1 ? 'separação' : 'separações'}`
  }
  return value
}

const exceptionHours = (minutes) => {
  if (minutes % 60 !== 0) return formatDurationMinutes(minutes)
  return minutes === 60 ? '1 hora' : `${minutes / 60} horas`
}

const longDay = new Intl.DateTimeFormat('pt-PT', { day: 'numeric', month: 'long' })

function exceptionText(row, classNames) {
  const className = classNames.get(row.class_id) ?? `Turma ${row.class_id}`
  if (row.kind === 'SHORT_BLOCK') {
    const hours = `${exceptionHours(row.minutes)} ${row.minutes === 60 ? 'seguida' : 'seguidas'}`
    const subject = row.subject_name ? ` de ${row.subject_name}` : ''
    return `${className}, ${longDay.format(new Date(`${row.day}T12:00:00`))}: ${hours}${subject}, menos do que o mínimo do bloco`
  }
  if (row.kind === 'EXTRA_LESSON') {
    const subject = row.subject_name ? ` de ${row.subject_name}` : ''
    return `${className}, ${longDay.format(new Date(`${row.day}T12:00:00`))}: ${exceptionHours(row.minutes)} a mais${subject}, ${EXTRA_LESSON_REASON}`
  }
  return [className, formatDate(row.day), `${EXCEPTION_LABELS[row.kind] ?? 'Exceção'}: ${exceptionHours(row.minutes)}`].join(' · ')
}

function shortfallText({ sentence, missing_minutes: minutes }) {
  const stop = sentence.endsWith('.') ? '' : '.'
  return `${sentence}${stop} ${minutes === 60 ? 'Falta' : 'Faltam'} ${exceptionHours(minutes)}.`
}

const DIFF_PAGE_SIZE = 50
const DIFF_MAX_ROWS = 1000

// Only mounted while the panel is open, so closing it releases the diff query.
function DraftDiff({ proposalId }) {
  const [visibleCount, setVisibleCount] = useState(DIFF_PAGE_SIZE)
  const { data: diff, isLoading, isError, refetch } = useScheduleDiff(proposalId, true, visibleCount)
  const isFirstGeneration = diff?.is_first_generation === true
  const summaries = useMemo(() => changeSummary(diff), [diff])
  const rows = useMemo(() => lessonChanges(diff), [diff])
  const totalChanges = diff?.total_changes ?? 0
  const hasMore = totalChanges > visibleCount && visibleCount < DIFF_MAX_ROWS
  const atCap = totalChanges > DIFF_MAX_ROWS && visibleCount >= DIFF_MAX_ROWS
  const showMore = () => setVisibleCount(count => Math.min(count + DIFF_PAGE_SIZE, DIFF_MAX_ROWS))

  if (isError) {
    return (
      <div className="mt-3">
        <FeedbackBanner
          tone="danger"
          action={<CButton type="button" color="link" className="p-0" onClick={() => refetch()}>Tentar novamente</CButton>}
        >
          Não foi possível carregar as alterações.
        </FeedbackBanner>
      </div>
    )
  }

  return (
    <div className="mt-3">
      {isLoading ? <CSpinner size="sm" /> : (
        <>
          <div className="d-flex flex-wrap gap-2 mb-2">
            {isFirstGeneration && (
              <CBadge color="light" textColor="dark">
                Primeiro horário completo
              </CBadge>
            )}
            {summaries.map(summary => (
              <CBadge color="light" textColor="dark" key={summary}>{summary}</CBadge>
            ))}
            {Number(diff?.counts?.modular_updates || 0) > 0 && (
              <CBadge color="light" textColor="dark">
                Previsão modular atualizada: {diff.counts.modular_updates}
              </CBadge>
            )}
          </div>
          <div className="d-flex flex-column gap-2">
            {rows.slice(0, visibleCount).map(row => (
              <div key={row.key} className="small border-top pt-2">
                <strong>{CHANGE_LABELS[row.change_type] || 'Alteração'}</strong>
                {' · '}{row.name}
                {row.before?.date && row.after?.date && row.before.date !== row.after.date
                  ? <span className="text-muted"> · {formatDate(row.before.date)} → {formatDate(row.after.date)}</span>
                  : null}
                {Array.isArray(row.joint_class_ids) && row.joint_class_ids.length > 0 && (
                  <CBadge color="info" className="ms-1">Conjunta</CBadge>
                )}
              </div>
            ))}
            {(diff?.modular || []).slice(0, 20).map(row => (
              <div key={`modular-${row.lesson_id}`} className="small border-top pt-2">
                <strong>Previsão modular</strong>
                {' · '}{rowClassName(row)} · {rowSubjectName(row)}
              </div>
            ))}
          </div>
          {hasMore && (
            <CButton
              type="button"
              color="secondary"
              variant="outline"
              size="sm"
              className="mt-3"
              aria-label="Mostrar mais alterações"
              onClick={showMore}
            >
              Mostrar mais
            </CButton>
          )}
          {atCap && (
            <div className="small text-muted mt-3">
              Só são mostradas as primeiras 1000 alterações.
            </div>
          )}
        </>
      )}
    </div>
  )
}

// A school year can bring hundreds of rows: closed by default and scrollable when open.
function ProposalList({ testId, title, rows, note, moreLabel }) {
  const { visibleCount, hasMore, showMore } = useShowMore(rows.length)
  if (rows.length === 0) return null
  return (
    <ProgressiveDetails
      className="context-details mb-3"
      data-testid={testId}
      summary={`${title} (${rows.length})`}
    >
      {note && <p className="small text-body-secondary mb-1">{note}</p>}
      <div className="overflow-auto" style={{ maxHeight: '16rem' }} role="region" aria-label={title} tabIndex={0}>
        <ul className="small mb-0">
          {rows.slice(0, visibleCount).map((row, index) => <li key={index}>{row}</li>)}
        </ul>
      </div>
      {hasMore && (
        <CButton
          type="button"
          color="secondary"
          variant="outline"
          size="sm"
          className="mt-3"
          aria-label={moreLabel}
          onClick={showMore}
        >
          Mostrar mais
        </CButton>
      )}
    </ProgressiveDetails>
  )
}

function OpenProposalList({ testId, title, rows, tone = 'warning', moreLabel }) {
  const { visibleCount, hasMore, showMore } = useShowMore(rows.length)
  if (rows.length === 0) return null
  return (
    <div className="mb-3" data-testid={testId}>
      <FeedbackBanner tone={tone}>
        <div className="fw-semibold mb-1">{`${title} (${rows.length})`}</div>
        <div className="overflow-auto" style={{ maxHeight: '16rem' }} role="region" aria-label={title} tabIndex={0}>
          <ul className="small mb-0">
            {rows.slice(0, visibleCount).map((row, index) => <li key={index}>{row}</li>)}
          </ul>
        </div>
        {hasMore && (
          <CButton
            type="button"
            color="secondary"
            variant="outline"
            size="sm"
            className="mt-2"
            aria-label={moreLabel}
            onClick={showMore}
          >
            Mostrar mais
          </CButton>
        )}
      </FeedbackBanner>
    </div>
  )
}

const DraftPanel = ({
  draft,
  onApprove,
  onReject,
  isApproving,
  isRejecting,
  allowApprove = true,
  allowReject = true,
  deadlineAuthorizations = [],
  onAuthorizeClasses,
  onRevokeAuthorization,
  isAuthorizing = false,
  isRevoking = false,
  allowAuthorize = true,
  classes = [],
}) => {
  const [showDiff, setShowDiff] = useState(false)
  const proposalId = draft.proposal_id
  const metrics = draft.metrics || {}
  const prioritySummary = metrics.priority_summary
  const quality = draft.quality_summary || {}
  const certifiedStages = Number(quality.certified_stages ?? 0)
  const totalStages = Number(quality.total_stages ?? 0)
  const isWorking = isApproving || isRejecting
  const stale = draft.is_stale || draft.status === 'STALE'
  const canApprove = allowApprove && draft.can_approve && !stale
  const unplacedTotalMinutes = Number(draft.unplaced_total_minutes ?? 0)
  const unplacedModules = useMemo(
    () => (Array.isArray(draft.unplaced_modules) ? draft.unplaced_modules : []),
    [draft.unplaced_modules],
  )
  const incompleteClassIds = Array.isArray(draft.incomplete_class_ids) ? draft.incomplete_class_ids : []
  const extraSchoolDaysByClass = draft.extra_school_days_by_class || {}
  const isPartial = draft.result_code === 'PARTIAL'
    || unplacedTotalMinutes > 0
    || unplacedModules.length > 0
  const authorizedClassIds = useMemo(
    () => new Set(
      (deadlineAuthorizations || [])
        .map((item) => toPositiveClassId(item?.class_id))
        .filter(Boolean),
    ),
    [deadlineAuthorizations],
  )
  const classNames = useMemo(() => new Map(classes.map((row) => [row.id, row.name])), [classes])
  const exceptionRows = useMemo(
    () => (draft.exceptions || []).map((row) => exceptionText(row, classNames)),
    [draft.exceptions, classNames],
  )
  const shortfallRows = useMemo(
    () => (draft.rule_shortfalls || []).map(shortfallText),
    [draft.rule_shortfalls],
  )
  const warningRows = useMemo(() => warningLines(draft.warnings), [draft.warnings])
  const approveLabel = isPartial
    ? (unplacedTotalMinutes > 0
        ? `Aprovar com ${formatDurationMinutes(unplacedTotalMinutes)} por colocar`
        : 'Aprovar horário parcial')
    : 'Aprovar'

  return (
    <section className="draft-panel mb-4" aria-label="Proposta pendente">
      <div className="d-flex justify-content-between align-items-start flex-wrap gap-3">
        <div className="flex-grow-1">
          <div className="fw-bold mb-2">
            <CIcon icon={cilWarning} className="me-2" />
            Proposta pendente
          </div>
          <div className="d-flex flex-wrap gap-2 mb-3">
            <CBadge color="primary">
              {draft.strategy === 'ADAPTIVE_RECOVERY' ? 'Atualização do horário' : 'Primeiro horário'}
            </CBadge>
            {!stale && (
              <CBadge color={isPartial ? 'warning' : 'primary'}>
                {isPartial ? 'Horário com horas por colocar' : 'Resultado completo'}
              </CBadge>
            )}
            {stale && <CBadge color="danger">Desatualizada</CBadge>}
          </div>

          {stale ? (
            <div className="small mb-3" data-testid="stale-proposal-warning">{STALE_TEXT}</div>
          ) : (
            <div className="d-flex flex-wrap gap-4 small mb-3">
              <span><strong>{metrics.changed_lessons ?? 0}</strong> aulas alteradas</span>
              <span><strong>{metrics.disruption_cost ?? 0}</strong> perturbação</span>
              <span>
                <strong>{metrics.excess_days ?? 0}</strong> dias depois da data preferencial
              </span>
              <span><strong>{metrics.margin_days ?? 0}</strong> dias de margem</span>
              {typeof metrics.avoidable_room_changes === 'number' && (
                <span><strong>{metrics.avoidable_room_changes}</strong> {avoidableRoomChangesLabel(metrics.avoidable_room_changes)}</span>
              )}
              {typeof metrics.home_room_misses === 'number' && (
                <span><strong>{metrics.home_room_misses}</strong> {homeRoomMissesLabel(metrics.home_room_misses)}</span>
              )}
              {typeof metrics.preference_cost_minutes === 'number' && (
                <span>
                  <strong>{preferenceHoursFormatter.format(metrics.preference_cost_minutes / 60)} h</strong> em blocos Adicionais
                </span>
              )}
            </div>
          )}

          {!stale && isPartial && (
            <PartialProposalSummary
              unplacedTotalMinutes={unplacedTotalMinutes}
              incompleteClassIds={incompleteClassIds}
              extraSchoolDaysByClass={extraSchoolDaysByClass}
              unplacedModules={unplacedModules}
              authorizedClassIds={authorizedClassIds}
              onAuthorizeClasses={onAuthorizeClasses}
              isAuthorizing={isAuthorizing}
              allowAuthorize={allowAuthorize}
            />
          )}

          {!stale && (
            <>
              <OpenProposalList
                testId="proposal-published-changes"
                title="Aulas publicadas que mudam"
                rows={(draft.published_changes || []).map(publishedChangeText)}
                tone="warning"
                moreLabel="Mostrar mais aulas publicadas que mudam"
              />
              <OpenProposalList
                testId="proposal-deferred-debt"
                title="Horas em dívida à espera"
                rows={(draft.deferred_published_debt || []).map(deferredDebtText)}
                tone="warning"
                moreLabel="Mostrar mais horas em dívida à espera"
              />
              <ProposalList
                testId="proposal-exceptions"
                title="Exceções"
                rows={exceptionRows}
                moreLabel="Mostrar mais exceções"
              />
              <ProposalList
                testId="proposal-rule-shortfalls"
                title="Regras não cumpridas"
                rows={shortfallRows}
                note="O horário é válido na mesma."
                moreLabel="Mostrar mais regras não cumpridas"
              />
            </>
          )}

          {prioritySummary?.proposal && (
            <ProgressiveDetails className="context-details mb-3" summary="Análise das prioridades">
              <div className="table-responsive mb-3" data-testid="priority-summary">
                <table className="table table-sm align-middle" aria-label="Resumo das prioridades do horário">
                  <thead>
                    <tr>
                      <th scope="col">Critério</th>
                      {prioritySummary.published && <th scope="col">Horário publicado</th>}
                      <th scope="col">Proposta</th>
                    </tr>
                  </thead>
                  <tbody>
                    {PRIORITY_SUMMARY_ROWS.map(({ key, title }) => (
                      <tr key={key}>
                        <th scope="row">{title}</th>
                        {prioritySummary.published && (
                          <td>{formatPriorityMeasure(key, prioritySummary.published[key])}</td>
                        )}
                        <td>{formatPriorityMeasure(key, prioritySummary.proposal[key])}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </ProgressiveDetails>
          )}

          {metrics.priorities_followed === false && (
            <div className="mb-3" data-testid="priority-fallback-warning">
              <FeedbackBanner tone="warning">
                Não foi possível seguir as prioridades definidas pela escola nesta proposta. Experimente baixar alguns critérios e gerar outra proposta.
              </FeedbackBanner>
            </div>
          )}

          {totalStages > 0 && (
            <div className="small text-muted mb-2" data-testid="quality-certification">
              {quality.claims_optimum
                ? 'Qualidade certificada dentro do âmbito calculado.'
                : `Qualidade certificada em ${certifiedStages} de ${totalStages} etapas.`}
            </div>
          )}

          {Number(metrics.excess_days || 0) > 0 && (
            <div className="mb-2" data-testid="deadline-excess-warning">
              <FeedbackBanner tone="danger">
                Algumas turmas terminam depois da data preferencial definida pela escola.
              </FeedbackBanner>
            </div>
          )}

          {warningRows.map(({ warning, text }) => (
            <div key={warning} className="small text-warning-emphasis mb-1">{text}</div>
          ))}

          <CButton
            color="secondary"
            variant="ghost"
            size="sm"
            className="px-0 mt-1"
            onClick={() => setShowDiff(value => !value)}
            data-tutorial-target="review-schedule-changes"
          >
            <CIcon icon={cilList} className="me-1" />
            {showDiff ? 'Ocultar alterações' : 'Ver alterações'}
          </CButton>

          {showDiff && <DraftDiff key={proposalId} proposalId={proposalId} />}
        </div>

        <div className="d-flex gap-2 ms-auto">
          {allowReject && <CButton
            color="danger"
            variant="outline"
            size="sm"
            disabled={isWorking}
            onClick={() => onReject(proposalId)}
          >
            {isRejecting ? <CSpinner size="sm" className="me-1" /> : <CIcon icon={cilBan} className="me-1" />}
            Rejeitar
          </CButton>}
          {allowApprove && <CButton
            color="success"
            size="sm"
            disabled={isWorking || !canApprove}
            onClick={() => onApprove(proposalId)}
            data-tutorial-target="approve-schedule"
          >
            {isApproving ? <CSpinner size="sm" className="me-1" /> : <CIcon icon={cilCheckCircle} className="me-1" />}
            {approveLabel}
          </CButton>}
        </div>
      </div>
      <DeadlineAuthorizationsList
        authorizations={deadlineAuthorizations}
        onRevokeAuthorization={onRevokeAuthorization}
        isRevoking={isRevoking}
        allowRevoke={allowAuthorize}
        hasPendingProposal={!stale}
      />
    </section>
  )
}

export default DraftPanel
