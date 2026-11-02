import { CTooltip } from '@coreui/react'
import { useTimeslots } from '../features/catalog/data'
import { useAvailabilityHeatmap } from '../features/schoolConfig/data'
import StatePanel from './StatePanel'

const DAYS = ['Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb', 'Dom']

function heatLevel(stats) {
  if (!stats) return 'neutral'
  if (stats.availability_ratio < 0.3) return 'critical'
  if (stats.availability_ratio < 0.6) return 'medium'
  return 'good'
}

function getHeatmapStyle(stats) {
  const level = heatLevel(stats)
  return {
    backgroundColor: `var(--rs-heat-${level}-bg)`,
    borderColor: `var(--rs-heat-${level}-border)`,
    ...(stats && { color: `var(--rs-heat-${level}-text)` }),
  }
}

function dayLabel(day) {
  return DAYS[day] ?? `Dia ${Number(day) + 1}`
}

function groupSlotsByDay(timeslots) {
  const slotsByDay = {}
  for (const slot of timeslots) (slotsByDay[slot.day_of_week] ??= []).push(slot)
  return Object.entries(slotsByDay)
    .sort(([left], [right]) => Number(left) - Number(right))
    .map(([day, slots]) => [day, slots.sort((a, b) => a.start_time.localeCompare(b.start_time))])
}

function HeatmapSlot({ day, slot, stats }) {
  const available = stats?.available_count ?? '-'
  const total = stats?.total_teachers ?? '-'
  const startTime = slot.start_time.slice(0, 5)
  return (
    <CTooltip content={`Disponíveis: ${available} / ${total}`}>
      <div
        className="availability-heatmap__slot"
        style={getHeatmapStyle(stats)}
        aria-label={`${dayLabel(day)} às ${startTime}: ${available} de ${total} professores disponíveis`}
      >
        <strong>{startTime}</strong>
        <span>{available}/{total}</span>
      </div>
    </CTooltip>
  )
}

export default function AnalyticsHeatmap() {
  const timeslotsQuery = useTimeslots()
  const heatmapQuery = useAvailabilityHeatmap()

  if (timeslotsQuery.isLoading || heatmapQuery.isLoading) {
    return <StatePanel state="loading" title="A carregar disponibilidade" compact />
  }
  if (timeslotsQuery.isError || heatmapQuery.isError) {
    const retry = () => {
      void timeslotsQuery.refetch()
      void heatmapQuery.refetch()
    }
    return (
      <StatePanel
        state="error"
        title="Não foi possível carregar a disponibilidade"
        description="Tente novamente quando a ligação estiver disponível."
        action={<button type="button" className="btn btn-link" onClick={retry}>Tentar novamente</button>}
        compact
      />
    )
  }

  const timeslots = timeslotsQuery.data ?? []
  const heatmapData = heatmapQuery.data ?? []
  if (!timeslots.length) {
    return (
      <StatePanel
        state="empty"
        title="Sem blocos configurados"
        description="A disponibilidade aparece depois de configurar a grelha horária."
        compact
      />
    )
  }
  const statsBySlot = new Map(heatmapData.map((item) => [item.timeslot_id, item]))

  return (
    <div className="availability-heatmap">
      {!heatmapData.length && (
        <p className="text-muted small mb-3">Ainda não existem dados de disponibilidade para estes blocos.</p>
      )}
      <div className="availability-heatmap__legend" aria-label="Legenda da disponibilidade">
        <span><i className="is-good" /> Boa</span>
        <span><i className="is-medium" /> Intermédia</span>
        <span><i className="is-critical" /> Crítica</span>
      </div>
      <p className="availability-heatmap__hint d-lg-none small text-muted mb-1">Deslize horizontalmente para ver todos os dias.</p>
      <div className="availability-heatmap__days" role="region" aria-label="Disponibilidade por dia" tabIndex={0}>
        {groupSlotsByDay(timeslots).map(([day, slots]) => (
          <div className="availability-heatmap__day" key={day}>
            <div className="availability-heatmap__day-label">{dayLabel(day)}</div>
            {slots.map((slot) => (
              <HeatmapSlot key={slot.id} day={day} slot={slot} stats={statsBySlot.get(slot.id)} />
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}
