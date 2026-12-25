import { useEffect, useId, useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton, CCol, CFormCheck, CFormSelect, CRow, CSpinner } from '@coreui/react'
import { Link } from 'react-router-dom'
import CheckList from '../../components/CheckList'
import FeedbackBanner from '../../components/FeedbackBanner'
import { listState } from '../../components/listState'
import PortugueseDateInput from '../../components/PortugueseDateInput'
import { TimeField } from '../../components/TimeField'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { TXT } from '../../utils/terminology'
import { useRulePreview, useSaveRule } from './data'
import { getRuleErrorMessage } from './errors'
import {
  emptyForm,
  FIXED_TYPES,
  formForCopy,
  formFromRule,
  KIND_LABELS,
  KINDS_WITH_TIMES,
  lostTarget,
  needsPeopleConfirmation,
  ROOM_KINDS,
  ruleBody,
  validateForm,
  WEEKDAY_LABELS,
} from './ruleModel'
import LimitFields from './LimitFields'
import WeekValues from './WeekValues'

const PREVIEW_DELAY_MS = 400
const CLASS_SCOPES = [
  ['ALL', 'Todas as turmas'],
  ['ONLY', 'Só nestas turmas'],
  ['EXCEPT', 'Todas exceto estas'],
]
const WHEN_OPTIONS = [
  ['always', 'Sempre'],
  ['range', 'Entre duas datas'],
  ['weekdays', 'Em dias da semana'],
  ['dates', 'Em datas certas'],
  ['fortnight', 'De 15 em 15 dias'],
]

// A role margin, a block exception or a class order leaves no published lesson against it.
const KINDS_WITH_AFFECTED_LESSONS = new Set(['UNAVAILABLE', 'SWAP_DAY', 'NO_LESSONS', 'SUBJECT_WINDOW', 'TEACHER_HOURS', 'TEACHER_DAYS'])
// Changing any of these changes who the rule reaches, so it has to be confirmed again.
const PEOPLE_FIELDS = new Set([
  'teacherIds', 'classIds', 'classScope', 'subjectIds', 'courseIds', 'roomIds', 'moduleId', 'buildingIds',
])

/** Active records by name, plus those the edited rule already has, so editing keeps them. */
function options(list, rule, kind) {
  // Without the list nothing can be called archived.
  if (!list.data) return []
  const current = list.data
    .filter((record) => !record.is_archived && record.is_active !== false)
    .sort((left, right) => left.name.localeCompare(right.name, 'pt-PT'))
  const kept = (rule?.targets ?? [])
    .filter((target) => target.kind === kind && !current.some((record) => record.id === target.id))
    .map((target) => ({ id: target.id, name: `${target.name} (arquivado)` }))
  return [...current, ...kept]
}

function initialForm(rule, isCopy) {
  if (!rule) return emptyForm()
  return isCopy ? formForCopy(rule) : formFromRule(rule)
}

function useDebounced(value, delay) {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(timer)
  }, [value, delay])
  return debounced
}

function DateField({ label, value, onChange, disabled }) {
  const id = useId()
  return (
    <CCol sm={6} md={4}>
      <label htmlFor={id} className="form-label">{label}</label>
      <PortugueseDateInput id={id} value={value} disabled={disabled} onChange={onChange} />
    </CCol>
  )
}

function FieldError({ message }) {
  return message ? <p className="text-danger small mt-1 mb-0" role="alert">{message}</p> : null
}

// A teacher limit counts every published lesson of the weeks above it, not only the ones in excess.
const WEEKLY_LIMIT_KINDS = new Set(['TEACHER_HOURS', 'TEACHER_DAYS'])

