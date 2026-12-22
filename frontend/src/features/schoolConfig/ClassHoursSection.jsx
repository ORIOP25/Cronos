import { useEffect, useRef, useState } from 'react'
import { useOrganization } from '@clerk/react'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { useBuildings } from '../catalog/data'
import { useClassHourSettings, useUpdateClassHourSettings } from './data'

const MAX_TURNS = 2

const LIMIT_FIELDS = [
  { key: 'class_max_day_minutes', label: 'Máximo de horas por dia', hint: 'Vazio: sem limite. Recomendado: 7 horas.' },
  { key: 'class_max_week_minutes', label: 'Máximo de horas por semana', hint: 'Vazio: sem limite. Recomendado: 35 horas.' },
]

const SHORT_DAY_FIELDS = [
  { key: 'short_day_single_minutes', label: 'Mínimo num dia só de manhã ou só de tarde (horas)' },
  { key: 'short_day_each_minutes', label: 'Mínimo em cada parte, com manhã e tarde (horas)', parts: 2 },
  {
    key: 'short_day_with_group_minutes',
    label: 'Mínimo de outras aulas num dia com aula de grupo de 2 horas (horas)',
    hint: 'Só conta quando houver aulas de grupo.',
  },
]

const toHours = (minutes) => (minutes === null ? '' : String(minutes / 60))
const toMinutes = (hours) => (hours === '' ? null : Math.round(Number(hours) * 60))

const toForm = (settings) => ({
  ...Object.fromEntries([...LIMIT_FIELDS, ...SHORT_DAY_FIELDS].map(({ key }) => [key, toHours(settings[key])])),
  short_day_enabled: settings.short_day_enabled,
  turns: Object.fromEntries(settings.lunch_turns.map((entry) => [
    entry.building_id,
    entry.turns.map((turn) => ({ start: turn.start_time.slice(0, 5), end: turn.end_time.slice(0, 5) })),
  ])),
})

// Hidden short day fields keep the saved values: what was typed there is not validated.
const toPayload = (form, saved) => ({
  class_max_day_minutes: toMinutes(form.class_max_day_minutes),
  class_max_week_minutes: toMinutes(form.class_max_week_minutes),
  short_day_enabled: form.short_day_enabled,
  ...Object.fromEntries(SHORT_DAY_FIELDS.map(({ key }) => [
    key, form.short_day_enabled ? toMinutes(form[key]) : saved[key],
  ])),
  lunch_turns: Object.entries(form.turns)
    .filter(([, turns]) => turns.length)
    .map(([buildingId, turns]) => ({
      building_id: Number(buildingId),
      turns: [...turns]
        .sort((left, right) => left.start.localeCompare(right.start))
        .map((turn) => ({ start_time: `${turn.start}:00`, end_time: `${turn.end}:00` })),
    })),
})

const turnsError = (turns) => {
  if (turns.some((turn) => !turn.start || !turn.end)) return 'Indique a hora de início e de fim.'
  if (turns.some((turn) => turn.start >= turn.end)) return 'A hora de fim tem de ser depois da hora de início.'
  const [first, second] = [...turns].sort((left, right) => left.start.localeCompare(right.start))
  if (second && second.start < first.end) return 'Os turnos de almoço não se podem sobrepor.'
  return null
}

// `badInput` marks number fields whose text the browser cannot read: their value is ''.
const validate = (form, badInput) => {
  const errors = {}
  const unreadable = 'Indique um número válido de horas.'
  const positive = 'Indique um número de horas maior do que zero.'
  LIMIT_FIELDS.forEach(({ key }) => {
    if (badInput[key]) errors[key] = unreadable
    else if (form[key] !== '' && !(toMinutes(form[key]) > 0)) errors[key] = positive
  })
  const dayLimit = toMinutes(form.class_max_day_minutes)
  if (form.short_day_enabled) {
    SHORT_DAY_FIELDS.forEach(({ key, parts = 1 }) => {
      if (badInput[key]) errors[key] = unreadable
      else if (!(toMinutes(form[key]) > 0)) errors[key] = positive
      else if (dayLimit > 0 && parts * toMinutes(form[key]) > dayLimit) {
        errors[key] = 'Não pode ser superior ao máximo de horas por dia.'
      }
    })
  }
  Object.entries(form.turns).forEach(([buildingId, turns]) => {
    const error = turns.length ? turnsError(turns) : null
    if (error) errors[`turns-${buildingId}`] = error
  })
  return errors
}

