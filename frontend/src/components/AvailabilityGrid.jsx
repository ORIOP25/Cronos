import { useEffect, useMemo, useRef, useState } from 'react'
import { markInfo, DAY_LABELS } from '../constants'
import { normalizeTimeLabel } from '../utils/formatUtils'
import { TXT } from '../utils/terminology'
import StatePanel from './StatePanel'

export function AvailabilityBuildingsError({ onRetry }) {
  return (
    <StatePanel
      state="error"
      title="Não foi possível carregar os edifícios"
      description="Não foi possível confirmar os edifícios da escola. Tente novamente."
      action={(
        <button type="button" className="btn btn-outline-primary" onClick={onRetry}>
          Tentar novamente
        </button>
      )}
    />
  )
}

export function AvailabilityBuildingsErrorDialog({ title, onRetry, onClose }) {
  return (
    <div className="p-4" role="dialog" aria-modal="true" aria-label={title}>
      <div className="d-flex justify-content-between align-items-center mb-3">
        <h5 className="mb-0">{title}</h5>
        <button type="button" className="btn btn-outline-secondary btn-sm" onClick={onClose}>
          {TXT.CLOSE}
        </button>
      </div>
      <AvailabilityBuildingsError onRetry={onRetry} />
    </div>
  )
}

export function AvailabilityBuildingTabs({ buildings = [], selectedBuildingId, onChange, disabled = false, disabledHint = '' }) {
  if (buildings.length < 2) return null
  return (
    <>
      <div role="tablist" aria-label="Edifícios" className="d-flex flex-wrap gap-2 mb-3">
        {buildings.map((building) => {
          const active = building.id === selectedBuildingId
          return (
            <button
              key={building.id}
              type="button"
              role="tab"
              aria-selected={active}
              className={`btn btn-sm ${active ? 'btn-primary' : 'btn-outline-primary'}`}
              disabled={disabled}
              onClick={() => onChange(building.id)}
            >
              {building.name}
            </button>
          )
        })}
      </div>
      {disabled && disabledHint ? <p className="small text-muted" role="note">{disabledHint}</p> : null}
    </>
  )
}

