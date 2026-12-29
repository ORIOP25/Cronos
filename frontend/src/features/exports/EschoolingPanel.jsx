import { useState } from 'react'
import {
  CButton,
  CFormInput,
  CTable,
  CTableBody,
  CTableDataCell,
  CTableHead,
  CTableHeaderCell,
  CTableRow,
} from '@coreui/react'
import { toast } from 'react-hot-toast'
import FeedbackBanner from '../../components/FeedbackBanner'
import StatePanel from '../../components/StatePanel'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { formatDate, formatDateTime } from '../../utils/formatUtils'
import { eschoolingCodeTarget, useMarkEschoolingPassed, useSaveEschoolingCode } from './data'

const FALLBACK_NOTICE = 'O ficheiro fica disponível quando a escola entregar o modelo oficial.'
const ENTITY_TYPE_LABELS = {
  room: 'Sala',
  class: 'Turma',
  subject: 'Disciplina',
  teacher: 'Professor',
}

function countLabel(count, singular, plural) {
  return `${count} ${count === 1 ? singular : plural}`
}

function readyLabel(count) {
  return count === 1 ? '1 aula pronta' : `${count} aulas prontas`
}

function missingLabel(count) {
  return count === 1 ? '1 aula com código em falta' : `${count} aulas com código em falta`
}

function changedLabel(count) {
  return count === 1 ? '1 hora mudada' : `${count} horas mudadas`
}

function codeItemKey(item) {
  return [
    item.entity_type,
    item.entity_id ?? 'none',
    item.course_id ?? 'none',
    item.member_id ?? 'none',
    item.name,
  ].join(':')
}

function LessonDescription({ lesson }) {
  if (!lesson) return <span>—</span>
  return (
    <span className="eschooling-lesson">
      <span>{formatDate(lesson.school_date)}</span>
      <span>{lesson.start_time}</span>
      <span>{lesson.class_name}</span>
      <span>{lesson.subject_name}</span>
      <span>{lesson.teacher_name}</span>
      <span>{lesson.room_name || '—'}</span>
      {lesson.cancelled && <strong>Sem aula</strong>}
    </span>
  )
}

