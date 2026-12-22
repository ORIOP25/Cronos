import { useEffect, useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CAlert, CBadge, CButton, CSpinner } from '@coreui/react'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { useCommitAvailabilityProposals, useValidateAvailabilityProposals } from './data'

const COUNT_LABELS = Object.freeze({
  proposals: 'Propostas',
  teachers: 'Professores',
  lessons: 'Aulas',
  extras: 'Adicionais',
  roles: 'Cargos',
  full_days: 'Dia completo',
  total_mode: 'Modo total',
  replaced: 'Disponibilidade substituída',
})

function answersBody(answers) {
  return Object.entries(answers)
    .filter(([, proposalId]) => proposalId)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([teacher_id, proposal_id]) => ({ teacher_id, proposal_id }))
}

function optionLabel(option) {
  const mode = option.total_mode ? 'Disponibilidade total, ' : ''
  const fullDays = option.full_days ? `, Dias completos: ${option.full_days}` : ''
  return `Proposta ${option.proposal_id}: ${mode}${option.lessons} Aulas, ${option.extras} Adicionais, ${option.roles} Cargos${fullDays}`
}

function formatIssue(issue) {
  if (!issue.line && !issue.field) return issue.message
  const parts = []
  if (issue.resource) parts.push(`Folha ${issue.resource}`)
  if (issue.line) parts.push(`linha ${issue.line}`)
  if (issue.field) parts.push(issue.field)
  return `${parts.join(', ')}: ${issue.message}`
}

function IssueList({ issues }) {
  return (
    <ul className="mb-0 mt-2">
      {issues.map((issue, index) => (
        <li key={`${issue.code}-${issue.resource}-${issue.line}-${index}`}>{formatIssue(issue)}</li>
      ))}
    </ul>
  )
}

function QuestionField({ question, answers, busy, onChoose }) {
  return (
    <fieldset className="mb-3">
      <legend className="form-label mb-1">
        {question.teacher_name || question.teacher_id} ({question.teacher_id}): qual proposta importar?
      </legend>
      {question.options.map((option) => {
        const id = `availability-proposal-${question.teacher_id}-${option.proposal_id}`
        return (
          <div className="form-check" key={option.proposal_id}>
            <input
              className="form-check-input"
              type="radio"
              id={id}
              name={`availability-proposal-${question.teacher_id}`}
              value={option.proposal_id}
              checked={(answers[question.teacher_id] ?? '') === option.proposal_id}
              disabled={busy}
              onChange={() => onChoose(question.teacher_id, option.proposal_id)}
            />
            <label className="form-check-label" htmlFor={id}>
              {optionLabel(option)}
            </label>
          </div>
        )
      })}
    </fieldset>
  )
}

