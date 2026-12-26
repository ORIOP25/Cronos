import { useState } from 'react'
import { TXT } from '../../utils/terminology'
import { toast } from 'react-hot-toast'
import {
  CForm, CFormFeedback, CRow, CCol, CFormInput, CButton, CModalFooter, CFormSelect
} from '@coreui/react'
import { portugueseValidityProps } from '../../utils/formValidity'
import { useBuildings, useCourses, useCreateRoomType, useRoomTypes } from '../../features/catalog/data'
import RoomTypesModal from '../RoomTypesModal'
import { getRoomTypeErrorMessage, ROOM_TYPE_NAME_MESSAGE } from '../../utils/apiErrors'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import { EXTERNAL_CODE_LABEL, EXTERNAL_CODE_MAX_LENGTH, externalCodeChange } from '../../utils/externalCode'
import CheckList from '../CheckList'

const RoomForm = ({ initialData, onSubmit, isLoading, onCancel }) => {
  const { data: roomTypes = [], isLoading: roomTypesLoading, isError: roomTypesError, refetch } = useRoomTypes()
  const { data: buildings = [] } = useBuildings()
  const coursesQuery = useCourses()
  const courses = coursesQuery.data ?? []
  const multiBuilding = buildings.length >= 2
  const createType = useCreateRoomType()
  const attemptScope = useAttemptScope()
  const [addingType, setAddingType] = useState(false)
  const [typeName, setTypeName] = useState('')
  const [typeError, setTypeError] = useState('')
  const [createdType, setCreatedType] = useState(null)
  const [managingTypes, setManagingTypes] = useState(false)
  const availableTypes = createdType && !roomTypes.some((type) => type.id === createdType.id) ? [...roomTypes, createdType] : roomTypes

  const addType = async () => {
    const name = typeName.trim()
    if (!name || name.length > 60) {
      setTypeError(ROOM_TYPE_NAME_MESSAGE)
      document.getElementById('room-new-type')?.focus()
      return
    }
    const attempt = attemptScope.capture()
    setTypeError('')
    try {
      const roomType = await createType.mutateAsync({ name })
      if (!attemptScope.isCurrent(attempt)) return
      setCreatedType(roomType)
      setFormData((current) => ({ ...current, room_type_id: roomType.id }))
      setAddingType(false)
      setTypeName('')
      toast.success('Tipo de sala criado.')
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setTypeError(getRoomTypeErrorMessage(failure))
    }
  }
  const normalRoomType = roomTypes.find((roomType) => roomType.is_normal)
  const roomTypesUnavailable = !roomTypesLoading && (roomTypesError || !normalRoomType)
  const roomTypesErrorMessage = roomTypesError
    ? 'Não foi possível carregar os tipos de sala.'
    : !roomTypesLoading && !normalRoomType
      ? 'Não existem tipos de sala disponíveis.'
      : ''
  const [formData, setFormData] = useState(() => ({
    name: initialData?.name || '',
    room_type_id: initialData?.room_type?.id ?? initialData?.room_type_id ?? '',
    capacity: initialData?.capacity || 30,
    computers: initialData?.computers ?? 0,
    course_ids: initialData?.course_ids ?? [],
    external_code: initialData?.external_code ?? '',
    building_id: initialData?.building_id ?? '',
  }))
  const [error, setError] = useState('')
  const selectedRoomTypeId = availableTypes.find((type) => type.id === Number(formData.room_type_id))?.id ?? normalRoomType?.id ?? ''
  const selectedBuildingId = formData.building_id === ''
    ? String(initialData?.building_id ?? buildings[0]?.id ?? '')
    : String(formData.building_id)

  const handleChange = (e) => {
    const { name, value } = e.target
    setError('')
    setFormData(prev => ({
      ...prev,
      [name]: ['capacity', 'computers'].includes(name) && value !== '' ? Number(value) : value,
    }))
  }
  const handleCoursesChange = (courseIds) => {
    setError('')
    setFormData((previous) => ({ ...previous, course_ids: courseIds }))
  }
  const courseItems = [
    ...courses.map((course) => ({ id: course.id, name: course.name })),
    ...formData.course_ids
      .filter((courseId) => !courses.some((course) => course.id === courseId))
      .map((courseId) => ({ id: courseId, name: `Curso ${courseId} (arquivado)` })),
  ]

  const handleSubmit = (e) => {
    e.preventDefault()
    if (roomTypesLoading || roomTypesError || !normalRoomType || createType.isPending || addingType) return
    const name = String(formData.name ?? '').trim()
    if (!name) {
      setError('Nome da sala é obrigatório.')
      document.getElementById('room-name')?.focus()
      return
    }
    const { external_code: externalCode, building_id: _buildingId, ...fields } = formData
    onSubmit({
      ...fields,
      ...externalCodeChange(externalCode, initialData?.external_code),
      name,
      room_type_id: Number(selectedRoomTypeId),
      capacity: Number(formData.capacity),
      computers: Number(formData.computers) || 0,
      course_ids: formData.course_ids.map(Number),
      ...(multiBuilding ? { building_id: Number(selectedBuildingId) } : {}),
    })
  }

  let submitLabel = 'Criar sala'
  if (isLoading) submitLabel = TXT.SAVING
  else if (initialData) submitLabel = TXT.SAVE_CHANGES

  return (
    <>
    <CForm onSubmit={handleSubmit} className={managingTypes ? 'd-none' : undefined}>
      <CRow className="g-3">
        <CCol md={8}>
          <CFormInput
            id="room-name"
            type="text"
            label="Nome da sala"
            name="name"
            value={formData.name}
            onChange={handleChange}
            required
            placeholder="Ex: C4, Lab Química"
            invalid={Boolean(error)}
            aria-invalid={Boolean(error) || undefined}
            aria-describedby={error ? 'room-form-error' : undefined}
            {...portugueseValidityProps}
          />
          {error && <CFormFeedback id="room-form-error" invalid className="d-block" role="alert">{error}</CFormFeedback>}
        </CCol>
        
        <CCol md={4}>
          <CFormInput
            id="room-capacity"
            type="number"
            label="Lotação"
            name="capacity"
            value={formData.capacity}
            onChange={handleChange}
            min="1"
            required
            {...portugueseValidityProps}
          />
        </CCol>

        <CCol md={4}>
          <CFormInput
            id="room-computers"
            type="number"
            label="Computadores"
            name="computers"
            value={formData.computers}
            onChange={handleChange}
            min="0"
            step="1"
            required
            {...portugueseValidityProps}
          />
        </CCol>

        {courseItems.length > 0 && (
          <CCol md={12}>
            <CheckList
              legend="Cursos com preferência nesta sala"
              items={courseItems}
              list={coursesQuery}
              selected={formData.course_ids}
              onChange={handleCoursesChange}
              disabled={isLoading}
            />
          </CCol>
        )}

        {multiBuilding && (
          <CCol md={12}>
            <CFormSelect
              id="room-building"
              label="Edifício"
              name="building_id"
              value={selectedBuildingId}
              onChange={handleChange}
              required
            >
              {buildings.map((building) => (
                <option key={building.id} value={building.id}>{building.name}</option>
              ))}
            </CFormSelect>
          </CCol>
        )}

        <CCol md={12}>
          <CFormInput
            id="room-external-code"
            type="text"
            label={EXTERNAL_CODE_LABEL}
            name="external_code"
            value={formData.external_code}
            onChange={handleChange}
            maxLength={EXTERNAL_CODE_MAX_LENGTH}
            text="Opcional. O código desta sala no eSchooling."
          />
        </CCol>

        <CCol md={12}>
          <CFormSelect
            id="room-type"
            label="Tipo de sala"
            name="room_type_id"
            value={String(selectedRoomTypeId)}
            onChange={handleChange}
            disabled={roomTypesLoading || roomTypesUnavailable}
            required
            aria-invalid={roomTypesErrorMessage ? 'true' : undefined}
            aria-describedby={roomTypesLoading ? 'room-types-loading' : roomTypesErrorMessage ? 'room-types-error' : undefined}
          >
            {availableTypes.map((roomType) => <option key={roomType.id} value={roomType.id}>{roomType.name}</option>)}
          </CFormSelect>
          <div className="d-flex gap-3 mt-1">
            <CButton type="button" color="link" className="p-0" disabled={isLoading || roomTypesLoading || createType.isPending} onClick={() => setAddingType(true)}>Adicionar tipo de sala</CButton>
            <CButton type="button" color="link" className="p-0" disabled={isLoading || createType.isPending} onClick={() => { setCreatedType(null); setManagingTypes(true) }}>Gerir tipos existentes</CButton>
          </div>
          {addingType && <div className="mt-3">
            <CFormInput id="room-new-type" label="Nome do novo tipo" value={typeName} autoFocus disabled={createType.isPending} onChange={(event) => { setTypeName(event.target.value); setTypeError('') }} aria-invalid={Boolean(typeError)} aria-describedby={typeError ? 'room-new-type-error' : undefined} onKeyDown={(event) => { if (event.key === 'Enter') { event.preventDefault(); void addType() } }} />
            {typeError && <div id="room-new-type-error" className="invalid-feedback d-block" role="alert">{typeError}</div>}
            <div className="d-flex gap-2 mt-2">
              <CButton type="button" color="primary" disabled={createType.isPending} onClick={() => void addType()}>{createType.isPending ? 'A criar…' : 'Criar tipo de sala'}</CButton>
              <CButton type="button" color="secondary" variant="outline" disabled={createType.isPending} onClick={() => { setAddingType(false); setTypeError('') }}>Cancelar tipo</CButton>
            </div>
          </div>}
          {roomTypesLoading && <div id="room-types-loading" role="status" aria-live="polite" className="form-text">A carregar tipos de sala…</div>}
          {roomTypesErrorMessage && (
            <div id="room-types-error">
              <CFormFeedback invalid className="d-block" role="alert">{roomTypesErrorMessage}</CFormFeedback>
              {roomTypesError && <CButton type="button" color="secondary" variant="outline" size="sm" onClick={() => refetch()}>Tentar novamente</CButton>}
            </div>
          )}
        </CCol>
      </CRow>

      <CModalFooter className="px-0 mt-4 border-0 pb-0">
        <CButton type="button" color="secondary" variant="outline" onClick={onCancel} disabled={isLoading}>
          Cancelar
        </CButton>
        <CButton color="primary" type="submit" disabled={isLoading || roomTypesLoading || roomTypesUnavailable || createType.isPending || addingType}>
          {submitLabel}
        </CButton>
      </CModalFooter>
    </CForm>
    {managingTypes && <RoomTypesModal embedded onClose={() => { setManagingTypes(false); document.getElementById('room-type')?.focus() }} />}
    </>
  )
}

export default RoomForm
