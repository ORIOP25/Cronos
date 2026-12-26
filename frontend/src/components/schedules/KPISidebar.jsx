import FeedbackBanner from '../FeedbackBanner'
import StatePanel from '../StatePanel'
import { getSubjectColor } from '../../utils/subjectColors'

const KPISidebar = ({ subjects, isLoading = false, isError = false }) => {
  if (isLoading) {
    return (
      <div data-testid="kpi-loading">
        <StatePanel state="loading" compact title="A carregar progresso…" />
      </div>
    )
  }

  if (isError) {
    return (
      <div data-testid="kpi-error">
        <FeedbackBanner tone="danger">
          Não foi possível carregar o progresso da turma.
        </FeedbackBanner>
      </div>
    )
  }

  if (!subjects || subjects.length === 0) {
    return <StatePanel state="empty" compact title="Nenhuma disciplina com progresso disponível." />
  }

  return (
    <div className="d-flex flex-column gap-3">
      {subjects.map(subj => {
        const pct   = subj.overall_percentage ?? 0
        const color = getSubjectColor(subj.id)
        return (
          <div key={subj.id}>
            <div className="d-flex justify-content-between align-items-center mb-1">
              <div className="fw-semibold text-truncate me-2">{subj.name}</div>
              <span className="text-muted small text-nowrap">
                {subj.completed_hours}h / {subj.total_hours}h
              </span>
            </div>
            <progress
              value={pct}
              max={100}
              style={{ width: '100%', height: '6px', accentColor: color, borderRadius: '3px' }}
              aria-label={`${subj.name}: ${pct.toFixed(1)}%`}
            />
            <div className="text-end text-muted small">
              {pct.toFixed(1)}%
            </div>
          </div>
        )
      })}
    </div>
  )
}

export default KPISidebar