export default function AvailabilityProposalImport({ file, onRemove, onLockChange }) {
  const validateMutation = useValidateAvailabilityProposals()
  const commitMutation = useCommitAvailabilityProposals()
  const attemptScope = useAttemptScope()
  const version = useRef(0)
  const successRef = useRef(null)
  const [answers, setAnswers] = useState({})
  const [validation, setValidation] = useState(null)
  const [validatedKey, setValidatedKey] = useState(null)
  const [problem, setProblem] = useState(null)
  const [committed, setCommitted] = useState(null)
  const [questions, setQuestions] = useState([])
  const [phase, setPhase] = useState('checking')

  const key = JSON.stringify(answersBody(answers))
  const busy = phase !== null

  const validate = async (base = answers, initial = false) => {
    const body = answersBody(base)
    const attempt = attemptScope.capture()
    const current = ++version.current
    if (!initial) {
      setPhase('checking')
      setProblem(null)
    }
    try {
      const result = await validateMutation.mutateAsync({ file, answers: body })
      if (!attemptScope.isCurrent(attempt) || current !== version.current) return
      setValidation(result)
      setValidatedKey(JSON.stringify(body))
      // An answered question leaves the server's list, so keep it to let the owner change the answer.
      setQuestions((previous) => {
        const known = new Set(previous.map((item) => item.teacher_id))
        return [
          ...previous,
          ...(result.questions ?? []).filter((item) => !known.has(item.teacher_id)),
        ]
      })
    } catch (error) {
      if (!attemptScope.isCurrent(attempt) || current !== version.current) return
      setValidatedKey(null)
      setProblem({ error, fallback: 'Não foi possível verificar o ficheiro. Tente novamente.' })
    } finally {
      if (current === version.current) setPhase(null)
    }
  }

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the result of the first check arrives after the await
    void validate({}, true)
    return () => { version.current += 1 }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the parent remounts this panel for each new file
  }, [])

  useEffect(() => { if (committed) successRef.current?.focus() }, [committed])

  const choose = (teacherId, proposalId) => {
    const next = { ...answers, [teacherId]: proposalId }
    setAnswers(next)
    if (!busy) void validate(next)
  }

  const commit = async () => {
    const attempt = attemptScope.capture()
    setPhase('committing')
    setProblem(null)
    onLockChange?.(true)
    try {
      const result = await commitMutation.mutateAsync({ file, answers: answersBody(answers) })
      if (!attemptScope.isCurrent(attempt)) return
      setCommitted(result)
      setValidation(null)
      toast.success('Importação concluída.')
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      setValidatedKey(null)
      setProblem({ error, fallback: 'Não foi possível importar as propostas. Tente novamente.' })
    } finally {
      setPhase(null)
      onLockChange?.(false)
    }
  }

  const problemIssues = problem?.error?.response?.data?.detail?.context?.issues ?? []
  const issues = validation?.issues ?? []
  const warnings = issues.filter((issue) => issue.severity === 'warning')
  const errors = issues.filter((issue) => issue.severity !== 'warning')
  const upToDate = validatedKey === key
  const canConfirm = Boolean(validation?.can_commit) && upToDate && !busy
  const locked = phase === 'committing'
  const counts = validation?.counts ?? {}

  return (
    <section className="mt-4" aria-labelledby="availability-proposals-title">
      <div className="d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3">
        <h2 id="availability-proposals-title" className="h5 mb-0" style={{ overflowWrap: 'anywhere' }}>
          Propostas de disponibilidade: {file.name}
        </h2>
        <CButton color="link" size="sm" disabled={locked} onClick={onRemove}>Remover ficheiro</CButton>
      </div>

      <div role="status" aria-live="polite">
        {busy && (
          <span>
            <CSpinner size="sm" className="me-2" />
            {locked ? 'A importar as propostas…' : 'A verificar as propostas…'}
          </span>
        )}
      </div>

      {problem && (
        <CAlert color="danger" role="alert" className="mt-3">
          <strong>{getApiErrorMessage(problem.error, problem.fallback)}</strong>
          {problemIssues.length > 0 && <IssueList issues={problemIssues} />}
        </CAlert>
      )}

      {committed && (
        <CAlert color="success" className="mt-3">
          <div ref={successRef} tabIndex={-1}>
            <strong>{committed.message || 'Disponibilidade importada.'}</strong>
            {(committed.warnings ?? []).length > 0 && <IssueList issues={committed.warnings} />}
          </div>
        </CAlert>
      )}

      {validation && !committed && (
        <div aria-live="polite" className="mt-3">
          <div className="d-flex flex-wrap gap-2 mb-3" role="list" aria-label="Resumo das propostas">
            {Object.entries(counts).map(([name, value]) => (
              <CBadge color="info" role="listitem" key={name}>
                {`${COUNT_LABELS[name] ?? name}: ${value}`}
              </CBadge>
            ))}
          </div>

          {errors.length > 0 && (
            <CAlert color="danger" role="alert">
              <strong>Corrija estes problemas antes de importar</strong>
              <IssueList issues={errors} />
            </CAlert>
          )}
          {warnings.length > 0 && (
            <CAlert color="warning">
              <strong>Pode importar, mas tenha atenção a estes avisos</strong>
              <IssueList issues={warnings} />
            </CAlert>
          )}

          {questions.map((question) => (
            <QuestionField
              key={question.teacher_id}
              question={question}
              answers={answers}
              busy={busy}
              onChoose={choose}
            />
          ))}
        </div>
      )}

      {!committed && (
        <div className="d-flex flex-wrap gap-2 align-items-center mt-4">
          <CButton color="secondary" variant="outline" disabled={busy} onClick={() => void validate()}>
            Verificar de novo
          </CButton>
          <CButton color="primary" disabled={!canConfirm} onClick={() => void commit()}>
            Importar disponibilidade
          </CButton>
        </div>
      )}
    </section>
  )
}