function HoursField({ field, value, error, onChange, onBadInput }) {
  const id = `class-hours-${field.key}`
  const describedBy = [field.hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(' ')
  return (
    <div className="col-md-6">
      <label className="form-label" htmlFor={id}>{field.label}</label>
      <input
        id={id}
        className={`form-control${error ? ' is-invalid' : ''}`}
        type="number"
        min="0.5"
        step="0.5"
        value={value}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy || undefined}
        onChange={(event) => onChange(field.key, event.target.value)}
        // onChange is silent while the unreadable text keeps the value at ''.
        onInput={(event) => onBadInput(field.key, event.target.validity.badInput)}
      />
      {field.hint && <div id={`${id}-hint`} className="form-text">{field.hint}</div>}
      {error && <div id={`${id}-error`} className="invalid-feedback d-block" role="alert">{error}</div>}
    </div>
  )
}

function BuildingTurns({ building, showName, turns, error, onChange }) {
  const id = `lunch-turns-${building.id}`
  const changeTurn = (index, part, value) => onChange(
    turns.map((turn, position) => (position === index ? { ...turn, [part]: value } : turn)),
  )
  const addButton = useRef(null)
  const lastStart = useRef(null)
  // The pressed button can leave the page: the focus goes to the new turn or to the add button.
  const nextFocus = useRef(null)
  useEffect(() => {
    nextFocus.current?.current?.focus()
    nextFocus.current = null
  }, [turns.length])
  return (
    <fieldset className="mb-3" aria-describedby={error ? `${id}-error` : undefined}>
      <legend className={showName ? 'float-none fs-6 fw-semibold' : 'visually-hidden'}>
        {showName ? building.name : 'Turnos de almoço'}
      </legend>
      {turns.map((turn, index) => (
        <div key={index} className="row g-2 align-items-end mb-2">
          {[['start', 'Início'], ['end', 'Fim']].map(([part, label]) => (
            <div key={part} className="col-6 col-sm-4 col-lg-3">
              <label className="form-label" htmlFor={`${id}-${index}-${part}`}>{`${label} do turno ${index + 1}`}</label>
              <input
                ref={part === 'start' && index === turns.length - 1 ? lastStart : undefined}
                id={`${id}-${index}-${part}`}
                className={`form-control${error ? ' is-invalid' : ''}`}
                type="time"
                value={turn[part]}
                aria-invalid={Boolean(error)}
                aria-describedby={error ? `${id}-error` : undefined}
                onChange={(event) => changeTurn(index, part, event.target.value)}
              />
            </div>
          ))}
          <div className="col-auto">
            <button
              type="button"
              className="btn btn-outline-danger"
              aria-label={`Remover turno ${index + 1}`}
              onClick={() => {
                nextFocus.current = addButton
                onChange(turns.filter((_, position) => position !== index))
              }}
            >
              Remover
            </button>
          </div>
        </div>
      ))}
      {error && <div id={`${id}-error`} className="invalid-feedback d-block mb-2" role="alert">{error}</div>}
      {turns.length < MAX_TURNS && (
        <button
          ref={addButton}
          type="button"
          className="btn btn-outline-secondary"
          onClick={() => {
            nextFocus.current = lastStart
            onChange([...turns, { start: '', end: '' }])
          }}
        >
          Adicionar turno de almoço
        </button>
      )}
    </fieldset>
  )
}

