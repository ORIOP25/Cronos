import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { formatGradeLevel } from '../../utils/presentation'
import { expectedPercentage } from '../../features/dashboard/insights'

const RowSkeleton = () => <div className="dashboard-row-skeleton" />

function ProgressTrack({ item, expected }) {
  const behind = expected !== null && item.overall_percentage < expected
  return (
    <div className="dashboard-progress-track" data-behind={behind} title={expected === null ? undefined : `Previsto até hoje: ${expected}%`}>
      <span style={{ width: `${Math.min(item.overall_percentage, 100)}%` }} />
      {expected !== null && <i className="dashboard-progress-track__expected" style={{ left: `${expected}%` }} role="img" aria-label={`Previsto até hoje: ${expected}%`} />}
    </div>
  )
}

const VISIBLE_ROWS = 5

function matchesBand(percentage, band) {
  if (band === 'low') return percentage < 50
  if (band === 'medium') return percentage >= 50 && percentage < 80
  if (band === 'high') return percentage >= 80
  return true
}

function ProgressFilters({ courses, courseId, onCourseChange, band, onBandChange }) {
  return (
    <div className="dashboard-progress-filters">
      <label>Curso
        <select value={courseId} onChange={(event) => onCourseChange(event.target.value)}>
          <option value="all">Todos</option>
          {courses.map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </select>
      </label>
      <label>Faixa de progresso
        <select value={band} onChange={(event) => onBandChange(event.target.value)}>
          <option value="all">Todas</option>
          <option value="low">0% a 49%</option>
          <option value="medium">50% a 79%</option>
          <option value="high">80% a 100%</option>
        </select>
      </label>
    </div>
  )
}

function ProgressRow({ item, plannedMinutes, onOpen }) {
  return (
    <button type="button" data-testid="class-progress-row" className="dashboard-progress-row" onClick={onOpen}>
      <div className="text-start flex-grow-1 text-truncate">
        <strong className="d-block text-truncate">{item.class_name}</strong>
        <small className="text-muted">{item.course_name || '—'} · {formatGradeLevel(item.grade_level)}</small>
      </div>
      <ProgressTrack item={item} expected={plannedMinutes ? expectedPercentage(item, plannedMinutes) : null} />
      <strong aria-label={`${item.overall_percentage}% concluído`}>{item.overall_percentage}%</strong>
    </button>
  )
}

export default function ClassProgressOverview({ progress, plannedMinutes, isLoading }) {
  const navigate = useNavigate()
  const [courseId, setCourseId] = useState('all')
  const [band, setBand] = useState('all')
  const [expanded, setExpanded] = useState(false)
  const courses = useMemo(
    () => [...new Map((progress ?? []).map((item) => [item.course_id, item.course_name || 'Curso sem nome'])).entries()],
    [progress],
  )
  const filteredProgress = useMemo(
    () => (progress ?? [])
      .filter((item) => (courseId === 'all' || String(item.course_id) === courseId)
        && matchesBand(Number(item.overall_percentage ?? 0), band))
      .sort((left, right) => Number(left.overall_percentage ?? 0) - Number(right.overall_percentage ?? 0)),
    [progress, courseId, band],
  )
  const average = progress?.length
    ? Math.round(progress.reduce((sum, item) => sum + item.overall_percentage, 0) / progress.length)
    : 0
  const visibleProgress = expanded ? filteredProgress : filteredProgress.slice(0, VISIBLE_ROWS)

  function renderBody() {
    if (isLoading) return Array.from({ length: 4 }, (_, index) => <RowSkeleton key={index} />)
    if (!progress?.length) {
      return (
        <p className="text-center text-muted py-4 mb-0" data-testid="class-progress-empty">
          Sem dados de progresso. Comece por registar horas nas turmas.
        </p>
      )
    }
    return (
      <>
        <ProgressFilters courses={courses} courseId={courseId} onCourseChange={setCourseId} band={band} onBandChange={setBand} />
        {plannedMinutes && (
          <p className="dashboard-progress-legend">A marca vertical indica onde a turma devia estar hoje, segundo o horário aprovado.</p>
        )}
        <div id="dashboard-class-list" className={expanded ? 'dashboard-class-list is-expanded' : 'dashboard-class-list'}>
          {!filteredProgress.length
            ? <p className="text-center text-muted py-4 mb-0">Não há turmas nesta seleção.</p>
            : visibleProgress.map((item) => (
              <ProgressRow
                key={item.class_id}
                item={item}
                plannedMinutes={plannedMinutes}
                onOpen={() => navigate(`/courses/${item.course_id}/classes/${item.class_id}`)}
              />
            ))}
        </div>
        {filteredProgress.length > VISIBLE_ROWS && (
          <button className="btn btn-link px-0 mt-2" type="button" aria-expanded={expanded} aria-controls="dashboard-class-list" onClick={() => setExpanded(!expanded)}>
            {expanded ? 'Mostrar menos turmas' : `Ver todas as turmas (${filteredProgress.length})`}
          </button>
        )}
      </>
    )
  }

  return (
    <div data-testid="class-progress" className="zen-card">
      <div className="zen-card-header">
        <h2 className="mb-0 dashboard-card-title">Progresso curricular</h2>
        {!isLoading && progress?.length > 0 && <span className="small text-muted">Média: {average}%</span>}
      </div>
      <div className="zen-card-body">{renderBody()}</div>
    </div>
  )
}
