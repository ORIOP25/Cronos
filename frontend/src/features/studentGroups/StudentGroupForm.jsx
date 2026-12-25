import { useEffect, useId, useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CButton, CCol, CFormInput, CFormSelect, CFormSwitch, CRow, CSpinner } from '@coreui/react'
import CheckList from '../../components/CheckList'
import FeedbackBanner from '../../components/FeedbackBanner'
import { listState } from '../../components/listState'
import PortugueseDateInput from '../../components/PortugueseDateInput'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { getApiErrorCode, getStudentGroupErrorMessage, joinNames } from '../../utils/apiErrors'
import { TXT } from '../../utils/terminology'
import { useSaveGroup } from './data'
import { emptyForm, followUpForm, formFromGroup, groupBody, studentTotal, validateForm } from './groupModel'

export const UNCHANGED_UNTIL_UPDATE = 'As aulas publicadas não mudam até atualizar o horário.'

// Where each refusal of the server belongs; the impossible group has its own panel.
const ERROR_FIELDS = {
  group_name_exists: 'name',
  group_room_too_small: 'roomId',
  group_too_many_students: 'classes',
  group_subject_missing: 'classes',
}

/** Active records by name, plus the ones the edited group already has. */
function options(list, kept = []) {
  if (!list.data) return []
  const current = list.data
    .filter((record) => !record.is_archived && record.is_active !== false)
    .sort((left, right) => left.name.localeCompare(right.name, 'pt-PT'))
  const archived = kept
    .filter((item) => item && !current.some((record) => record.id === item.id))
    .map((item) => ({ ...item, name: `${item.name} (arquivado)` }))
  return [...current, ...archived]
}

function FieldError({ id, message }) {
  return message ? <p id={id} className="text-danger small mt-1 mb-0" role="alert">{message}</p> : null
}

function ImpossibleGroup({ teachers, form, groupTeacherId, disabled, onUnlink, onMove }) {
  const titleId = useId()
  const panel = useRef(null)
  useEffect(() => panel.current?.focus(), [teachers])
  const classes = [...new Map(teachers.flatMap((teacher) => teacher.classes).map((item) => [item.id, item])).values()]
  // Another group cannot help with a class the teacher of this group teaches.
  const taughtByGroupTeacher = new Set(teachers
    .filter((teacher) => teacher.id === groupTeacherId)
    .flatMap((teacher) => teacher.classes.map((item) => item.id)))
  const linked = new Set(form.classes.filter((row) => row.linked).map((row) => row.classId))
  return (
    <div ref={panel} tabIndex={-1} role="alert" aria-labelledby={titleId} className="alert alert-danger mt-3">
      <p id={titleId} className="fw-semibold mb-1">Grupo impossível</p>
      <ul className="mb-2">
        {teachers.map((teacher) => {
          const names = joinNames(teacher.classes.map((item) => item.name))
          return (
            <li key={teacher.id}>
              {teacher.id === groupTeacherId
                ? `${teacher.name} é o professor deste grupo e dá a disciplina a ${names} à mesma hora.`
                : `${teacher.name} teria de estar ao mesmo tempo em ${names}.`}
            </li>
          )
        })}
      </ul>
      <p className="small mb-2">
        «Tirar da ligação»: a turma fica sem aulas enquanto o grupo tem a sua. «Criar outro grupo»: a turma sai
        deste grupo e, depois de guardar, abre um grupo novo com o mesmo professor, sala, disciplina e tempo.
        Depois de escolher, guarde outra vez.
      </p>
      {classes.map((item) => (
        <div key={item.id} className="d-flex flex-wrap gap-2 mt-2">
          {linked.has(item.id) ? (
            <>
              <CButton type="button" color="secondary" variant="outline" size="sm" disabled={disabled} onClick={() => onUnlink(item.id)}>
                Tirar da ligação: {item.name}
              </CButton>
              {!taughtByGroupTeacher.has(item.id) && form.classes.length > 1 && (
                <CButton type="button" color="secondary" variant="outline" size="sm" disabled={disabled} onClick={() => onMove(item.id)}>
                  Criar outro grupo: {item.name}
                </CButton>
              )}
            </>
          ) : <span className="small">{item.name}: já não está ligada a este grupo.</span>}
        </div>
      ))}
    </div>
  )
}

/**
 * Creates or edits one student group. `initial` presets a new one. `onSaved`
 * receives the form of a further group when classes were set aside, else null.
 */
