import { useRef, useState } from 'react'
import {
  CButton,
  CCol,
  CForm,
  CFormCheck,
  CFormFeedback,
  CFormInput,
  CFormSelect,
  CModalFooter,
  CRow,
} from '@coreui/react'
import { EMPTY_MODULE, normalizeModule } from '../../utils/subjectModules'
import { useRoomTypes } from '../../features/catalog/data'
import { TXT } from '../../utils/terminology'
import { EXTERNAL_CODE_LABEL, EXTERNAL_CODE_MAX_LENGTH, externalCodeChange } from '../../utils/externalCode'
import { BLOCK_ERROR_MESSAGES, blockErrorCode, TECHNOLOGICAL_BLOCK_DEFAULT } from '../../utils/subjectBlocks'
import FeedbackBanner from '../FeedbackBanner'

const SUBJECT_FEEDBACK_ID = 'subjectNameFeedback'
const MODULES_FEEDBACK_ID = 'subjectModulesFeedback'
const BLOCKS_FEEDBACK_ID = 'subjectBlocksFeedback'
const BLOCK_LIMITS = [
  ['block_min', 'Mínimo de horas seguidas'],
  ['block_max', 'Máximo de horas seguidas'],
  ['block_day_max', 'Máximo de horas por dia'],
]
const SETTING_FLAGS = ['is_technological', 'block_single_shift', 'is_concentrated', 'requires_computers']

const limitValue = (value) => (value === '' || value == null ? null : Number(value))

// Only what changed: a save never rewrites settings the user did not touch.
function settingChanges(subject, initialData) {
  const changes = {}
  BLOCK_LIMITS.forEach(([field]) => {
    const value = limitValue(subject[field])
    if (value !== (initialData?.[field] ?? null)) changes[field] = value
  })
  SETTING_FLAGS.forEach((field) => {
    if (subject[field] !== Boolean(initialData?.[field])) changes[field] = subject[field]
  })
  return changes
}

function createInitialSubject(initialData) {
  return {
    name: initialData?.name ?? '',
    room_type_id: initialData?.room_type?.id ?? initialData?.room_type_id ?? '',
    external_code: initialData?.external_code ?? '',
    ...Object.fromEntries(BLOCK_LIMITS.map(([field]) => [field, initialData?.[field] ?? ''])),
    ...Object.fromEntries(SETTING_FLAGS.map((field) => [field, Boolean(initialData?.[field])])),
    modules: (initialData?.modules ?? []).map((module) => normalizeModule(module)).filter(Boolean),
  }
}