export default function AvailabilityGrid({ timeslots = [], availabilityMap, onChange, selectedMode, onFillDay, disabled = false }) {
  const [focusedId, setFocusedId] = useState(null)
  const paintSession = useRef({ active: false, lastPaintedId: null })
  const cellRefs = useRef(new Map())

  const model = useMemo(() => {
    const slotByKey = new Map(timeslots.map((slot) => [`${slot.day_of_week}:${normalizeTimeLabel(slot.start_time)}`, slot]))
    const days = [...new Set(timeslots.map((slot) => slot.day_of_week))].sort((a, b) => a - b)
    const times = [...new Set(timeslots.map((slot) => normalizeTimeLabel(slot.start_time)))].sort((a, b) => a.localeCompare(b))
    return { slotByKey, days, times }
  }, [timeslots])

  const effectiveFocusedId = timeslots.some((slot) => slot.id === focusedId) ? focusedId : timeslots[0]?.id ?? null

  const getScore = (id) => availabilityMap[id] ?? null
  const applyPaint = (slot) => {
    if (!slot || paintSession.current.lastPaintedId === slot.id) return
    paintSession.current.lastPaintedId = slot.id
    if (getScore(slot.id) !== selectedMode) onChange(slot.id, selectedMode)
  }

  useEffect(() => {
    const endPaint = () => { paintSession.current.active = false; paintSession.current.lastPaintedId = null }
    window.addEventListener('pointerup', endPaint)
    window.addEventListener('pointercancel', endPaint)
    window.addEventListener('blur', endPaint)
    return () => {
      window.removeEventListener('pointerup', endPaint)
      window.removeEventListener('pointercancel', endPaint)
      window.removeEventListener('blur', endPaint)
    }
  }, [])

  const moveFocus = (currentSlot, dayOffset, timeOffset) => {
    const dayIndex = model.days.indexOf(currentSlot.day_of_week)
    const timeIndex = model.times.indexOf(normalizeTimeLabel(currentSlot.start_time))
    const nextDay = model.days[dayIndex + dayOffset]
    const nextTime = model.times[timeIndex + timeOffset]
    if (nextDay === undefined || nextTime === undefined) return
    const next = model.slotByKey.get(`${nextDay}:${nextTime}`)
    if (next) {
      setFocusedId(next.id)
      cellRefs.current.get(next.id)?.focus()
    }
  }

  const handleKeyDown = (event, slot) => {
    const moves = { ArrowRight: [1, 0], ArrowLeft: [-1, 0], ArrowDown: [0, 1], ArrowUp: [0, -1] }
    if (moves[event.key]) {
      event.preventDefault()
      moveFocus(slot, moves[event.key][0], moves[event.key][1])
      return
    }
    if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault()
      const time = normalizeTimeLabel(slot.start_time)
      const day = event.key === 'Home' ? model.days[0] : model.days.at(-1)
      const next = model.slotByKey.get(`${day}:${time}`)
      if (next) {
        setFocusedId(next.id)
        cellRefs.current.get(next.id)?.focus()
      }
      return
    }
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      applyPaint(slot)
    }
  }

  return (
    <>
    <p className="small text-muted d-lg-none mb-1">Deslize horizontalmente para ver todos os dias.</p>
    <section
      className="availability-grid-scroll"
      aria-label="Grelha de disponibilidade"
      tabIndex="0" // NOSONAR: a scrollable region must be keyboard focusable (WCAG 2.1.1)
    >
      <div className="availability-grid" style={{ '--availability-days': model.days.length }}>
        <div className="availability-grid__header">Hora</div>
        {model.days.map((day) => {
          const dayLabel = DAY_LABELS[day] ?? `Dia ${day + 1}`
          return (
            <div className="availability-grid__header" key={day}>
              {dayLabel}
              {onFillDay && (
                <button
                  type="button"
                  className="availability-grid__fill-day"
                  aria-label={`Dia completo ${dayLabel}`}
                  disabled={disabled}
                  onClick={() => onFillDay(day)}
                >
                  Dia completo
                </button>
              )}
            </div>
          )
        })}
        {model.times.map((time) => (
          <div className="availability-grid__row" key={time}>
            <div className="availability-grid__time">{time}</div>
            {model.days.map((day) => {
              const slot = model.slotByKey.get(`${day}:${time}`)
              if (!slot) return (
                <div className="availability-grid__empty" key={`${day}-${time}`}>
                  <span className="visually-hidden">Sem bloco</span>
                  <span aria-hidden="true">—</span>
                </div>
              )
              const dayLabel = DAY_LABELS[day] ?? `Dia ${day + 1}`
              const score = getScore(slot.id)
              const preference = markInfo(score)
              const selected = effectiveFocusedId === slot.id
              return (
                <button
                  type="button"
                  key={slot.id}
                  ref={(element) => {
                    if (element) cellRefs.current.set(slot.id, element)
                    else cellRefs.current.delete(slot.id)
                  }}
                  data-timeslot-id={slot.id}
                  className="availability-grid__cell"
                  style={{ '--preference-color': preference.color }}
                  tabIndex={selected ? 0 : -1}
                  aria-label={`${dayLabel}, ${time}, estado guardado: ${preference.label}, ferramenta ativa: ${markInfo(selectedMode).label}`}
                  onFocus={() => setFocusedId(slot.id)}
                  onKeyDown={(event) => handleKeyDown(event, slot)}
                  onPointerDown={(event) => {
                    if (event.button !== 0) return
                    event.preventDefault()
                    event.currentTarget.setPointerCapture?.(event.pointerId)
                    paintSession.current.active = true
                    paintSession.current.lastPaintedId = null
                    applyPaint(slot)
                  }}
                  onPointerEnter={() => { if (paintSession.current.active) applyPaint(slot) }}
                  onPointerUp={() => { paintSession.current.active = false; paintSession.current.lastPaintedId = null }}
                >
                  {preference.label}
                </button>
              )
            })}
          </div>
        ))}
      </div>
    </section>
    </>
  )
}
