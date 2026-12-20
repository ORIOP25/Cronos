import { DAY_LABELS } from '../constants'
import { normalizeTimeLabel } from '../utils/formatUtils'

const WEEKS = [1, 2]

/** Alternância de 15 em 15 dias: interruptor, data de início e separadores das semanas. */
export function AlternationControls({ draft, disabled }) {
  const alternating = draft.alternationStart !== null
  const missingStart = alternating && !draft.alternationStart
  return (
    <div className="availability-options mb-3">
      <div className="form-check form-switch">
        <input
          id="availability-alternation"
          className="form-check-input"
          type="checkbox"
          role="switch"
          checked={alternating}
          disabled={disabled}
          onChange={(event) => draft.setAlternation(event.target.checked)}
        />
        <label className="form-check-label" htmlFor="availability-alternation">Alterna de 15 em 15 dias</label>
      </div>
      {alternating && (
        <>
          <div className="mt-2">
            <div className="d-flex align-items-center gap-2">
              <label className="form-label mb-0" htmlFor="availability-alternation-start">Início da alternância</label>
              <input
                id="availability-alternation-start"
                type="date"
                className="form-control w-auto"
                value={draft.alternationStart}
                disabled={disabled}
                required
                aria-invalid={missingStart ? 'true' : undefined}
                aria-describedby={missingStart ? 'availability-alternation-start-hint' : undefined}
                onChange={(event) => draft.setAlternationStart(event.target.value)}
              />
            </div>
            {missingStart && (
              <p id="availability-alternation-start-hint" className="small text-danger mt-1 mb-0">
                Indique a data de início da alternância.
              </p>
            )}
          </div>
          <div className="nav nav-tabs mt-3" role="tablist" aria-label="Semana da grelha">
            {WEEKS.map((week) => (
              <button
                key={week}
                type="button"
                role="tab"
                className={`nav-link${draft.week === week ? ' active' : ''}`}
                aria-selected={draft.week === week}
                onClick={() => draft.setWeek(week)}
              >
                Semana {week}
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  )
}

/** Início do almoço do professor em cada dia; só se aplica com a regra de almoço da escola ligada. */
export function LunchPerDay({ draft, timeslots, disabled, settings }) {
  const minutes = settings?.lunch_min_duration_minutes
  const ruleOn = Boolean(minutes && settings?.lunch_window_start && settings?.lunch_window_end)
  const days = [...new Set(timeslots.map((slot) => slot.day_of_week))].sort((a, b) => a - b)
  return (
    <fieldset className="availability-lunch mt-3">
      <legend className="h6">Almoço</legend>
      <p className="small text-muted">
        {ruleOn
          ? `O almoço dura ${minutes} minutos, o mínimo da regra de almoço da escola. Escolha a hora de início em cada dia ou deixe em branco.`
          : 'A regra de almoço da escola está desligada: o almoço do professor não se aplica.'}
      </p>
      <div className="d-flex flex-wrap gap-3">
        {days.map((day) => {
          const label = `Almoço de ${DAY_LABELS[day] ?? `Dia ${day + 1}`}`
          return (
            <div key={day}>
              <label className="form-label small mb-1" htmlFor={`availability-lunch-${day}`}>{label}</label>
              <input
                id={`availability-lunch-${day}`}
                type="time"
                className="form-control"
                value={draft.lunchFor(day)}
                min={ruleOn ? normalizeTimeLabel(settings.lunch_window_start) : undefined}
                max={ruleOn ? normalizeTimeLabel(settings.lunch_window_end) : undefined}
                disabled={disabled || !ruleOn}
                onChange={(event) => draft.setLunch(day, event.target.value)}
              />
            </div>
          )
        })}
      </div>
    </fieldset>
  )
}
