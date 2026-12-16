// Own teacher, hours and order of the modules of a class. An empty value inherits.

export const hasOwnValues = (module) => (
  module.own_teacher_id != null || module.own_required_minutes != null || module.own_order != null
)

export const hoursFromMinutes = (minutes) => (minutes == null ? '' : String(minutes / 60))

const minutesFromHours = (text) => (text === '' ? null : Math.round(Number(text) * 60))

export const hoursAreValid = (text) => text === '' || minutesFromHours(text) > 0

const byOrder = (modules) => [...modules].sort((a, b) => a.order - b.order || a.id - b.id)

export const selectedModulesInOrder = (modules) => byOrder(modules.filter((module) => module.selected))

export const draftsOf = (selected) => Object.fromEntries(selected.map((module) => [
  module.id,
  { teacher: module.own_teacher_id == null ? '' : String(module.own_teacher_id), hours: hoursFromMinutes(module.own_required_minutes) },
]))

/** The draft of a module, or its own values when it was ticked after the editor opened. */
export const draftOf = (drafts, module) => drafts[module.id] ?? draftsOf([module])[module.id]

/**
 * The own order of the editor against the modules selected now: a module unticked since
 * the editor opened leaves it and a module ticked since then goes last. Null keeps the
 * catalogue order.
 */
export const orderedIds = (orderIds, selected) => {
  if (orderIds === null) return null
  const ids = selected.map((module) => module.id)
  return [...orderIds.filter((id) => ids.includes(id)), ...ids.filter((id) => !orderIds.includes(id))]
}

/** The ids in the own order of the class, or null when the class keeps the catalogue order. */
export const initialOrderIds = (selected) => (
  selected.some((module) => module.own_order != null) ? selected.map((module) => module.id) : null
)

/**
 * The `modules` of the update: only the fields that differ from the own values of the
 * class. A cleared field is null and goes back to the inherited value. The own order is
 * sent for every selected module or for none (W18).
 */
export function buildModuleEdits(selected, drafts, orderIds) {
  return selected.flatMap((module) => {
    const draft = draftOf(drafts, module)
    const fields = {}
    const teacherId = draft.teacher === '' ? null : Number(draft.teacher)
    if (teacherId !== (module.own_teacher_id ?? null)) fields.teacher_id = teacherId
    const minutes = minutesFromHours(draft.hours)
    if (minutes !== (module.own_required_minutes ?? null)) fields.required_minutes = minutes
    if (orderIds) {
      const position = orderIds.indexOf(module.id)
      if (position !== (module.own_order ?? null)) fields.order = position
    } else if (module.own_order != null) {
      fields.order = null
    }
    return Object.keys(fields).length > 0 ? [{ module_id: module.id, ...fields }] : []
  })
}
