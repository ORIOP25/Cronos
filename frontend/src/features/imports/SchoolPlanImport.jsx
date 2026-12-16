import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import { CAlert, CBadge, CButton, CFormInput, CFormSelect, CSpinner } from '@coreui/react'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { useCommitSchoolWorkbook, useValidateSchoolWorkbook } from './data'

const CHANGE_LABELS = Object.freeze({
  teacher_added: 'Professores novos',
  teacher_updated: 'Professores atualizados',
  teacher_archived: 'Professores desativados',
  subject_added: 'Disciplinas novas',
  class_added: 'Turmas novas',
  class_subject_added: 'Disciplinas novas em turmas',
  class_subject_removed: 'Disciplinas retiradas de turmas',
  module_added: 'Módulos novos',
  module_removed: 'Módulos retirados',
  hours_changed: 'Horas alteradas',
  teacher_changed: 'Professores trocados',
  order_changed: 'Ordens alteradas',
  joint_added: 'Aulas conjuntas novas',
  joint_changed: 'Aulas conjuntas alteradas',
  code_changed: 'Códigos alterados',
})

const EMPTY_ANSWERS = { classSizes: {}, jointPartners: {} }

function answersBody(answers) {
  return {
    class_sizes: Object.entries(answers.classSizes)
      .filter(([, size]) => Number(size) > 0)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([class_code, size]) => ({ class_code, size: Number(size) })),
    joint_partners: Object.entries(answers.jointPartners)
      .filter(([, partner_code]) => partner_code)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([class_code, partner_code]) => ({ class_code, partner_code })),
  }
}

function formatIssue(issue) {
  const parts = []
  if (issue.resource) parts.push(`Folha ${issue.resource}`)
  if (issue.line) parts.push(`linha ${issue.line}`)
  if (issue.field) parts.push(`célula ${issue.field}`)
  return parts.length ? `${parts.join(', ')}: ${issue.message}` : issue.message
}

function describeChange(change) {
  const what = [change.class_code, change.subject, change.module_name || change.module_code, change.teacher]
    .filter(Boolean).join(' · ')
  const move = change.before || change.after ? ` (${change.before ?? '—'} → ${change.after ?? '—'})` : ''
  return `${CHANGE_LABELS[change.kind] ?? change.kind}: ${what}${move}`
}

function hasChanges(changeCounts) {
  return Object.values(changeCounts || {}).some((count) => count > 0)
}

function ChangeBadges({ counts }) {
  return (
    <div className="d-flex flex-wrap gap-2 mb-3">
      {Object.entries(counts).filter(([, count]) => count > 0).map(([kind, count]) => (
        <CBadge color="info" key={kind}>{CHANGE_LABELS[kind] ?? kind}: {count}</CBadge>
      ))}
    </div>
  )
}

function IssueList({ issues }) {
  return (
    <ul className="mb-0 mt-2">
      {issues.map((issue, index) => (
        <li key={`${issue.code}-${issue.resource}-${issue.line}-${index}`}>
          {formatIssue(issue)}
          {issue.code === 'school_year_required' && <> <Link to="/config">Configurar o ano letivo</Link></>}
        </li>
      ))}
    </ul>
  )
}

function Recognised({ counts }) {
  const items = [
    `Professores: ${counts.teachers ?? 0} (${counts.active_teachers ?? 0} ativos)`,
    `Turmas: ${counts.classes ?? 0}`,
    `Módulos das turmas: ${counts.class_modules ?? 0}`,
    `Pares de aulas conjuntas: ${counts.joint_pairs ?? 0}`,
    `Horas dos professores: ${Math.round((counts.teacher_minutes ?? 0) / 60)}`,
    `Horas das turmas: ${Math.round((counts.class_minutes ?? 0) / 60)}`,
  ]
  return (
    <div className="d-flex flex-wrap gap-2 mb-3" role="list" aria-label="O que foi reconhecido">
      {items.map((text) => <CBadge color="secondary" role="listitem" key={text}>{text}</CBadge>)}
    </div>
  )
}

