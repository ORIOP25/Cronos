import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import { CAlert, CBadge, CButton, CFormInput, CFormSelect, CSpinner } from '@coreui/react'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { useShowMore } from '../../hooks/useShowMore'
import { getApiErrorMessage } from '../../utils/apiErrors'
import ProgressiveDetails from '../../components/ProgressiveDetails'
import AvailabilityProposalImport from './AvailabilityProposalImport'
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

const SIZE_PATTERN = /^[1-9]\d*$/
const isInvalidSize = (value) => value !== undefined && value !== '' && !SIZE_PATTERN.test(String(value).trim())
const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`

const EMPTY_ANSWERS = { classSizes: {}, jointPartners: {} }

function answersBody(answers) {
  return {
    class_sizes: Object.entries(answers.classSizes)
      .filter(([, size]) => SIZE_PATTERN.test(String(size).trim()))
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([class_code, size]) => ({ class_code, size: Number(size) })),
    joint_partners: Object.entries(answers.jointPartners)
      .filter(([, partner_code]) => partner_code)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([class_code, partner_code]) => ({ class_code, partner_code })),
  }
}

function formatIssue(issue) {
  if (!issue.line && !issue.field) return issue.message
  const parts = [`Folha ${issue.resource}`]
  if (issue.line) parts.push(`linha ${issue.line}`)
  if (issue.field) parts.push(`célula ${issue.field}`)
  return `${parts.join(', ')}: ${issue.message}`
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
                  type="text"
                  inputMode="numeric"
                  size="sm"
                  aria-label={`Alunos da turma ${item.class_code}`}
                  invalid={isInvalidSize(sizes[item.class_code])}
                  feedbackInvalid="Escreva um número inteiro maior que 0"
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

export default function SchoolPlanImport({ file, onRemove, onLockChange }) {
  const validateMutation = useValidateSchoolWorkbook()
  const commitMutation = useCommitSchoolWorkbook()
  const attemptScope = useAttemptScope()
  const version = useRef(0)
  const successRef = useRef(null)
  const [answers, setAnswers] = useState(EMPTY_ANSWERS)
  const [validation, setValidation] = useState(null)
  const [validatedKey, setValidatedKey] = useState(null)
  const [problem, setProblem] = useState(null)
  const [committed, setCommitted] = useState(null)
  const [jointQuestions, setJointQuestions] = useState([])
  const [phase, setPhase] = useState('checking') // the first check starts on mount
  const changesMore = useShowMore(validation?.changes?.length ?? 0)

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
      // The server knows the size of a class that the file already gives: use it only where nothing was typed.
      const given = Object.fromEntries((result.new_classes ?? []).filter((item) => item.size).map((item) => [item.class_code, String(item.size)]))
      const sent = { ...base, classSizes: { ...given, ...base.classSizes } }
      setValidatedKey(JSON.stringify(answersBody(sent)))
      setAnswers((previous) => {
        const classSizes = { ...previous.classSizes }
        for (const [code, size] of Object.entries(given)) if (!classSizes[code]) classSizes[code] = size
        return { ...previous, classSizes }
      })
      // An answered question leaves the server's list, so keep it to let the owner change the answer.
      setJointQuestions((previous) => {
        const known = new Set(previous.map((item) => item.class_code))
        return [...previous, ...(result.questions ?? []).filter((item) => item.kind === 'joint_partner' && !known.has(item.class_code))]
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
    void validate(EMPTY_ANSWERS, true)
    return () => { version.current += 1 }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the parent remounts this panel for each new file
  }, [])

  useEffect(() => { if (committed) successRef.current?.focus() }, [committed])

  if (validation?.kind === 'availability_proposals') {
    return (
      <AvailabilityProposalImport
        file={file}
        onRemove={onRemove}
        onLockChange={onLockChange}
      />
    )
  }

  const commit = async () => {
    const attempt = attemptScope.capture()
    setPhase('committing')
    setProblem(null)
    onLockChange?.(true)
    try {
      const result = await commitMutation.mutateAsync({ file, answers: JSON.parse(validatedKey) })
      if (!attemptScope.isCurrent(attempt)) return
      setCommitted(result)
      setValidation(null)
      toast.success('Importação concluída.')
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      setValidatedKey(null)
      setProblem({ error, fallback: 'Não foi possível carregar o plano. Tente novamente.' })
    } finally {
      setPhase(null)
      onLockChange?.(false)
    }
  }

  const problemIssues = problem?.error?.response?.data?.detail?.context?.issues ?? []
  const issues = [...(validation?.issues ?? [])]
  const isPlan = validation?.kind === 'school_plan'
  const errors = issues.filter((issue) => issue.severity === 'error')
  const warnings = issues.filter((issue) => issue.severity === 'warning')
  const changed = hasChanges(validation?.change_counts)
  const upToDate = validatedKey === key
  const invalidSizes = Object.values(answers.classSizes).some(isInvalidSize)
  const missingSizes = (validation?.new_classes ?? []).filter((item) => !SIZE_PATTERN.test(String(answers.classSizes[item.class_code] ?? '').trim())).length
  const missingPartners = jointQuestions.filter((item) => !answers.jointPartners[item.class_code]).length
  const canConfirm = Boolean(validation?.can_commit) && upToDate && changed && !busy
  const missing = [
    missingSizes > 0 && `o número de alunos de ${plural(missingSizes, 'turma', 'turmas')}`,
    missingPartners > 0 && `a turma parceira de ${plural(missingPartners, 'turma', 'turmas')}`,
  ].filter(Boolean)
  const locked = phase === 'committing'

  return (
    <section className="mt-4" aria-labelledby="school-plan-title">
      <div className="d-flex flex-wrap align-items-center justify-content-between gap-2 mb-3">
        <h2 id="school-plan-title" className="h5 mb-0" style={{ overflowWrap: 'anywhere' }}>Plano da escola: {file.name}</h2>
        <CButton color="link" size="sm" disabled={locked} onClick={onRemove}>Remover ficheiro</CButton>
      </div>

      <div role="status" aria-live="polite">
        {busy && <span><CSpinner size="sm" className="me-2" />{locked ? 'A carregar o plano…' : 'A verificar…'}</span>}
      </div>

      {problem && (
        <CAlert color="danger" role="alert">
          <strong>{getApiErrorMessage(problem.error, problem.fallback)}</strong>
          {problemIssues.length > 0 && <IssueList issues={problemIssues} />}
        </CAlert>
      )}

      {committed && (
        <CAlert color={hasChanges(committed.change_counts) ? 'success' : 'info'}>
          <div ref={successRef} tabIndex={-1}>
            <strong>{hasChanges(committed.change_counts) ? committed.message : 'Nada mudou'}</strong>
            <ChangeBadges counts={committed.change_counts ?? {}} />
            {(committed.warnings ?? []).length > 0 && <IssueList issues={committed.warnings} />}
          </div>
        </CAlert>
      )}

      {validation && <h3 className="h6">Resultado da verificação</h3>}

      {validation && !isPlan && (
        <CAlert color="warning">
          {issues.length > 0
            ? <IssueList issues={issues} />
            : 'Este ficheiro não é o ficheiro Excel do plano da escola. Confirme que tem as folhas DSD, Matrizes e Abreviaturas.'}
        </CAlert>
      )}

      {isPlan && (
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
                <ProgressiveDetails className="context-details mb-3" summary="Ver o detalhe das alterações">
                  <ul className="mb-0 mt-2">
                    {validation.changes.slice(0, changesMore.visibleCount).map((change, index) => <li key={`${change.kind}-${index}`}>{describeChange(change)}</li>)}
                  </ul>
                  {changesMore.hasMore && (
                    <CButton
                      type="button"
                      color="secondary"
                      variant="outline"
                      size="sm"
                      className="mt-2"
                      aria-label="Mostrar mais alterações"
                      onClick={changesMore.showMore}
                    >
                      Mostrar mais
                    </CButton>
                  )}
                </ProgressiveDetails>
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
                    {pair.class_code} e {pair.partner_code}: {plural(pair.subject_count, 'disciplina', 'disciplinas')}, {plural(pair.module_count, 'módulo', 'módulos')}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {!committed && (
        <div className="d-flex flex-wrap gap-2 align-items-center mt-4">
          <CButton color="secondary" variant="outline" disabled={busy || invalidSizes} onClick={() => void validate()}>
            Verificar de novo
          </CButton>
          {isPlan && changed && errors.length === 0 && (
            <CButton color="primary" disabled={!canConfirm} onClick={() => void commit()}>
              Confirmar importação
            </CButton>
          )}
        </div>
      )}
      {!committed && isPlan && changed && errors.length === 0 && !canConfirm && !busy && (
        <p className="small text-muted mt-2 mb-0">
          {invalidSizes && 'Corrija o número de alunos. '}
          {missing.length > 0
            ? `Falta indicar ${missing.join(' e ')}. Depois escolha «Verificar de novo».`
            : !upToDate && 'Mudou uma resposta. Escolha «Verificar de novo» antes de confirmar.'}
        </p>
      )}
    </section>
  )
}