function lessonsText(count, kind) {
  if (count === 0) return 'Nenhuma aula publicada fica contra esta regra.'
  const one = count === 1
  const lessons = one ? '1 aula publicada' : `${count} aulas publicadas`
  let effect = `${one ? 'fica' : 'ficam'} contra esta regra`
  if (WEEKLY_LIMIT_KINDS.has(kind)) effect = one ? 'está numa semana acima do limite' : 'estão em semanas acima do limite'
  return `${lessons} ${effect}. Nada muda até atualizar o horário.`
}

/** Only a missing answer or a server failure leaves the effect unknown; a refusal is final. */
function previewError(error) {
  const status = error.response?.status
  const message = getRuleErrorMessage(error, 'Não foi possível verificar o efeito da regra.')
  if (status && status < 500) return message
  return `Não foi possível verificar o efeito da regra. Pode guardar na mesma. ${message}`
}

function Preview({ body, settled, query }) {
  if (!body) return null
  let content
  if (!settled || query.isFetching) {
    content = <p className="small text-body-secondary mb-0">A verificar as aulas publicadas…</p>
  } else if (query.isError) {
    content = (
      <FeedbackBanner tone="warning">
        {previewError(query.error)}
      </FeedbackBanner>
    )
  } else if (query.data) {
    content = (
      <>
        <p className="fw-semibold mb-1">{query.data.sentence}</p>
        {KINDS_WITH_AFFECTED_LESSONS.has(body.kind) && (
          <p className="mb-0">{lessonsText(query.data.affected_lessons, body.kind)}</p>
        )}
        <WeekValues weeks={query.data.weeks} />
        {query.data.conflicts.length > 0 && (
          <div className="mt-2">
            <FeedbackBanner tone="warning">
              Estas regras não se conseguem cumprir ao mesmo tempo:
              <ul className="mb-0">
                {query.data.conflicts.map((conflict) => (
                  <li key={`${conflict.rule_id}-${conflict.other_rule_id}-${conflict.other_sentence}`}>
                    {`«${conflict.sentence}» e «${conflict.other_sentence}»`}
                  </li>
                ))}
              </ul>
            </FeedbackBanner>
          </div>
        )}
      </>
    )
  }
  return <section aria-label="Efeito da regra" aria-live="polite" className="border-top mt-3 pt-3">{content}</section>
}

/**
 * Creates, edits or copies one rule. `isCopy` opens `rule` as a new one. Only
 * the fields of the chosen type are asked for (F4-D23).
 */
