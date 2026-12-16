import { useState } from 'react'
import { CButton, CFormFeedback, CFormInput, CFormSelect } from '@coreui/react'
import {
  buildModuleEdits,
  draftOf,
  draftsOf,
  hoursAreValid,
  initialOrderIds,
  orderedIds,
  selectedModulesInOrder,
} from './moduleValues'

const formatHours = (hours) => Number((Number(hours) || 0).toFixed(1))

const teacherIssue = (module) => {
  if (module.teacher_id == null) return 'Sem professor'
  return module.teacher_is_active === false ? 'Sem professor ativo' : ''
}

const readOnlyText = (module) => (
  [module.teacher_name, `${formatHours(module.hours_total)} h`].filter(Boolean).join(' · ')
)

const ModuleRow = ({
  module, draft, subject, eligibleTeachers, canEdit, disabled, jointNote, ordering, onDraft, onReset, onMove,
}) => {
  const issue = teacherIssue(module)
  const hoursInvalid = !hoursAreValid(draft.hours)
  const hoursErrorId = `module-hours-error-${module.id}`
  const ownTeacherMissing = module.own_teacher_id != null
    && !eligibleTeachers.some((teacher) => teacher.id === module.own_teacher_id)
  const hasDraftValue = draft.teacher !== '' || draft.hours !== ''
  return (
    <div data-module-row className="py-2 border-top">
      <div className="d-flex flex-wrap align-items-center gap-2">
        {module.code && <span className="text-muted">{module.code}</span>}
        <span className="fw-medium">{module.name}</span>
        {issue && <span className="text-warning">{issue}</span>}
        {!canEdit && <span className="text-muted">{readOnlyText(module)}</span>}
      </div>
      {canEdit && (
        <div className="row g-2 mt-1 align-items-start">
          <div className="col-12 col-md-5">
            <CFormSelect
              size="sm"
              aria-label={`Professor de ${module.name}`}
              value={draft.teacher}
              disabled={disabled}
              onChange={(event) => onDraft(module.id, { teacher: event.target.value })}
            >
              <option value="">
                {`Professor da disciplina (${subject.teacher_name || 'nenhum'})`}
              </option>
              {ownTeacherMissing && (
                <option value={module.own_teacher_id}>{`${module.teacher_name} (já não leciona)`}</option>
              )}
              {eligibleTeachers.map((teacher) => (
                <option key={teacher.id} value={teacher.id}>{teacher.name}</option>
              ))}
            </CFormSelect>
          </div>
          <div className="col-6 col-md-3">
            <div className="input-group input-group-sm">
              <CFormInput
                type="number"
                size="sm"
                min="0"
                step="any"
                aria-label={`Horas de ${module.name}`}
                placeholder={String(formatHours(module.catalogue_hours_total))}
                value={draft.hours}
                disabled={disabled}
                invalid={hoursInvalid}
                aria-describedby={hoursInvalid ? hoursErrorId : undefined}
                onChange={(event) => onDraft(module.id, { hours: event.target.value })}
              />
              <span className="input-group-text">h</span>
            </div>
            {hoursInvalid && (
              <CFormFeedback id={hoursErrorId} invalid className="d-block">Indique horas acima de zero.</CFormFeedback>
            )}
          </div>
          <div className="col-auto d-flex gap-1">
            {ordering && (
              <>
                <CButton type="button" size="sm" color="secondary" variant="outline" disabled={disabled}
                  aria-label={`Subir ${module.name}`} onClick={() => onMove(module.id, -1)}>↑</CButton>
                <CButton type="button" size="sm" color="secondary" variant="outline" disabled={disabled}
                  aria-label={`Descer ${module.name}`} onClick={() => onMove(module.id, 1)}>↓</CButton>
              </>
            )}
            {hasDraftValue && (
              <CButton type="button" size="sm" color="link" disabled={disabled}
                aria-label={`Repor valores herdados de ${module.name}`} onClick={() => onReset(module.id)}>
                Repor
              </CButton>
            )}
          </div>
        </div>
      )}
      {jointNote && <div className="text-muted mt-1" style={{ fontSize: '0.8rem' }}>{jointNote}</div>}
    </div>
  )
}