export default function EschoolingPanel({ data, dateFrom, dateTo, validationError }) {
  const markPassed = useMarkEschoolingPassed()
  const saveCodeMutation = useSaveEschoolingCode()
  const [drafts, setDrafts] = useState({})
  const [rowErrors, setRowErrors] = useState({})
  const [savingKey, setSavingKey] = useState(null)
  const [markError, setMarkError] = useState('')

  if (data?.enabled !== true) return null

  const missingCodes = data.missing_codes ?? []
  const manualItems = data.manual_items ?? []
  const changes = data.changes ?? []
  const rows = data.rows ?? []

  const updateDraft = (stateKey, value) => {
    setDrafts((previous) => ({ ...previous, [stateKey]: value }))
    setRowErrors((previous) => {
      if (!previous[stateKey]) return previous
      const next = { ...previous }
      delete next[stateKey]
      return next
    })
  }

  const saveCode = async (item, stateKey) => {
    const value = String(drafts[stateKey] ?? '').trim()
    if (!value) {
      setRowErrors((previous) => ({ ...previous, [stateKey]: 'Indique o código.' }))
      return
    }
    setRowErrors((previous) => {
      const next = { ...previous }
      delete next[stateKey]
      return next
    })
    setSavingKey(stateKey)
    try {
      await saveCodeMutation.mutateAsync({
        entity_type: item.entity_type,
        entity_id: item.entity_id,
        course_id: item.course_id,
        member_id: item.member_id,
        code: value,
      })
      setDrafts((previous) => ({ ...previous, [stateKey]: '' }))
      toast.success('Código guardado.')
    } catch (error) {
      setRowErrors((previous) => ({
        ...previous,
        [stateKey]: getApiErrorMessage(error, 'Não foi possível guardar o código.'),
      }))
    } finally {
      setSavingKey(null)
    }
  }

  const dateMismatch = Boolean(data.date_from !== dateFrom || data.date_to !== dateTo)
  const markDisabled = !data.can_mark_passed || markPassed.isPending || Boolean(validationError) || dateMismatch

  const handleMarkPassed = async () => {
    if (markDisabled) return
    setMarkError('')
    try {
      await markPassed.mutateAsync({ dateFrom, dateTo })
      toast.success('Marcado como passado.')
    } catch (error) {
      setMarkError(getApiErrorMessage(error, 'Não foi possível marcar como passado.'))
    }
  }

  return (
    <section className="exports-section" aria-labelledby="exports-eschooling-title">
      <h2 id="exports-eschooling-title" className="h5 exports-section__title">eSchooling</h2>
      <FeedbackBanner tone="info">{data.file_notice || FALLBACK_NOTICE}</FeedbackBanner>

      <p className="exports-summary">
        <span>{readyLabel(data.ready_count)}</span>
        <span>{missingLabel(data.missing_code_lessons)}</span>
        <span>{changedLabel(data.change_hours)}</span>
        {data.last_passed && (
          <span>
            {`Última passagem: ${formatDate(data.last_passed.date_from)} – ${formatDate(data.last_passed.date_to)} (${formatDateTime(data.last_passed.created_at)})`}
          </span>
        )}
      </p>

      <div className="exports-actions exports-eschooling-actions">
        <CButton
          color="primary"
          variant="outline"
          disabled={markDisabled}
          onClick={() => void handleMarkPassed()}
        >
          Marcar como passado
        </CButton>
      </div>
      <p className="exports-status" role="status" aria-live="polite">
        {markPassed.isPending ? 'A marcar como passado…' : '\u00A0'}
      </p>
      {markError && (
        <div className="exports-error">
          <FeedbackBanner tone="danger">{markError}</FeedbackBanner>
        </div>
      )}

      {missingCodes.length > 0 && (
        <div className="exports-eschooling-group">
          <h3 className="h6 exports-eschooling-subtitle">Códigos em falta</h3>
          <ul className="eschooling-codes">
            {missingCodes.map((item, index) => {
              const typeLabel = ENTITY_TYPE_LABELS[item.entity_type] ?? item.entity_type
              const stateKey = codeItemKey(item)
              const target = eschoolingCodeTarget(item)
              const inputId = `eschooling-code-${item.entity_type}-${item.entity_id ?? 'none'}-${item.course_id ?? 'none'}-${item.member_id ?? 'none'}-${index}`
              const helperId = `${inputId}-help`
              const errorId = `${inputId}-error`
              const error = rowErrors[stateKey]
              const describedBy = [
                item.entity_type === 'subject' ? helperId : null,
                error ? errorId : null,
              ].filter(Boolean).join(' ') || undefined

              return (
                <li key={stateKey} className="eschooling-code">
                  <div className="eschooling-code__info">
                    <span className="eschooling-code__type">{typeLabel}</span>
                    <strong className="eschooling-code__name">{item.name}</strong>
                    <span className="eschooling-code__meta">
                      {countLabel(item.affected_lessons, 'aula', 'aulas')}
                    </span>
                  </div>
                  {target ? (
                    <div className="eschooling-code__action">
                      <CFormInput
                        id={inputId}
                        aria-label={`Código de ${typeLabel} ${item.name}`}
                        aria-describedby={describedBy}
                        value={drafts[stateKey] ?? ''}
                        invalid={Boolean(error)}
                        disabled={savingKey !== null}
                        onChange={(event) => updateDraft(stateKey, event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter') {
                            event.preventDefault()
                            void saveCode(item, stateKey)
                          }
                        }}
                      />
                      <CButton
                        type="button"
                        color="primary"
                        variant="outline"
                        disabled={savingKey !== null}
                        onClick={() => void saveCode(item, stateKey)}
                      >
                        {savingKey === stateKey ? 'A guardar…' : 'Guardar'}
                      </CButton>
                      {item.entity_type === 'subject' && (
                        <p id={helperId} className="eschooling-code__help">
                          Vale para todas as turmas sem código próprio.
                        </p>
                      )}
                      {error && (
                        <p id={errorId} className="eschooling-code__error" role="alert">
                          {error}
                        </p>
                      )}
                    </div>
                  ) : (
                    <p className="eschooling-code__missing">
                      Sem registo associado para guardar código aqui.
                    </p>
                  )}
                </li>
              )
            })}
          </ul>
        </div>
      )}

      {manualItems.length > 0 && (
        <div className="exports-eschooling-group">
          <h3 className="h6 exports-eschooling-subtitle">Tratar à mão</h3>
          <div className="exports-table-scroll">
            <CTable small className="exports-table align-middle" aria-label="Tratar à mão">
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell scope="col">Situação</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Dia</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Hora</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Turmas</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Professor</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Sala</CTableHeaderCell>
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {manualItems.map((item, index) => (
                  <CTableRow key={`${item.school_date}-${item.start_time}-${item.reason}-${index}`}>
                    <CTableDataCell data-label="Situação">{item.label_pt}</CTableDataCell>
                    <CTableDataCell data-label="Dia" className="text-nowrap">{formatDate(item.school_date)}</CTableDataCell>
                    <CTableDataCell data-label="Hora" className="text-nowrap">
                      {item.start_time} – {item.end_time}
                    </CTableDataCell>
                    <CTableDataCell data-label="Turmas">{(item.class_names ?? []).join(', ') || '—'}</CTableDataCell>
                    <CTableDataCell data-label="Professor">{item.teacher_name || '—'}</CTableDataCell>
                    <CTableDataCell data-label="Sala">{item.room_name || '—'}</CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          </div>
        </div>
      )}

      {changes.length > 0 && (
        <div className="exports-eschooling-group">
          <h3 className="h6 exports-eschooling-subtitle">Mudanças desde a última passagem</h3>
          <div className="exports-table-scroll">
            <CTable small className="exports-table align-middle" aria-label="Mudanças desde a última passagem">
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell scope="col">Mudança</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Antes</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Depois</CTableHeaderCell>
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {changes.map((change, index) => (
                  <CTableRow key={`${change.change_type}-${index}`}>
                    <CTableDataCell data-label="Mudança" className="text-nowrap">{change.label_pt}</CTableDataCell>
                    <CTableDataCell data-label="Antes">
                      <LessonDescription lesson={change.before} />
                    </CTableDataCell>
                    <CTableDataCell data-label="Depois">
                      <LessonDescription lesson={change.after} />
                    </CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          </div>
        </div>
      )}

      {rows.length > 0 && (
        <div className="exports-eschooling-group">
          <h3 className="h6 exports-eschooling-subtitle">Aulas para passar à mão</h3>
          <div className="exports-table-scroll">
            <CTable small className="exports-table align-middle" aria-label="Aulas para passar à mão">
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell scope="col">Data</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Hora</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Duração</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Turma</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Disciplina</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Professor</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Sala</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Estado</CTableHeaderCell>
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {rows.map((row, index) => (
                  <CTableRow key={`${row.school_date}-${row.start_time}-${row.class_id}-${row.subject_id}-${row.teacher_id}-${row.room_id ?? 'none'}-${index}`}>
                    <CTableDataCell data-label="Data" className="text-nowrap">
                      {formatDate(row.school_date)}
                    </CTableDataCell>
                    <CTableDataCell data-label="Hora" className="text-nowrap">{row.start_time}</CTableDataCell>
                    <CTableDataCell data-label="Duração" className="text-nowrap">
                      {row.duration_minutes} min
                    </CTableDataCell>
                    <CTableDataCell data-label="Turma">
                      <span className="eschooling-table__main">{row.class_name}</span>
                      <span className="eschooling-table__code">{row.class_code}</span>
                    </CTableDataCell>
                    <CTableDataCell data-label="Disciplina">
                      <span className="eschooling-table__main">{row.subject_name}</span>
                      <span className="eschooling-table__code">{row.subject_code}</span>
                    </CTableDataCell>
                    <CTableDataCell data-label="Professor">
                      <span className="eschooling-table__main">{row.teacher_name}</span>
                      <span className="eschooling-table__code">{row.teacher_process_number}</span>
                    </CTableDataCell>
                    <CTableDataCell data-label="Sala">
                      <span className="eschooling-table__main">{row.room_name}</span>
                      <span className="eschooling-table__code">{row.room_code}</span>
                    </CTableDataCell>
                    <CTableDataCell data-label="Estado">{row.cancelled ? 'Sem aula' : 'Normal'}</CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          </div>
        </div>
      )}

      {rows.length === 0 && missingCodes.length === 0 && manualItems.length === 0 && (
        <StatePanel
          state="empty"
          compact
          title="Sem aulas neste período."
        />
      )}
    </section>
  )
}