export default function StudentGroupForm({ group = null, initial = null, teachers, rooms, subjects, classes, onSaved, onCancel }) {
  const id = useId()
  const formRef = useRef(null)
  const [form, setForm] = useState(() => (group ? formFromGroup(group) : initial ?? emptyForm()))
  const [submitted, setSubmitted] = useState(0)
  const [failure, setFailure] = useState(null)
  const [aside, setAside] = useState([])
  const save = useSaveGroup()
  const attemptScope = useAttemptScope()
  const busy = save.isPending

  const code = failure && getApiErrorCode(failure)
  const impossible = code === 'group_impossible' ? failure.response.data.detail.context.teachers : null
  const serverField = ERROR_FIELDS[code]
  const errors = submitted ? validateForm(form) : {}
  if (serverField) errors[serverField] = getStudentGroupErrorMessage(failure)

  // After a refusal, take the user to the first field to correct.
  useEffect(() => {
    formRef.current?.querySelector('[aria-invalid="true"]')?.focus()
  }, [submitted, serverField])

  const set = (field) => (value) => {
    // The impossible group stays on screen while the user picks a way out.
    if (!impossible || field === 'teacherId' || field === 'subjectId') setFailure(null)
    setForm((current) => ({ ...current, [field]: value }))
  }
  const fromEvent = (field) => (event) => set(field)(event.target.value)
  const invalid = (field) => (errors[field]
    ? { 'aria-invalid': true, 'aria-describedby': `${id}-${field}-error` }
    : {})
  const error = (field) => <FieldError id={`${id}-${field}-error`} message={errors[field]} />

  const setClass = (classId, changes) => set('classes')(
    form.classes.map((row) => (row.classId === classId ? { ...row, ...changes } : row)),
  )
  const chooseClasses = (ids) => set('classes')(ids.map((classId) => (
    form.classes.find((row) => row.classId === classId) ?? { classId, count: '', linked: true }
  )))
  const moveClass = (classId) => {
    setAside((current) => [...current.filter((row) => row.classId !== classId), form.classes.find((row) => row.classId === classId)])
    set('classes')(form.classes.filter((row) => row.classId !== classId))
  }

  const classOptions = options(classes, group?.classes)
  const className = (classId) => classOptions.find((item) => item.id === classId)?.name ?? String(classId)
  // A class chosen again stays in this group.
  const moved = aside.filter((row) => !form.classes.some((item) => item.classId === row.classId))
  const roomOptions = options(rooms, [group?.room])
  const room = roomOptions.find((item) => String(item.id) === form.roomId)
  const total = studentTotal(form)

  const submit = async (event) => {
    event.preventDefault()
    setFailure(null)
    setSubmitted((count) => count + 1)
    if (busy || Object.keys(validateForm(form)).length) return
    const attempt = attemptScope.capture()
    try {
      await save.mutateAsync({ id: group?.id, body: groupBody(form) })
      if (!attemptScope.isCurrent(attempt)) return
      toast.success(`${group ? 'Grupo atualizado.' : 'Grupo criado.'} ${UNCHANGED_UNTIL_UPDATE}`)
      onSaved(moved.length ? followUpForm(form, moved) : null)
    } catch (saveError) {
      if (attemptScope.isCurrent(attempt)) setFailure(saveError)
    }
  }

  const select = (field, label, list, items, placeholder, text = (item) => item.name) => (
    listState(list) ?? (
      <>
        <CFormSelect id={`${id}-${field}`} label={label} value={form[field]} disabled={busy} onChange={fromEvent(field)} {...invalid(field)}>
          <option value="">{placeholder}</option>
          {items.map((item) => <option key={item.id} value={item.id}>{text(item)}</option>)}
        </CFormSelect>
        {error(field)}
      </>
    )
  )
  const timeInput = (field, label, max, step) => (
    <CCol xs={6} md={3}>
      <CFormInput
        id={`${id}-${field}`} type="number" min={0} max={max} step={step} label={label}
        value={form[field]} disabled={busy} onChange={fromEvent(field)} {...invalid('time')}
      />
    </CCol>
  )
  const dateInput = (field, label) => (
    <CCol sm={6}>
      <label htmlFor={`${id}-${field}`} className="form-label">{label}</label>
      <PortugueseDateInput id={`${id}-${field}`} value={form[field]} disabled={busy} onChange={set(field)} {...invalid(field)} />
      {error(field)}
    </CCol>
  )

  return (
    <form ref={formRef} onSubmit={submit} noValidate>
      <CRow className="g-3">
        <CCol xs={12}>
          <CFormInput id={`${id}-name`} label="Nome do grupo" maxLength={120} value={form.name} disabled={busy} onChange={fromEvent('name')} {...invalid('name')} />
          {error('name')}
        </CCol>
        <CCol md={6}>{select('teacherId', 'Professor', teachers, options(teachers, [group?.teacher]), 'Escolha o professor')}</CCol>
        <CCol md={6}>
          {select('roomId', 'Sala', rooms, roomOptions, 'Escolha a sala', (item) => (
            item.capacity ? `${item.name} (${item.capacity} lugares)` : item.name
          ))}
        </CCol>
        <CCol md={6}>{select('subjectId', 'Disciplina ligada', subjects, options(subjects, [group?.subject]), 'Sem ligação')}</CCol>
        <CCol md={6}>
          <CFormSelect id={`${id}-per-day`} label="Aulas por dia" value={form.lessonsPerDay} disabled={busy} onChange={fromEvent('lessonsPerDay')}>
            <option value="1">1 aula</option>
            <option value="2">2 aulas seguidas</option>
          </CFormSelect>
        </CCol>
      </CRow>

      <fieldset className="mt-3">
        <legend className="fs-6 fw-semibold mb-1">Tempo por semana</legend>
        <CRow className="g-3">
          {timeInput('hours', 'Horas por semana', 40, 1)}
          {timeInput('minutes', 'Minutos', 55, 5)}
        </CRow>
        {error('time')}
      </fieldset>

      <CRow className="g-3 mt-0">
        {dateInput('startsOn', 'Início (opcional)')}
        {dateInput('endsOn', 'Fim (opcional)')}
      </CRow>

      <div tabIndex={-1} {...invalid('classes')}>
        <CheckList
          legend="Turmas"
          list={classes}
          items={classOptions}
          selected={form.classes.map((row) => row.classId)}
          onChange={chooseClasses}
          disabled={busy}
        />
        {error('classes')}
      </div>
      {form.subjectId && (
        <p className="small text-body-secondary mt-2 mb-0">
          Uma turma fora da ligação não tem aulas enquanto o grupo tem a sua.
        </p>
      )}
      {form.classes.map((row) => {
        const name = className(row.classId)
        const countError = errors.counts?.[row.classId]
        const errorId = `${id}-count-${row.classId}-error`
        return (
          <CRow key={row.classId} className="g-3 mt-0 align-items-end">
            <CCol sm={4}>
              <CFormInput
                id={`${id}-count-${row.classId}`} type="number" min={1} max={100} label={`Alunos de ${name}`}
                value={row.count} disabled={busy} onChange={(event) => setClass(row.classId, { count: event.target.value })}
                {...(countError ? { 'aria-invalid': true, 'aria-describedby': errorId } : {})}
              />
              <FieldError id={errorId} message={countError} />
            </CCol>
            {form.subjectId && (
              <CCol sm={8}>
                <CFormSwitch
                  id={`${id}-linked-${row.classId}`} label={`${name} tem a disciplina à mesma hora`}
                  checked={row.linked} disabled={busy} onChange={(event) => setClass(row.classId, { linked: event.target.checked })}
                />
              </CCol>
            )}
          </CRow>
        )
      })}
      {form.classes.length > 0 && (
        <p className={`small mt-2 mb-0 ${room?.capacity < total ? 'text-danger' : 'text-body-secondary'}`} aria-live="polite">
          {`${total} ${total === 1 ? 'aluno' : 'alunos'} no grupo.`}
          {room?.capacity ? ` A sala tem ${room.capacity} lugares.` : ''}
        </p>
      )}

      {moved.length > 0 && (
        <p className="small mt-3 mb-0" role="status">
          {`Depois de guardar, abre-se outro grupo com: ${joinNames(moved.map((row) => className(row.classId)))}.`}
        </p>
      )}
      {impossible && (
        <ImpossibleGroup
          teachers={impossible}
          form={form}
          groupTeacherId={Number(form.teacherId)}
          disabled={busy}
          onUnlink={(classId) => setClass(classId, { linked: false })}
          onMove={moveClass}
        />
      )}
      {failure && !impossible && !serverField && (
        <div className="mt-3">
          <FeedbackBanner tone="danger">{getStudentGroupErrorMessage(failure, 'Não foi possível guardar o grupo.')}</FeedbackBanner>
        </div>
      )}

      <div className="d-flex flex-wrap justify-content-end gap-2 mt-3">
        <CButton type="button" color="secondary" variant="outline" onClick={onCancel} disabled={busy}>{TXT.CANCEL}</CButton>
        <CButton type="submit" color="primary" disabled={busy}>
          {busy && <CSpinner size="sm" className="me-1" />}
          {group ? 'Guardar alterações' : 'Criar grupo'}
        </CButton>
      </div>
    </form>
  )
}
