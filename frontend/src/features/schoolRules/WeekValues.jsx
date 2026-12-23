const dayMonth = new Intl.DateTimeFormat('pt-PT', { day: 'numeric', month: 'long' })

function weekText(weekStart) {
  const first = new Date(`${weekStart}T12:00:00`)
  const last = new Date(first)
  last.setDate(last.getDate() + 4)
  const start = first.getMonth() === last.getMonth() ? first.getDate() : dayMonth.format(first)
  return `Semana de ${start} a ${dayMonth.format(last)}`
}

const plural = (count, one) => `${count} ${one}${count === 1 ? '' : 's'}`

function durationText(minutes) {
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  if (!rest) return plural(hours, 'hora')
  return hours ? `${plural(hours, 'hora')} e ${plural(rest, 'minuto')}` : plural(rest, 'minuto')
}

function valueText({ min_minutes: minimum, max_minutes: maximum }) {
  if (minimum === maximum) return durationText(minimum)
  return [
    minimum !== null && `no mínimo ${durationText(minimum)}`,
    maximum !== null && `no máximo ${durationText(maximum)}`,
  ].filter(Boolean).join(' e ')
}

/** What a proportional rule asks in each shorter week, as computed by the server (F4-D26). */
export default function WeekValues({ weeks }) {
  if (!weeks?.length) return null
  return (
    <div className="mt-2">
      <p className="small fw-semibold mb-1">Semanas com menos dias de aulas</p>
      <div className="overflow-auto" style={{ maxHeight: '10rem' }} role="region" aria-label="Semanas com menos dias de aulas" tabIndex={0}>
        <ul className="small mb-0">
          {weeks.map((week) => (
            <li key={week.week_start}>
              {`${weekText(week.week_start)}: ${plural(week.school_days, 'dia')} de aulas, ${valueText(week)}`}
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}