/**
 * Teacher, hours and order of each selected module of a class subject. It stays closed
 * until the user opens it. An empty value inherits the teacher of the subject, the
 * catalogue hours or the catalogue order.
 */
const ModuleValuesEditor = ({
  subject, modules, eligibleTeachers, jointModuleIds, jointOtherNames, canEdit, isSaving, error, onSave,
}) => {
  const selected = selectedModulesInOrder(modules)
  const [open, setOpen] = useState(false)
  const [drafts, setDrafts] = useState({})
  const [orderIds, setOrderIds] = useState(null)
  const panelId = `class-subject-values-${subject.subject_id}`

  if (selected.length === 0) return null

  const openEditor = () => {
    setDrafts(draftsOf(selected))
    setOrderIds(initialOrderIds(selected))
    setOpen(true)
  }
  const currentIds = orderedIds(orderIds, selected)
  const rows = currentIds ? currentIds.map((id) => selected.find((module) => module.id === id)) : selected
  const edits = open ? buildModuleEdits(selected, drafts, currentIds) : []
  const hoursOk = selected.every((module) => hoursAreValid(draftOf(drafts, module).hours))
  const hasOwnOrder = currentIds !== null
  const changeDraft = (moduleId, change) => setDrafts((current) => ({
    ...current,
    [moduleId]: { ...draftOf(current, selected.find((module) => module.id === moduleId)), ...change },
  }))
  const moveModule = (moduleId, step) => {
    const from = currentIds.indexOf(moduleId)
    const to = from + step
    if (to < 0 || to >= currentIds.length) return
    const next = [...currentIds]
    next[from] = currentIds[to]
    next[to] = moduleId
    setOrderIds(next)
  }

  return (
    <div className="mt-2">
      <CButton
        type="button"
        color="link"
        size="sm"
        className="p-0 text-decoration-none"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => (open ? setOpen(false) : openEditor())}
      >
        Professor, horas e ordem por módulo
      </CButton>
      {open && (
        <div id={panelId} className="mt-2">
          {canEdit && (
            <p className="text-muted mb-1" style={{ fontSize: '0.85rem' }}>
              Campo vazio usa o professor da disciplina e as horas do catálogo.
            </p>
          )}
          {rows.map((module) => (
            <ModuleRow
              key={module.id}
              module={module}
              draft={draftOf(drafts, module)}
              subject={subject}
              eligibleTeachers={eligibleTeachers}
              canEdit={canEdit}
              disabled={isSaving}
              ordering={canEdit && hasOwnOrder}
              jointNote={jointModuleIds.has(module.id) && jointOtherNames ? `Aula conjunta: vale para ${jointOtherNames}.` : ''}
              onDraft={changeDraft}
              onReset={(moduleId) => changeDraft(moduleId, { teacher: '', hours: '' })}
              onMove={moveModule}
            />
          ))}
          {canEdit && (
            <div className="d-flex flex-wrap align-items-center gap-2 mt-2">
              <CButton type="button" size="sm" color="secondary" variant="outline" disabled={isSaving}
                onClick={() => setOrderIds(hasOwnOrder ? null : selected.map((module) => module.id))}>
                {hasOwnOrder ? 'Voltar à ordem do catálogo' : 'Definir a ordem nesta turma'}
              </CButton>
              <CButton type="button" size="sm" color="primary" disabled={isSaving || !hoursOk || edits.length === 0}
                onClick={() => onSave(edits, () => setOpen(false))}>
                Guardar módulos
              </CButton>
              <CButton type="button" size="sm" color="secondary" variant="ghost" disabled={isSaving}
                onClick={() => setOpen(false)}>
                Cancelar
              </CButton>
            </div>
          )}
          {error && <CFormFeedback invalid className="d-block mt-1" role="alert">{error}</CFormFeedback>}
        </div>
      )}
    </div>
  )
}

export default ModuleValuesEditor