export default function ClassHoursSection() {
  const { organization } = useOrganization()
  const settingsQuery = useClassHourSettings()
  const buildingsQuery = useBuildings()
  const updateMutation = useUpdateClassHourSettings()
  const [draft, setDraft] = useState(null)
  const [badInput, setBadInput] = useState({})

  if (settingsQuery.isLoading || buildingsQuery.isLoading) {
    return <div className="d-flex justify-content-center p-5" role="status">A carregar as horas das turmas…</div>
  }

  const loadError = settingsQuery.error || buildingsQuery.error
  if (loadError) {
    return <div className="alert alert-danger" role="alert">
      {getApiErrorMessage(loadError, 'Não foi possível carregar as horas das turmas.')}
    </div>
  }

  const saved = settingsQuery.data
  const buildings = buildingsQuery.data
  if (!saved || !buildings) return null

  const form = draft?.organizationId === organization?.id ? draft.form : toForm(saved)
  const errors = validate(form, badInput)
  const payload = toPayload(form, saved)
  const unchanged = JSON.stringify(payload) === JSON.stringify(toPayload(toForm(saved), saved))

  const change = (key, value) => {
    updateMutation.reset()
    setDraft({ organizationId: organization?.id, form: { ...form, [key]: value } })
  }

  const submit = (event) => {
    event.preventDefault()
    updateMutation.mutate(payload)
  }

  const field = (definition) => (
    <HoursField
      key={definition.key}
      field={definition}
      value={form[definition.key]}
      error={errors[definition.key]}
      onChange={change}
      onBadInput={(key, bad) => setBadInput((current) => ({ ...current, [key]: bad }))}
    />
  )

  return (
    <form noValidate onSubmit={submit}>
      <fieldset disabled={updateMutation.isPending}>
        <h2 className="h5">Limites por turma</h2>
        <div className="row g-3 mb-4">{LIMIT_FIELDS.map(field)}</div>

        <h2 className="h5">Dias curtos</h2>
        <div className="form-check form-switch mb-2">
          <input
            id="class-hours-short-day"
            className="form-check-input"
            type="checkbox"
            checked={form.short_day_enabled}
            aria-describedby="class-hours-short-day-hint"
            onChange={(event) => change('short_day_enabled', event.target.checked)}
          />
          <label className="form-check-label" htmlFor="class-hours-short-day">Evitar dias curtos</label>
        </div>
        <p id="class-hours-short-day-hint" className="text-body-secondary">
          No fim do ano, ou quando a turma não tem outras horas livres, pode ainda aparecer um dia mais curto, que fica indicado na proposta.
        </p>
        {form.short_day_enabled && <div className="row g-3">{SHORT_DAY_FIELDS.map(field)}</div>}

        <h2 className="h5 mt-4">Turnos de almoço</h2>
        <p className="text-body-secondary">
          Até dois turnos por edifício. Um edifício sem turnos mantém a janela de almoço da escola.
        </p>
        {buildings.map((building) => (
          <BuildingTurns
            key={building.id}
            building={building}
            showName={buildings.length >= 2}
            turns={form.turns[building.id] ?? []}
            error={errors[`turns-${building.id}`]}
            onChange={(turns) => change('turns', { ...form.turns, [building.id]: turns })}
          />
        ))}
      </fieldset>

      {updateMutation.isSuccess && (
        <div className="alert alert-success mt-4" role="status">
          Horas das turmas guardadas. A próxima geração ou atualização usa estes valores.
        </div>
      )}
      {updateMutation.isError && (
        <div className="alert alert-danger mt-4" role="alert">
          {getApiErrorMessage(updateMutation.error, 'Não foi possível guardar as horas das turmas.')}
        </div>
      )}

      <div className="d-flex justify-content-end mt-4">
        <button
          className="btn btn-primary"
          type="submit"
          disabled={unchanged || Object.keys(errors).length > 0 || updateMutation.isPending}
        >
          Guardar
        </button>
      </div>
    </form>
  )
}