export default function RuleForm({
  rule = null,
  isCopy = false,
  teachers = {},
  classes = {},
  subjects = {},
  courses = {},
  rooms = {},
  buildings = {},
  onSaved,
  onCancel,
}) {
  const id = useId()
  const editing = rule && !isCopy ? rule : null
  const [form, setForm] = useState(() => initialForm(rule, isCopy))
  const [submitted, setSubmitted] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [saveError, setSaveError] = useState('')
  const roomOrderFocus = useRef(null)
  const save = useSaveRule()
  const attemptScope = useAttemptScope()

  const mustConfirm = needsPeopleConfirmation(rule, isCopy)
  // A rule that lost its only teacher cannot be told from a class rule that lost a class.
  const incomplete = Boolean(rule) && lostTarget(rule)
  const unknownWho = incomplete && form.kind === 'UNAVAILABLE' && !rule.targets.some((target) => target.kind === 'teacher')
  const errors = validateForm(form, { datesRequired: isCopy && rule?.state === 'ENDED', unknownWho })
  const shown = submitted ? errors : {}
  const valid = Object.keys(errors).length === 0
  const body = valid ? ruleBody(form, editing?.status) : null
  const previewBody = body && (editing ? { ...body, rule_id: editing.id } : body)
  const serialized = previewBody ? JSON.stringify(previewBody) : ''
  const debounced = useDebounced(serialized, PREVIEW_DELAY_MS)
  const preview = useRulePreview(debounced ? JSON.parse(debounced) : null)
  useEffect(() => {
    if (!roomOrderFocus.current) return
    document.getElementById(`${id}-room-${roomOrderFocus.current}`)?.focus()
    roomOrderFocus.current = null
  }, [form.roomIds, id])

  const busy = save.isPending
  const set = (field) => (value) => {
    setSaveError('')
    if (PEOPLE_FIELDS.has(field)) setConfirmed(false)
    setForm((current) => {
      const next = { ...current, [field]: value }
      if (field === 'subjectIds') next.moduleId = ''
      if ((field === 'startTime' || field === 'endTime') && value) next.moduleId = ''
      return next
    })
  }
  const fromEvent = (field) => (event) => set(field)(event.target.value)
  // Switching type drops everything chosen for the other one.
  const restart = (changes) => {
    setSubmitted(false)
    setConfirmed(false)
    setSaveError('')
    setForm((current) => ({ ...emptyForm(), toConfirm: current.toConfirm, ...changes }))
  }

  const submit = async (event) => {
    event.preventDefault()
    setSubmitted(true)
    if (!body || busy || (mustConfirm && !confirmed)) return
    const attempt = attemptScope.capture()
    try {
      await save.mutateAsync({ id: editing?.id, body })
      if (!attemptScope.isCurrent(attempt)) return
      toast.success(editing ? 'Regra atualizada.' : 'Regra criada.')
      onSaved?.()
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      setSaveError(getRuleErrorMessage(error, 'Não foi possível guardar a regra.'))
    }
  }

  const changeWho = (who) => {
    setSubmitted(false)
    setConfirmed(false)
    setForm((current) => {
      // The classes left in an incomplete rule stay; excluded classes never become the subject.
      const classIds = incomplete && current.classScope !== 'EXCEPT' ? current.classIds : []
      const classScope = who === 'teacher' && classIds.length ? 'ONLY' : 'ALL'
      return { ...current, who, teacherIds: [], classIds, classScope }
    })
  }
  const list = (field, legend, records, kind) => (
    <CheckList legend={legend} list={records} items={options(records, editing, kind)} selected={form[field]} onChange={set(field)} disabled={busy} />
  )
  const moveRoom = (roomId, direction) => {
    const index = form.roomIds.indexOf(roomId)
    const target = index + direction
    if (index < 0 || target < 0 || target >= form.roomIds.length) return
    const next = [...form.roomIds]
    ;[next[index], next[target]] = [next[target], next[index]]
    if (target === 0) roomOrderFocus.current = `${roomId}-down`
    else if (target === next.length - 1) roomOrderFocus.current = `${roomId}-up`
    else roomOrderFocus.current = null
    set('roomIds')(next)
  }
  const roomName = (roomId) => options(rooms, editing, 'room').find((room) => room.id === roomId)?.name
    ?? rule?.targets?.find((target) => target.kind === 'room' && target.id === roomId)?.name
    ?? String(roomId)
  const selectedSubject = form.subjectIds.length === 1
    ? subjects.data?.find((subject) => subject.id === form.subjectIds[0])
    : null
  const storedModule = rule?.targets?.find((target) => target.kind === 'module' && String(target.id) === String(form.moduleId))
  const subjectModules = selectedSubject?.modules ?? []
  const moduleChoices = storedModule && !subjectModules.some((module) => module.id === storedModule.id)
    ? [storedModule, ...subjectModules]
    : subjectModules
  const showModule = form.kind === 'NO_LESSONS' && form.subjectIds.length === 1 && !form.startTime && !form.endTime
  const classScope = (
    <>
      <CRow className="mt-3">
        <CCol md={6}>
          <CFormSelect id={`${id}-scope`} label="Em que turmas" value={form.classScope} disabled={busy} onChange={fromEvent('classScope')}>
            {CLASS_SCOPES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </CFormSelect>
        </CCol>
      </CRow>
      {form.classScope !== 'ALL' && list('classIds', 'Turmas', classes, 'class')}
    </>
  )
  const singleSelect = (field, label, records, kind, placeholder) => listState(records) ?? (
    <CFormSelect
      id={`${id}-${kind}`}
      label={label}
      value={form[field][0] ?? ''}
      disabled={busy}
      onChange={(event) => set(field)(event.target.value ? [Number(event.target.value)] : [])}
    >
      <option value="">{placeholder}</option>
      {options(records, editing, kind).map((record) => <option key={record.id} value={record.id}>{record.name}</option>)}
    </CFormSelect>
  )
  const teacherSelect = (
    <CRow className="mt-3">
      <CCol md={6}>{singleSelect('teacherIds', 'Professor', teachers, 'teacher', 'Escolha o professor')}</CCol>
    </CRow>
  )
  // A place is another building of the school: with only one there is none to choose.
  const placeMissing = buildings.data && buildings.data.length < 2 && !form.buildingIds.length
  const fixedFields = (
    <CRow className="g-3 mt-0">
      <CCol md={6}>{singleSelect('classIds', 'Turma', classes, 'class', 'Escolha a turma')}</CCol>
      <CCol md={6}>{singleSelect('teacherIds', 'Professor', teachers, 'teacher', 'Escolha o professor')}</CCol>
      <CCol md={6}>{singleSelect('subjectIds', 'Disciplina (opcional)', subjects, 'subject', 'Qualquer disciplina do professor')}</CCol>
      {form.kind === 'OUTSIDE_ACTIVITY' && (
        <CCol md={6}>
          {placeMissing ? (
            <p className="small mb-0">
              Ainda não há um local para escolher. Crie-o com «Criar edifício» e dê-lhe pelo menos uma sala.{' '}
              {/* A new tab, so that what was typed in this form is not lost. */}
              <Link to="/config" target="_blank" rel="noopener">
                Abrir Configuração, «Grelha horária» (abre num novo separador)
              </Link>
            </p>
          ) : singleSelect('buildingIds', 'Local', buildings, 'building', 'Escolha o local')}
        </CCol>
      )}
    </CRow>
  )
  // A rule that has a building always shows it, so it can be seen and unticked.
  const hasBuildings = (buildings.data?.length ?? 0) >= 2 || form.buildingIds.length > 0
    || Boolean(rule?.targets.some((target) => target.kind === 'building'))
  const buildingList = (hasBuildings || buildings.isError) && list('buildingIds', 'Edifícios (nenhum marcado: todos)', buildings, 'building')
  // Only a building with its own grid has marks of its own to swap.
  const swapBuildings = options(buildings, editing, 'building')
    .filter((building) => building.has_own_grid !== false || form.buildingIds.includes(building.id))

  return (
    <form onSubmit={submit} noValidate>
      <CFormSelect
        id={`${id}-kind`}
        label="Tipo de regra"
        value={form.kind}
        disabled={busy || Boolean(editing)}
        onChange={(event) => restart({ kind: event.target.value })}
      >
        <option value="">Escolha o tipo</option>
        {Object.entries(KIND_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </CFormSelect>
      <FieldError message={shown.kind} />

      {isCopy && rule.status === 'OFF' && <p className="small text-body-secondary mt-2 mb-0">A cópia fica ativa.</p>}
      {mustConfirm && (
        <div className="mt-3">
          <FeedbackBanner tone="warning">
            {lostTarget(rule)
              ? `Esta regra perdeu um ou mais destinatários: «${rule.sentence}». Se só valia para uma turma, disciplina ou edifício, pode ter perdido esse limite. Reveja a quem se aplica antes de guardar.${rule.kind === 'FIXED_LESSON' ? ' Se a regra tinha um local, o local pode ter sido apagado; nesse caso, apague a regra e crie-a de novo.' : ''}`
              : `A cópia deixa de fora destinatários arquivados: «${rule.sentence}». Reveja a quem se aplica antes de guardar.`}
          </FeedbackBanner>
          <CFormCheck
            className="mt-2"
            id={`${id}-people`}
            label="Confirmo a quem se aplica"
            checked={confirmed}
            disabled={busy}
            onChange={(event) => setConfirmed(event.target.checked)}
          />
          <FieldError message={submitted && !confirmed ? 'Confirme a quem se aplica a regra.' : ''} />
        </div>
      )}

      {form.kind === 'UNAVAILABLE' && (
        <>
          <fieldset className="mt-3">
            <legend className="fs-6 fw-semibold mb-1">Quem</legend>
            {[['teacher', 'Professor'], ['class', 'Turma']].map(([value, label]) => (
              <CFormCheck
                inline
                type="radio"
                name={`${id}-who`}
                key={value}
                id={`${id}-who-${value}`}
                label={label}
                checked={form.who === value}
                disabled={busy}
                onChange={() => changeWho(value)}
              />
            ))}
          </fieldset>
          {form.who === 'teacher'
            ? <>{list('teacherIds', 'Professores', teachers, 'teacher')}{classScope}</>
            : list('classIds', 'Turmas', classes, 'class')}
          {buildingList}
        </>
      )}

      {form.kind === 'NO_LESSONS' && (
        <>
          {list('subjectIds', 'Disciplinas', subjects, 'subject')}
          {showModule && (
            <CRow className="g-3 mt-0">
              <CCol sm={6} md={4}>
                <CFormSelect
                  id={`${id}-module`}
                  label="Módulo"
                  value={form.moduleId}
                  disabled={busy}
                  onChange={fromEvent('moduleId')}
                >
                  <option value="">Todos os módulos</option>
                  {moduleChoices.map((module) => <option key={module.id} value={module.id}>{module.name}</option>)}
                </CFormSelect>
              </CCol>
            </CRow>
          )}
          {classScope}
          {list('teacherIds', 'Professores (nenhum marcado: todos)', teachers, 'teacher')}
          {buildingList}
        </>
      )}

      {form.kind === 'SUBJECT_WINDOW' && (
        <>
          {list('subjectIds', 'Disciplinas', subjects, 'subject')}
          {classScope}
          {buildingList}
        </>
      )}

      {form.kind === 'MAX_SIMULTANEOUS' && list('subjectIds', 'Disciplinas', subjects, 'subject')}

      {ROOM_KINDS.has(form.kind) && (
        <>
          {list('roomIds', 'Salas', rooms, 'room')}
          {form.kind === 'ROOM_PREFERRED' && form.roomIds.length > 0 && (
            <div className="mt-2">
              <p id={`${id}-room-order-title`} className="small fw-semibold mb-1">Ordem de preferência</p>
              <ol className="list-group mb-0" aria-labelledby={`${id}-room-order-title`}>
                {form.roomIds.map((roomId, index) => (
                  <li key={roomId} className="list-group-item d-flex align-items-center justify-content-between gap-2 px-0">
                    <span>{roomName(roomId)}</span>
                    <span className="d-flex gap-1">
                      <CButton
                        id={`${id}-room-${roomId}-up`}
                        type="button"
                        color="secondary"
                        variant="outline"
                        size="sm"
                        disabled={busy || index === 0}
                        aria-label={`Subir ${roomName(roomId)}`}
                        onClick={() => moveRoom(roomId, -1)}
                      >
                        Subir
                      </CButton>
                      <CButton
                        id={`${id}-room-${roomId}-down`}
                        type="button"
                        color="secondary"
                        variant="outline"
                        size="sm"
                        disabled={busy || index === form.roomIds.length - 1}
                        aria-label={`Descer ${roomName(roomId)}`}
                        onClick={() => moveRoom(roomId, 1)}
                      >
                        Descer
                      </CButton>
                    </span>
                  </li>
                ))}
              </ol>
            </div>
          )}
          {list('teacherIds', 'Professores', teachers, 'teacher')}
          {list('subjectIds', 'Disciplinas', subjects, 'subject')}
          {list('courseIds', 'Cursos', courses, 'course')}
          {classScope}
        </>
      )}

      {form.kind === 'ROOM_EXCEPTION' && (
        <>
          {list('teacherIds', 'Professores', teachers, 'teacher')}
          {list('subjectIds', 'Disciplinas', subjects, 'subject')}
          {classScope}
        </>
      )}

      {form.kind === 'SWAP_DAY' && (
        <>
          {list('teacherIds', 'Professores', teachers, 'teacher')}
          <CRow className="g-3 mt-0">
            {hasBuildings && (
              <CCol sm={6} md={4}>
                <CFormSelect
                  id={`${id}-building`}
                  label="Edifício"
                  value={form.buildingIds[0] ?? ''}
                  disabled={busy}
                  onChange={(event) => set('buildingIds')(event.target.value ? [Number(event.target.value)] : [])}
                >
                  <option value="">Todos</option>
                  {swapBuildings.map((building) => <option key={building.id} value={building.id}>{building.name}</option>)}
                </CFormSelect>
              </CCol>
            )}
            <DateField label="Dia a trocar" value={form.fromDate} disabled={busy} onChange={set('fromDate')} />
            <DateField label="Pelo dia" value={form.toDate} disabled={busy} onChange={set('toDate')} />
          </CRow>
        </>
      )}
      {form.kind === 'TEACHER_HOURS' && (
        <>
          {teacherSelect}
          {list('classIds', 'Turmas (nenhuma marcada: todas)', classes, 'class')}
        </>
      )}

      {form.kind === 'TEACHER_DAYS' && (
        <>
          {list('teacherIds', 'Professores', teachers, 'teacher')}
          {list('classIds', 'Turmas (nenhuma marcada: todas)', classes, 'class')}
        </>
      )}

      {form.kind === 'BALANCE_CLASSES' && (
        <>
          {teacherSelect}
          {list('classIds', 'Turmas (pelo menos duas)', classes, 'class')}
        </>
      )}

      {form.kind === 'PRIORITY_CLASSES' && (
        <>
          {list('teacherIds', 'Professores', teachers, 'teacher')}
          {list('classIds', 'Turmas que passam à frente', classes, 'class')}
        </>
      )}

      {form.kind === 'ROLE_MARGIN' && list('teacherIds', 'Professores', teachers, 'teacher')}

      {form.kind === 'BLOCK_EXCEPTION' && (
        <>
          {list('teacherIds', 'Professores (nenhum marcado: todos)', teachers, 'teacher')}
          {list('classIds', 'Turmas (nenhuma marcada: todas)', classes, 'class')}
          {list('subjectIds', 'Disciplinas (nenhuma marcada: todas)', subjects, 'subject')}
        </>
      )}
      {FIXED_TYPES.has(form.kind) && fixedFields}
      <FieldError message={shown.targets} />
      <LimitFields form={form} set={set} disabled={busy} />
      <FieldError message={shown.params} />

      {form.kind === 'SUBJECT_WINDOW' && (
        <>
          <CheckList
            legend="Dias da semana"
            items={WEEKDAY_LABELS.map((name, weekday) => ({ id: weekday, name }))}
            selected={form.weekdays}
            onChange={set('weekdays')}
            disabled={busy}
          />
          <CRow className="g-3 mt-0">
            <CCol sm={6} md={3}>
              <TimeField id={`${id}-start`} label="Hora de início" value={form.startTime} disabled={busy} onChange={set('startTime')} />
            </CCol>
            <CCol sm={6} md={3}>
              <TimeField id={`${id}-end`} label="Hora de fim" value={form.endTime} disabled={busy} onChange={set('endTime')} />
            </CCol>
          </CRow>
          <FieldError message={shown.time} />
          <CRow className="g-3 mt-0">
            <DateField label="Desde" value={form.startsOn} disabled={busy} onChange={set('startsOn')} />
            <DateField label="Até" value={form.endsOn} disabled={busy} onChange={set('endsOn')} />
          </CRow>
          <FieldError message={shown.when} />
        </>
      )}

      {form.kind && form.kind !== 'SWAP_DAY' && form.kind !== 'SUBJECT_WINDOW' && (
        <>
          <CRow className="g-3 mt-0">
            <CCol md={4}>
              <CFormSelect id={`${id}-when`} label="Quando" value={form.when} disabled={busy} onChange={fromEvent('when')}>
                {WHEN_OPTIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </CFormSelect>
            </CCol>
            {form.when === 'fortnight' && (
              <DateField label="Data de início da quinzena" value={form.anchor} disabled={busy} onChange={set('anchor')} />
            )}
          </CRow>
          {['range', 'weekdays', 'fortnight'].includes(form.when) && (
            <CRow className="g-3 mt-0">
              <DateField label="Desde" value={form.startsOn} disabled={busy} onChange={set('startsOn')} />
              <DateField label="Até" value={form.endsOn} disabled={busy} onChange={set('endsOn')} />
            </CRow>
          )}
          {['weekdays', 'fortnight'].includes(form.when) && (
            <CheckList
              legend="Dias da semana"
              items={WEEKDAY_LABELS.map((name, weekday) => ({ id: weekday, name }))}
              selected={form.weekdays}
              onChange={set('weekdays')}
              disabled={busy}
            />
          )}
          {form.when === 'dates' && (
            <>
              <CRow className="g-3 mt-0">
                {form.dates.map((value, index) => (
                  <DateField
                    // Rows are only appended, so the position identifies them.
                    key={index}
                    label={`Data ${index + 1}`}
                    value={value}
                    disabled={busy}
                    onChange={(next) => set('dates')(form.dates.map((date, position) => (position === index ? next : date)))}
                  />
                ))}
              </CRow>
              <CButton type="button" color="secondary" variant="outline" className="mt-2" disabled={busy} onClick={() => set('dates')([...form.dates, ''])}>
                Acrescentar data
              </CButton>
            </>
          )}
          <FieldError message={shown.when} />
          {KINDS_WITH_TIMES.has(form.kind) && (
            <>
            <CRow className="g-3 mt-0">
              <CCol sm={6} md={3}>
                <TimeField id={`${id}-start`} label="Hora de início" value={form.startTime} disabled={busy} onChange={set('startTime')} />
              </CCol>
              <CCol sm={6} md={3}>
                <TimeField id={`${id}-end`} label="Hora de fim" value={form.endTime} disabled={busy} onChange={set('endTime')} />
              </CCol>
            </CRow>
            {!FIXED_TYPES.has(form.kind) && <p className="small text-body-secondary mb-0">Sem horas, a regra vale o dia todo.</p>}
            <FieldError message={shown.time} />
            </>
          )}
        </>
      )}
      {form.kind === 'SWAP_DAY' && <FieldError message={shown.when} />}

      {form.kind && (
        <CFormCheck
          className="mt-3"
          id={`${id}-confirm`}
          label="Por confirmar (não se aplica até ser confirmada)"
          checked={form.toConfirm}
          disabled={busy}
          onChange={(event) => set('toConfirm')(event.target.checked)}
        />
      )}

      <Preview body={previewBody} settled={serialized === debounced} query={preview} />
      {saveError && <div className="mt-3"><FeedbackBanner tone="danger">{saveError}</FeedbackBanner></div>}

      <div className="d-flex flex-wrap justify-content-end gap-2 mt-3">
        <CButton type="button" color="secondary" variant="outline" onClick={onCancel} disabled={busy}>{TXT.CANCEL}</CButton>
        <CButton type="submit" color="primary" disabled={busy}>
          {busy && <CSpinner size="sm" className="me-1" />}
          {editing ? 'Guardar alterações' : 'Criar regra'}
        </CButton>
      </div>
    </form>
  )
}
