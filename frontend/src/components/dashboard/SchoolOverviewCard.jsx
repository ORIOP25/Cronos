import { useNavigate } from 'react-router-dom'
import { CButton } from '@coreui/react'
import { isoToday } from '../../features/dashboard/insights'

export default function SchoolOverviewCard({ resources, health, isLoading }) {
  const navigate = useNavigate()
  if (isLoading) return <div className="zen-card"><div className="zen-card-body"><div className="dashboard-metric-skeleton" /></div></div>
  const counts = [
    ['teachers', 'Professores', resources?.teachers_count ?? 0],
    ['classes', 'Turmas', resources?.classes_count ?? 0],
    ['courses', 'Cursos', resources?.courses_count ?? 0],
    ['subjects', 'Disciplinas', resources?.subjects_count ?? 0],
    ['rooms', 'Salas', resources?.rooms_count ?? 0],
  ]
  // Before the first school day, "this week" has no lessons by design.
  const yearStarted = !health?.period_start || health.period_start <= isoToday()
  const emptyClasses = yearStarted ? health?.classes_empty_week ?? 0 : 0

  return (
    <section id="schedule-health" data-testid="schedule-health" className="zen-card" aria-labelledby="school-overview-heading">
      <div className="zen-card-header"><h2 id="school-overview-heading" className="mb-0 dashboard-card-title">A escola em números</h2></div>
      <div className="zen-card-body school-overview">
        <dl className="school-overview__counts" data-testid="resource-counts">
          {counts.map(([key, label, value]) => <div key={key}><dt>{label}</dt><dd data-testid={`resource-${key}`}>{value}</dd></div>)}
        </dl>
        {emptyClasses > 0 && <p className="school-overview__warning">{emptyClasses} {emptyClasses === 1 ? 'turma sem aulas' : 'turmas sem aulas'} esta semana.</p>}
        {!health && (
          <div className="school-overview__schedule" data-testid="schedule-health-empty">
            <p className="mb-2 text-muted">Nenhum horário gerado.</p>
            <CButton color="primary" variant="outline" size="sm" onClick={() => navigate('/schedules?action=new')}>Criar horário</CButton>
          </div>
        )}
      </div>
    </section>
  )
}