const SubjectForm = ({ initialData, onSubmit, isLoading, onCancel, readOnly = false }) => {
  const { data: roomTypes = [], isLoading: roomTypesLoading, isError: roomTypesError, refetch } = useRoomTypes()
  const normalRoomType = roomTypes.find((roomType) => roomType.is_normal)
  const roomTypesUnavailable = !roomTypesLoading && (roomTypesError || !normalRoomType)
  const roomTypesErrorMessage = roomTypesError
    ? 'Não foi possível carregar os tipos de sala.'
    : !roomTypesLoading && !normalRoomType
      ? 'Não existem tipos de sala disponíveis.'
      : ''
  const [subject, setSubject] = useState(() => createInitialSubject(initialData))
  const [moduleDraft, setModuleDraft] = useState(EMPTY_MODULE)
  const [editingIndex, setEditingIndex] = useState(null)
  const [validation, setValidation] = useState(null)
  const subjectNameRef = useRef(null)
  const firstModuleRef = useRef(null)
  const firstBlockRef = useRef(null)
  const filledByTick = useRef([])
  const [saveError, setSaveError] = useState('')

  const updateSubject = (field, value) => {
    if (readOnly) return
    const next = { ...subject, [field]: value }
    setSubject(next)
    if (validation?.field === 'subject-name' && next.name.trim()) setValidation(null)
  }

  const updateBlock = (field, value) => {
    if (readOnly) return
    const next = { ...subject, [field]: value }
    if (field === 'is_technological' && value) {
      // Only empty limits are proposed; unticking takes back what the tick filled in.
      filledByTick.current = [
        ...BLOCK_LIMITS.map(([limit]) => limit).filter((limit) => next[limit] === ''),
        'block_single_shift',
      ]
      filledByTick.current.forEach((filled) => { next[filled] = TECHNOLOGICAL_BLOCK_DEFAULT[filled] })
    } else if (field === 'is_technological') {
      const initial = createInitialSubject(initialData)
      filledByTick.current.forEach((filled) => { next[filled] = initial[filled] })
      filledByTick.current = []
    }
    setSubject(next)
    if (validation?.field === 'blocks') setValidation(null)
  }

  const updateModule = (field, value) => {
    if (readOnly) return
    const next = { ...moduleDraft, [field]: value }
    setModuleDraft(next)
    if (validation?.field === 'modules' && normalizeModule(next)) setValidation(null)
  }

  const saveModule = () => {
    if (readOnly) return
    const normalized = normalizeModule(moduleDraft)
    if (!normalized) {
      setValidation({ message: 'Indique o nome e um número de horas válido para o módulo.', field: 'modules' })
      firstModuleRef.current?.focus()
      return
    }
    setSubject((current) => ({
      ...current,
      modules: editingIndex == null
        ? [...current.modules, normalized]
        : current.modules.map((module, index) => index === editingIndex
          ? { ...normalized, ...(module.id == null ? {} : { id: module.id }) }
          : module),
    }))
    setModuleDraft(EMPTY_MODULE)
    setEditingIndex(null)
    setValidation(null)
  }

  const startEditing = (index) => {
    if (readOnly) return
    const module = subject.modules[index]
    setModuleDraft({ name: module.name, code: module.code, hours_total: module.hours_total })
    setEditingIndex(index)
  }

  const cancelEditing = () => {
    setModuleDraft(EMPTY_MODULE)
    setEditingIndex(null)
  }

  const submit = async (event) => {
    event.preventDefault()
    if (readOnly || roomTypesLoading || roomTypesError || !normalRoomType) return
    const name = subject.name.trim()
    if (!name) {
      setValidation({ message: 'Nome da disciplina é obrigatório.', field: 'subject-name' })
      subjectNameRef.current?.focus()
      return
    }
    const blockCode = blockErrorCode(BLOCK_LIMITS.map(([field]) => limitValue(subject[field])))
    if (blockCode) {
      setValidation({ message: BLOCK_ERROR_MESSAGES[blockCode], field: 'blocks' })
      firstBlockRef.current?.focus()
      return
    }
    setSaveError('')
    const failure = await onSubmit({
      name,
      ...settingChanges(subject, initialData),
      ...externalCodeChange(subject.external_code, initialData?.external_code),
      room_type_id: Number(subject.room_type_id || normalRoomType.id),
      modules: subject.modules.map((module, order) => ({ ...module, order })),
    })
    if (failure) setSaveError(failure)
  }

  const blocksInvalid = validation?.field === 'blocks'
  const blockCheck = (field, label) => (
    <CFormCheck
      id={`subject-${field}`}
      label={label}
      checked={subject[field]}
      onChange={(event) => updateBlock(field, event.target.checked)}
      disabled={readOnly}
    />
  )

  const modulesInvalid = validation?.field === 'modules'
  const moduleInputProps = {
    invalid: modulesInvalid || undefined,
    'aria-invalid': modulesInvalid || undefined,
    'aria-describedby': modulesInvalid ? MODULES_FEEDBACK_ID : undefined,
  }

  const submitLabel = initialData ? TXT.SAVE_CHANGES : 'Criar disciplina'

  return (
    <CForm onSubmit={submit} noValidate>
      <fieldset className="mb-4">
        <legend className="h6 mb-3">Dados gerais</legend>
        <CRow className="g-3">
          <CCol md={8}>
            <CFormInput
              id="subject-name"
              label="Nome da disciplina"
              value={subject.name}
              onChange={(event) => updateSubject('name', event.target.value)}
              disabled={readOnly}
              required
              invalid={validation?.field === 'subject-name' || undefined}
              aria-invalid={validation?.field === 'subject-name' || undefined}
              aria-describedby={validation?.field === 'subject-name' ? SUBJECT_FEEDBACK_ID : undefined}
              ref={subjectNameRef}
            />
            {validation?.field === 'subject-name' && (
              <CFormFeedback id={SUBJECT_FEEDBACK_ID} invalid className="d-block" role="alert">{validation.message}</CFormFeedback>
            )}
          </CCol>
          <CCol md={6}>
            <CFormInput
              id="subject-external-code"
              label={EXTERNAL_CODE_LABEL}
              value={subject.external_code}
              onChange={(event) => updateSubject('external_code', event.target.value)}
              disabled={readOnly}
              maxLength={EXTERNAL_CODE_MAX_LENGTH}
              text="Opcional. Uma turma pode ter um código próprio."
            />
          </CCol>
          <CCol md={6}>
            <CFormSelect
              id="subject-room-type"
              label="Tipo de sala"
              value={String(subject.room_type_id || normalRoomType?.id || '')}
              onChange={(event) => updateSubject('room_type_id', event.target.value)}
              disabled={readOnly || roomTypesLoading || roomTypesUnavailable}
              required
              aria-invalid={roomTypesErrorMessage ? 'true' : undefined}
              aria-describedby={roomTypesLoading ? 'room-types-loading' : roomTypesErrorMessage ? 'room-types-error' : undefined}
            >
              {roomTypes.map((roomType) => <option key={roomType.id} value={roomType.id}>{roomType.name}</option>)}
            </CFormSelect>
            {roomTypesLoading && <div id="room-types-loading" role="status" aria-live="polite" className="form-text">A carregar tipos de sala…</div>}
            {roomTypesErrorMessage && (
              <div id="room-types-error">
                <CFormFeedback invalid className="d-block" role="alert">{roomTypesErrorMessage}</CFormFeedback>
                {roomTypesError && <CButton type="button" color="secondary" variant="outline" size="sm" onClick={() => refetch()}>Tentar novamente</CButton>}
              </div>
            )}
          </CCol>
          <CCol md={6}>
            <CFormCheck
              id="subject-requires-computers"
              label="Precisa de computadores"
              checked={subject.requires_computers}
              onChange={(event) => updateSubject('requires_computers', event.target.checked)}
              disabled={readOnly}
              aria-describedby="subject-requires-computers-help"
            />
            <div id="subject-requires-computers-help" className="form-text">Só fica em salas com computadores.</div>
          </CCol>
        </CRow>
      </fieldset>

      <fieldset className="mb-4" aria-describedby="subject-blocks-help">
        <legend className="h6 mb-3">Blocos de aulas</legend>
        {blockCheck('is_technological', 'Disciplina tecnológica')}
        <CRow className="g-3 my-0">
          {BLOCK_LIMITS.map(([field, label], index) => (
            <CCol md={4} key={field}>
              <CFormInput
                id={`subject-${field}`}
                label={label}
                type="number"
                min={1}
                max={12}
                placeholder="Sem limite"
                value={subject[field]}
                onChange={(event) => updateBlock(field, event.target.value)}
                disabled={readOnly}
                ref={index === 0 ? firstBlockRef : undefined}
                invalid={blocksInvalid || undefined}
                aria-invalid={blocksInvalid || undefined}
                aria-describedby={blocksInvalid ? BLOCKS_FEEDBACK_ID : undefined}
              />
            </CCol>
          ))}
        </CRow>
        {blocksInvalid && (
          <CFormFeedback id={BLOCKS_FEEDBACK_ID} invalid className="d-block" role="alert">{validation.message}</CFormFeedback>
        )}
        <div id="subject-blocks-help" className="form-text mb-2">O mínimo cede quando não há outra forma de dar as horas; o máximo nunca.</div>
        {blockCheck('block_single_shift', 'Num só turno (manhã ou tarde)')}
        {blockCheck('is_concentrated', 'Concentrada: acabar numa turma antes de começar na seguinte, com o mesmo professor')}
      </fieldset>

      <fieldset>
        <legend className="h6 mb-3">Módulos</legend>
        {!readOnly && <CRow className="g-2 align-items-end">
          <CCol md={4}><CFormInput id="subject-module-name" label="Nome do módulo" value={moduleDraft.name} onChange={(event) => updateModule('name', event.target.value)} ref={firstModuleRef} {...moduleInputProps} /></CCol>
          <CCol md={3}><CFormInput id="subject-module-code" label="Código UFCD" value={moduleDraft.code} onChange={(event) => updateModule('code', event.target.value)} {...moduleInputProps} /></CCol>
          <CCol md={2}><CFormInput id="subject-module-hours" label="Horas" type="number" min={1} value={moduleDraft.hours_total} onChange={(event) => updateModule('hours_total', event.target.value)} {...moduleInputProps} /></CCol>
          <CCol md={3} className="d-grid"><CButton type="button" color="secondary" variant="outline" onClick={saveModule}>{editingIndex == null ? 'Adicionar' : 'Guardar'}</CButton></CCol>
        </CRow>}
        {modulesInvalid && (
          <CFormFeedback id={MODULES_FEEDBACK_ID} invalid className="d-block" role="alert">{validation.message}</CFormFeedback>
        )}
        {editingIndex != null && <CButton type="button" color="secondary" variant="outline" size="sm" className="mt-2" onClick={cancelEditing}>Cancelar edição</CButton>}

        <div className="mt-3 d-grid gap-2">
          {subject.modules.map((module, index) => (
            <div key={module.id ?? `${module.name}-${index}`} className="module-item-card d-flex justify-content-between align-items-center">
              <span className="me-2 text-break" style={{ minWidth: 0 }}><strong>{module.name}</strong> · <small className="text-muted">{module.code || 'Sem código'}</small> · <strong>{module.hours_total}h</strong></span>
              {!readOnly && <div className="d-flex align-items-center flex-shrink-0 text-nowrap">
                <CButton type="button" color="primary" variant="ghost" size="sm" aria-label={`Editar ${module.name}`} onClick={() => startEditing(index)}>Editar</CButton>
                <CButton type="button" color="danger" variant="ghost" size="sm" aria-label={`Remover ${module.name}`} onClick={() => setSubject((current) => ({ ...current, modules: current.modules.filter((_, moduleIndex) => moduleIndex !== index) }))}>Remover</CButton>
              </div>}
            </div>
          ))}
        </div>
      </fieldset>

      {saveError && <div className="mt-3"><FeedbackBanner tone="danger">{saveError}</FeedbackBanner></div>}

      <CModalFooter className="px-0 mt-4 border-0 pb-0">
        <CButton type="button" color="secondary" variant="outline" onClick={onCancel} disabled={isLoading}>{readOnly ? TXT.CLOSE : TXT.CANCEL}</CButton>
        {!readOnly && <CButton type="submit" color="primary" disabled={isLoading || roomTypesLoading || roomTypesUnavailable}>{isLoading ? TXT.SAVING : submitLabel}</CButton>}
      </CModalFooter>
    </CForm>
  )
}

export default SubjectForm