function NewClassesTable({ classes, sizes, onSize }) {
  return (
    <div className="table-responsive mt-3">
      <table className="table table-sm mb-0">
        <caption className="small text-muted">Turmas novas</caption>
        <thead>
          <tr>
            <th scope="col">Turma</th>
            <th scope="col">Curso</th>
            <th scope="col">Módulos</th>
            <th scope="col">Alunos</th>
          </tr>
        </thead>
        <tbody>
          {classes.map((item) => (
            <tr key={item.class_code}>
              <th scope="row">{item.class_code}</th>
              <td>{item.course}</td>
              <td>{item.module_count}</td>
              <td>
                <CFormInput
                  type="number"
                  min={1}
                  size="sm"
                  aria-label={`Alunos da turma ${item.class_code}`}
                  value={sizes[item.class_code] ?? ''}
                  onChange={(event) => onSize(item.class_code, event.target.value)}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function JointQuestions({ questions, partners, onPartner }) {
  return (
    <div className="mt-3">
      {questions.map((question) => {
        const id = `joint-partner-${question.class_code}`
        return (
          <div className="mb-2" key={question.class_code}>
            <label className="form-label mb-1" htmlFor={id}>{`Com que turma a ${question.class_code} tem aulas conjuntas?`}</label>
            <CFormSelect id={id} value={partners[question.class_code] ?? ''} onChange={(event) => onPartner(question.class_code, event.target.value)}>
              <option value="">Escolher turma</option>
              {question.candidates.map((code) => <option key={code} value={code}>{code}</option>)}
            </CFormSelect>
          </div>
        )
      })}
    </div>
  )
}

export default function SchoolPlanImport({ file, onRemove }) {
  const validateMutation = useValidateSchoolWorkbook()
  const commitMutation = useCommitSchoolWorkbook()
  const attemptScope = useAttemptScope()
  const version = useRef(0)
  const [answers, setAnswers] = useState(EMPTY_ANSWERS)
  const [validation, setValidation] = useState(null)
  const [validatedKey, setValidatedKey] = useState(null)
  const [failure, setFailure] = useState(null)
  const [committed, setCommitted] = useState(null)
  const [busy, setBusy] = useState(true) // the first check starts on mount

  const key = JSON.stringify(answersBody(answers))

  const validate = async (base = answers, initial = false) => {
    const body = answersBody(base)
    const attempt = attemptScope.capture()
    const current = ++version.current
    if (!initial) {
      setBusy(true)
      setFailure(null)
      setCommitted(null)
    }
    try {
      const result = await validateMutation.mutateAsync({ file, answers: body })
      if (!attemptScope.isCurrent(attempt) || current !== version.current) return
      setValidation(result)
      // The server knows the size of a class that the file already gives: show it as the answer.
      const classSizes = { ...(base.classSizes) }
      for (const item of result.new_classes ?? []) {
        if (item.size && !classSizes[item.class_code]) classSizes[item.class_code] = String(item.size)
      }
      const checked = { ...base, classSizes }
      setAnswers(checked)
      setValidatedKey(JSON.stringify(answersBody(checked)))
    } catch (error) {
      if (!attemptScope.isCurrent(attempt) || current !== version.current) return
      setValidation(null)
      setFailure(error)
      toast.error(getApiErrorMessage(error, 'Não foi possível verificar o ficheiro. Tente novamente.'))
    } finally {
      if (current === version.current) setBusy(false)
    }
  }

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the result of the first check arrives after the await
    void validate(EMPTY_ANSWERS, true)
    return () => { version.current += 1 }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the parent remounts this panel for each new file
  }, [])

  const commit = async () => {
    const attempt = attemptScope.capture()
    setBusy(true)
    try {
      const result = await commitMutation.mutateAsync({ file, answers: JSON.parse(validatedKey) })
      if (!attemptScope.isCurrent(attempt)) return
      setCommitted(result)
      setValidation(null)
      toast.success('Importação concluída.')
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      setFailure(error)
      toast.error(getApiErrorMessage(error, 'Não foi possível carregar o plano. Tente novamente.'))
    } finally {
      setBusy(false)
    }
  }

  const issues = validation?.issues || failure?.response?.data?.detail?.context?.issues || []
  const errors = issues.filter((issue) => issue.severity === 'error')
  const warnings = issues.filter((issue) => issue.severity === 'warning')
  const jointQuestions = (validation?.questions ?? []).filter((item) => item.kind === 'joint_partner')
  const changed = hasChanges(validation?.change_counts)
  const upToDate = validatedKey === key
  const canConfirm = Boolean(validation?.can_commit) && upToDate && changed && !busy

  return (
    <section className="mt-4" aria-labelledby="school-plan-title">
      <div className="d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3">
        <h2 id="school-plan-title" className="h5 mb-0">Plano da escola: {file.name}</h2>
        <CButton color="link" size="sm" onClick={onRemove}>Remover ficheiro</CButton>
      </div>

      <div role="status" aria-live="polite">
        {busy && <span><CSpinner size="sm" className="me-2" />A verificar…</span>}
      </div>

      {committed && (
        <CAlert color={hasChanges(committed.change_counts) ? 'success' : 'info'}>
          <strong>{hasChanges(committed.change_counts) ? committed.message : 'Nada mudou'}</strong>
          <ChangeBadges counts={committed.change_counts ?? {}} />
          {(committed.warnings ?? []).length > 0 && <IssueList issues={committed.warnings} />}
        </CAlert>
      )}

      {validation && <h3 className="h6">Resultado da verificação</h3>}

      {validation && validation.kind === null && (
        <CAlert color="warning">
          Este ficheiro não é o livro do plano da escola. Confirme que tem as folhas DSD, Matrizes e Abreviaturas.
        </CAlert>
      )}

      {validation && validation.kind !== null && (
        <div aria-live="polite">
          <Recognised counts={validation.counts} />

          {errors.length > 0 && (
            <CAlert color="danger" role="alert">
              <strong>Corrija estes problemas antes de carregar</strong>
              <IssueList issues={errors} />
            </CAlert>
          )}
          {warnings.length > 0 && (
            <CAlert color="warning">
              <strong>Pode carregar, mas tenha atenção a estes avisos</strong>
              <IssueList issues={warnings} />
            </CAlert>
          )}

          {errors.length === 0 && !changed && validation.new_classes.length === 0 && (
            <CAlert color="info"><strong>Nada mudou</strong> O plano é igual ao que o Cronos já tem.</CAlert>
          )}

          {changed && (
            <>
              <h4 className="h6">O que muda</h4>
              <ChangeBadges counts={validation.change_counts} />
              {validation.changes.length > 0 && (
                <details className="context-details mb-3">
                  <summary>Ver o detalhe das alterações</summary>
                  <ul className="mb-0 mt-2">
                    {validation.changes.map((change, index) => <li key={`${change.kind}-${index}`}>{describeChange(change)}</li>)}
                  </ul>
                </details>
              )}
            </>
          )}

          {validation.new_classes.length > 0 && (
            <NewClassesTable
              classes={validation.new_classes}
              sizes={answers.classSizes}
              onSize={(code, size) => setAnswers((previous) => ({ ...previous, classSizes: { ...previous.classSizes, [code]: size } }))}
            />
          )}

          {jointQuestions.length > 0 && (
            <JointQuestions
              questions={jointQuestions}
              partners={answers.jointPartners}
              onPartner={(code, partner) => setAnswers((previous) => ({ ...previous, jointPartners: { ...previous.jointPartners, [code]: partner } }))}
            />
          )}

          {validation.joint_pairs.length > 0 && (
            <div className="mt-3">
              <p className="mb-1 fw-semibold">Aulas conjuntas encontradas</p>
              <ul className="mb-0">
                {validation.joint_pairs.map((pair) => (
                  <li key={`${pair.class_code}-${pair.partner_code}`}>
                    {pair.class_code} e {pair.partner_code}: {pair.subject_count} disciplinas, {pair.module_count} módulos
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      <div className="d-flex flex-wrap gap-2 align-items-center mt-4">
        {validation?.kind && (
          <CButton color="secondary" variant="outline" disabled={busy} onClick={() => void validate()}>
            Verificar de novo
          </CButton>
        )}
        {validation?.can_commit && changed && (
          <CButton color="primary" disabled={!canConfirm} onClick={() => void commit()}>
            {commitMutation.isPending ? <><CSpinner size="sm" className="me-2" />A carregar…</> : 'Confirmar importação'}
          </CButton>
        )}
      </div>
      {validation?.can_commit && changed && !upToDate && (
        <p className="small text-muted mt-2 mb-0">Mudou uma resposta. Verifique de novo antes de confirmar.</p>
      )}
    </section>
  )
}
