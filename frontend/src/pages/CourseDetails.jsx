import { useState, useMemo, useCallback } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import {
  CCard, CCardBody, CCardHeader, CCol, CRow, CButton,
  CBadge, CSpinner, CFormInput, CFormSelect,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import {
  cilArrowLeft, cilPencil, cilSave, cilTrash,
  cilPeople, cilPlus,
} from '@coreui/icons'
import { toast } from 'react-hot-toast'
import FeedbackBanner from '../components/FeedbackBanner'
import { BulkRemovalActions, BulkSelectionCheckbox } from '../components/BulkRemoval'
import { useBulkRemoval } from '../hooks/useBulkRemoval'
import GenericModalForm from '../components/GenericModalForm'
import ClassInCourseForm from '../components/Forms/ClassInCourseForm'
import ConfirmationModal from '../components/ConfirmationModal'
import { getApiErrorMessage } from '../utils/apiErrors'
import { TXT } from '../utils/terminology'
import { formatGradeLevel } from '../utils/presentation'
import { useAttemptScope } from '../hooks/useAttemptScope'

import {
  useCourseDetails,
  useUpdateCourse,
  useDeleteCourse,
  useCreateCourseClass,
  useUpdateCourseClass,
  useDeleteCourseClass,
} from '../features/catalog/data'
import Breadcrumbs from '../components/Breadcrumbs'
import { useTeachers } from '../features/members/data'

// ==========================================
//  HELPER: Linha de turma (grade_level agrupado)
// ==========================================
const ClassRow = ({ cls, onNavigate, onEdit, onDelete, bulk, selectedIds, navigationDisabled = false, canEdit = true, canDelete = true }) => {
  const yearLabel = `${cls.start_year}/${cls.end_year}`
  const handleRowClick = (event) => {
    if (navigationDisabled || event.target.closest('button, a, input, label')) return
    onNavigate(cls)
  }

  return (
    <div
      className={`compact-row d-flex justify-content-between align-items-center gap-3 flex-wrap${selectedIds.has(cls.id) ? ' bulk-selected' : ''}`}
      onClick={handleRowClick}
      style={navigationDisabled ? undefined : { cursor: 'pointer' }}
    >
          <div className="d-flex align-items-center gap-2 bulk-record-label">
          {canDelete && <BulkSelectionCheckbox label={`Selecionar ${cls.name}`} checked={selectedIds.has(cls.id)} onChange={() => bulk.toggle(cls.id)} disabled={bulk.pending} />}
          <div>
            <button
              type="button"
              className="btn btn-link p-0 text-start text-decoration-none"
              onClick={() => onNavigate(cls)}
              disabled={navigationDisabled}
              aria-label={`Abrir turma ${cls.name}`}
            >
              <h6 className="mb-0 fw-bold">{cls.name}</h6>
            </button>
            <small className="d-block text-muted">{formatGradeLevel(cls.grade_level)} · {yearLabel} · {cls.size} alunos</small>
          </div>
          </div>
          <div className="d-flex align-items-center gap-1">
            {canEdit && <CButton
              size="sm"
              color="primary" variant="ghost"
              className="d-flex align-items-center gap-1"
              onClick={() => onEdit(cls)}
              aria-label={`Editar ${cls.name}`}
              data-tutorial-target={`edit-class-${cls.id}`}
            >
              <CIcon icon={cilPencil} size="sm" />
            </CButton>}
            {canDelete && <CButton
              size="sm"
              color="danger"
              variant="ghost"
              onClick={() => onDelete(cls)}
              aria-label={`Remover ${cls.name}`}
            >
              <CIcon icon={cilTrash} size="sm" />
            </CButton>}
          </div>
    </div>
  )
}

// ==========================================
//  COMPONENT PRINCIPAL: CourseDetails
// ==========================================
const CourseDetails = ({ courseIdOverride, readOnly = false, allowedActions, navigationDisabled = false }) => {
  const { id } = useParams()
  const navigate = useNavigate()
  const courseId = Number(courseIdOverride ?? id)
  const isTutorial = Array.isArray(allowedActions)
  const canUpdateClass = !readOnly && (!isTutorial || allowedActions.includes('UPDATE_CLASS'))
  const canEditCourse = !readOnly && !isTutorial
  const canCreateClass = !readOnly && !isTutorial
  const canDelete = !readOnly && !isTutorial

  // --- DATA ---
  const { data: course, isLoading, error } = useCourseDetails(courseId)
  const { data: teachers = [] } = useTeachers()
  const updateCourse = useUpdateCourse()
  const deleteCourse = useDeleteCourse()
  const createCourseClass = useCreateCourseClass()
  const updateCourseClass = useUpdateCourseClass()
  const deleteCourseClass = useDeleteCourseClass()
  const attemptScope = useAttemptScope()
  const bulk = useBulkRemoval(canDelete ? (course?.classes || []) : [], (classId) => deleteCourseClass.mutateAsync({ courseId, classId }))
  const selectedClassIds = useMemo(() => new Set(bulk.selected), [bulk.selected])

  // --- STATE: Edição do header ---
  const [editingHeader, setEditingHeader] = useState(false)
  const [headerForm, setHeaderForm] = useState({ name: '', abbreviation: '', directorTeacherId: '' })
  const [classModalVisible, setClassModalVisible] = useState(false)
  const [selectedClass, setSelectedClass] = useState(null)
  const [deleteConfirmation, setDeleteConfirmation] = useState(null)

  // --- MEMOIZED: Turmas agrupadas por grade_level ---
  // eslint-disable-next-line react-hooks/preserve-manual-memoization
  const classGroups = useMemo(() => {
    if (!course?.classes) return {}
    const groups = {}
    for (const cls of course.classes) {
      const grade = cls.grade_level || 0
      if (!groups[grade]) groups[grade] = []
      groups[grade].push(cls)
    }
    // Ordenar turmas dentro de cada grupo por start_year (mais recente primeiro)
    for (const grade of Object.keys(groups)) {
      groups[grade].sort((a, b) => b.start_year - a.start_year)
    }
    return groups
    }, [course?.classes])

  const sortedGrades = useMemo(
    () => Object.keys(classGroups).map(Number).sort((a, b) => a - b),
    [classGroups]
  )

  // ==========================================
  //  HANDLERS
  // ==========================================

  const startEditHeader = useCallback(() => {
    if (!canEditCourse) return
    setHeaderForm({
      name: course.name,
      abbreviation: course.abbreviation,
      directorTeacherId: course.director_teacher_id != null ? String(course.director_teacher_id) : '',
    })
    setEditingHeader(true)
  }, [canEditCourse, course])

  const cancelEditHeader = () => setEditingHeader(false)

  const headerInvalid = !headerForm.name.trim() || !headerForm.abbreviation.trim()

  const saveHeader = () => {
    // Validação básica client-side
    const trimName = headerForm.name.trim()
    const trimAbbr = headerForm.abbreviation.trim()
    if (!trimName || !trimAbbr) return

    const nextDirectorId = headerForm.directorTeacherId === ''
      ? null
      : Number(headerForm.directorTeacherId)
    const currentDirectorId = course.director_teacher_id ?? null
    const data = {
      name: trimName,
      abbreviation: trimAbbr,
      ...(nextDirectorId === currentDirectorId ? {} : { director_teacher_id: nextDirectorId }),
    }

    updateCourse.mutate(
      { courseId, data },
      attemptScope.guard({
        onSuccess: () => {
          setEditingHeader(false)
          toast.success('Curso atualizado.')
        },
        onError: (error) => toast.error(getApiErrorMessage(error, 'Não foi possível guardar as alterações. Tente novamente.')),
      })
    )
  }

  const handleDeleteCourse = () => {
    setDeleteConfirmation({ type: 'course' })
  }

  const handleClassClick = (cls) => {
    navigate(`/courses/${courseId}/classes/${cls.id}`)
  }

  const handleOpenCreateClass = () => {
    if (!canCreateClass) return
    setSelectedClass(null)
    setClassModalVisible(true)
  }

  const handleOpenEditClass = (cls) => {
    if (!canUpdateClass) return
    setSelectedClass(cls)
    setClassModalVisible(true)
  }

  const handleSubmitClass = (formData) => {
    if (selectedClass && canUpdateClass) {
      updateCourseClass.mutate(
        { courseId, classId: selectedClass.id, data: formData },
        attemptScope.guard({
          onSuccess: () => {
            setClassModalVisible(false)
            setSelectedClass(null)
            toast.success('Turma atualizada.')
          },
          onError: (error) => toast.error(getApiErrorMessage(error, 'Não foi possível guardar a turma. Tente novamente.')),
        })
      )
      return
    }

    if (!canCreateClass) return
    createCourseClass.mutate(
      { courseId, data: formData },
      attemptScope.guard({
        onSuccess: () => {
          setClassModalVisible(false)
          toast.success('Turma criada.')
        },
        onError: (error) => toast.error(getApiErrorMessage(error, 'Não foi possível criar a turma. Tente novamente.')),
      })
    )
  }

  const handleDeleteClass = (cls) => {
    setDeleteConfirmation({ type: 'class', classData: cls })
  }

  const handleConfirmDelete = () => {
    if (deleteConfirmation?.type === 'course') {
      deleteCourse.mutate(courseId, attemptScope.guard({
        onSuccess: () => { navigate('/courses') },
        onSettled: () => setDeleteConfirmation(null),
      }))
      return
    }

    if (deleteConfirmation?.type === 'class') {
      deleteCourseClass.mutate(
        { courseId, classId: deleteConfirmation.classData.id },
        attemptScope.guard({
          onSuccess: (data) => {
            toast.success(data?.remove_effect === 'archive' ? TXT.CLASS_ARCHIVED : TXT.CLASS_REMOVED)
          },
          onSettled: () => setDeleteConfirmation(null),
        })
      )
    }
  }

  const deleteMessage = deleteConfirmation?.type === 'class'
    ? `Remover a turma ${deleteConfirmation.classData.name}? As associações de configuração serão retiradas e o histórico (horários, sumários e progresso) será preservado. Se estiver no horário atual, a remoção é bloqueada.`
    : 'Remover este curso? As associações de configuração serão retiradas e o histórico será preservado. Remova primeiro as turmas atuais.'

  // ==========================================
  //  RENDER: Loading / Error
  // ==========================================

  if (isLoading) {
    return (
      <div className="py-4 text-center">
        <CSpinner color="primary" />
        <p className="text-muted mt-2">A carregar curso...</p>
      </div>
    )
  }

  if (error || !course) {
    return (
      <div>
        <div className="mb-3"><FeedbackBanner tone="danger">
          <strong>Erro:</strong> {getApiErrorMessage(error, 'Curso não encontrado.')}
        </FeedbackBanner></div>
        <CButton color="secondary" variant="outline" onClick={() => navigate('/courses')}>
          <CIcon icon={cilArrowLeft} className="me-1" /> Voltar aos Cursos
        </CButton>
      </div>
    )
  }

  // ==========================================
  //  RENDER: Page
  // ==========================================

  const directorOptions = teachers
    .filter((teacher) => teacher.is_active !== false)
    .sort((left, right) => left.name.localeCompare(right.name))
  if (
    course.director_teacher_id != null
    && !directorOptions.some((teacher) => teacher.id === course.director_teacher_id)
  ) {
    const currentDirector = teachers.find((teacher) => teacher.id === course.director_teacher_id)
    directorOptions.push(currentDirector ?? {
      id: course.director_teacher_id,
      name: `Professor ${course.director_teacher_id}`,
    })
  }
  const directorName = course.director_teacher_id == null
    ? null
    : teachers.find((teacher) => teacher.id === course.director_teacher_id)?.name
      ?? `Professor ${course.director_teacher_id}`

  return (
    <div>
      <Breadcrumbs items={[
        { label: 'Cursos', to: navigationDisabled ? undefined : '/courses' },
        { label: course?.name || 'Curso' },
      ]} />

      {/* ---- ALERTAS DE BLOQUEIOS PERSISTENTES ---- */}
      {deleteCourse.isError && (
        <div className="mb-3"><FeedbackBanner tone="danger">
          <strong>Não foi possível remover o curso:</strong>{' '}
          {getApiErrorMessage(deleteCourse.error, 'Não é possível remover este curso.')}
        </FeedbackBanner></div>
      )}
      {deleteCourseClass.isError && (
        <div className="mb-3"><FeedbackBanner tone="danger">
          <strong>Não foi possível remover a turma:</strong>{' '}
          {getApiErrorMessage(deleteCourseClass.error)}
        </FeedbackBanner></div>
      )}

      {/* ==== HEADER DO CURSO ==== */}
      <CCard className="mb-4 border-0 shadow-sm">
        <CCardBody>
          {editingHeader ? (
            /* --- MODO EDIÇÃO --- */
            <div>
              <CRow className="g-3 align-items-end">
                <CCol md={4}>
                  <label htmlFor="courseNameInput" className="form-label fw-semibold">Nome do curso</label>
                  <CFormInput
                    id="courseNameInput"
                    value={headerForm.name}
                    onChange={(e) => setHeaderForm(prev => ({ ...prev, name: e.target.value }))}
                    placeholder="Nome completo do curso"
                    autoFocus
                  />
                </CCol>
                <CCol md={2}>
                  <label htmlFor="courseAbbreviationInput" className="form-label fw-semibold">Sigla</label>
                  <CFormInput
                    id="courseAbbreviationInput"
                    value={headerForm.abbreviation}
                    onChange={(e) => setHeaderForm(prev => ({ ...prev, abbreviation: e.target.value }))}
                    placeholder="Ex: TGEI"
                    maxLength={10}
                  />
                </CCol>
                <CCol md={3}>
                  <CFormSelect
                    id="course-director"
                    label="Diretor de curso"
                    value={headerForm.directorTeacherId}
                    onChange={(e) => setHeaderForm(prev => ({ ...prev, directorTeacherId: e.target.value }))}
                  >
                    <option value="">Sem diretor</option>
                    {directorOptions.map(teacher => (
                      <option key={teacher.id} value={String(teacher.id)}>{teacher.name}</option>
                    ))}
                  </CFormSelect>
                </CCol>
                <CCol md={3} className="form-actions">
                  <CButton type="button" color="secondary" variant="outline" onClick={cancelEditHeader} disabled={updateCourse.isPending}>
                    Cancelar
                  </CButton>
                  <CButton
                    type="button"
                    color="primary"
                    onClick={saveHeader}
                    disabled={updateCourse.isPending || headerInvalid}
                  >
                    {updateCourse.isPending ? <CSpinner size="sm" /> : <CIcon icon={cilSave} className="me-1" />}
                    {TXT.SAVE_CHANGES}
                  </CButton>
                </CCol>
              </CRow>
            </div>
          ) : (
            /* --- MODO VISUALIZAÇÃO --- */
            <div className="d-flex justify-content-between align-items-center">
              <div>
                <div className="d-flex align-items-center gap-2 mb-1">
                  <h3 className="mb-0 fw-bold">{course.name}</h3>
                  <CBadge color="primary" shape="rounded-pill" style={{ fontSize: 'var(--cronos-text-small)' }}>
                    {course.abbreviation}
                  </CBadge>
                </div>
                <small className="text-muted">
                  {course.subjects?.length || 0} disciplinas · {course.classes?.length || 0} turmas
                </small>
                <div className="small text-muted">
                  {`Diretor de curso: ${directorName ?? 'Sem diretor'}`}
                </div>
              </div>
              <div className="d-flex gap-2">
                {canEditCourse && (
                  <CButton
                    type="button"
                    color="primary"
                    variant="outline"
                    size="sm"
                    className="d-flex align-items-center gap-1"
                    onClick={startEditHeader}
                    title="Editar nome, sigla e diretor"
                    aria-description="Altera o nome, a sigla e o diretor de curso."
                  >
                    <CIcon icon={cilPencil} size="sm" />
                    Editar
                  </CButton>
                )}
                {canDelete && <CButton type="button" color="danger" variant="ghost" size="sm" className="d-flex align-items-center" onClick={handleDeleteCourse} title="Remover curso" aria-label="Remover curso">
                  <CIcon icon={cilTrash} size="sm" />
                </CButton>}
              </div>
            </div>
          )}
        </CCardBody>
      </CCard>

      <CRow className="g-4">
        {/* ==== TURMAS ==== */}
        <CCol lg={12}>
          <CCard className="border-0 shadow-sm h-100">
            <CCardHeader className="bg-transparent d-flex align-items-center gap-2">
              {canDelete && (course.classes || []).length > 0 && (
                <BulkSelectionCheckbox label="Selecionar todas as turmas" checked={bulk.available.length === course.classes.length} mixed={bulk.available.length > 0 && bulk.available.length < course.classes.length} onChange={bulk.toggleAll} disabled={bulk.pending} />
              )}
              <CIcon icon={cilPeople} className="text-success" />
              <strong>Turmas</strong>
              <CButton
                color="primary"
                size="sm"
                className="ms-auto d-flex align-items-center gap-1"
                onClick={handleOpenCreateClass}
                disabled={!canCreateClass}
                data-tutorial-target="new-class"
              >
                <CIcon icon={cilPlus} size="sm" />
                Nova turma
              </CButton>
            </CCardHeader>
            <CCardBody>
              {canDelete && <BulkRemovalActions bulk={bulk} message="As associações serão retiradas e o histórico preservado. Turmas no horário atual podem estar bloqueadas." />}
              {(course.classes || []).length === 0 ? (
                <div className="text-muted text-center mb-0">
                  <p className="mb-0">Nenhuma turma criada para este curso.</p>
                </div>
              ) : (
                sortedGrades.map(grade => (
                  <div key={grade} className="mb-4">
                    <h6 className="text-muted fw-bold mb-3" style={{ fontSize: 'var(--cronos-text-small)' }}>
                      {grade}.º Ano
                    </h6>
                    <div className="compact-list">
                      {classGroups[grade].map(cls => (
                          <ClassRow
                            key={cls.id}
                            cls={cls}
                            bulk={bulk}
                            selectedIds={selectedClassIds}
                            onNavigate={handleClassClick}
                            onEdit={handleOpenEditClass}
                            onDelete={handleDeleteClass}
                            navigationDisabled={navigationDisabled}
                            canEdit={canUpdateClass}
                            canDelete={canDelete}
                          />
                      ))}
                    </div>
                  </div>
                ))
              )}
            </CCardBody>
          </CCard>
        </CCol>
      </CRow>

      <GenericModalForm
        visible={classModalVisible}
        onClose={() => {
          setClassModalVisible(false)
          setSelectedClass(null)
          createCourseClass.reset()
          updateCourseClass.reset()
        }}
        title="Turma"
        FormComponent={ClassInCourseForm}
        initialData={selectedClass}
        onSubmit={handleSubmitClass}
        isLoading={createCourseClass.isPending || updateCourseClass.isPending}
      />
      <ConfirmationModal
        visible={Boolean(deleteConfirmation)}
        onClose={() => setDeleteConfirmation(null)}
        onConfirm={handleConfirmDelete}
        title={deleteConfirmation?.type === 'class' ? 'Confirmar remoção da turma' : 'Confirmar remoção do curso'}
        message={deleteMessage}
        confirmText="Remover"
        pendingText="A remover…"
        isLoading={deleteCourse.isPending || deleteCourseClass.isPending}
        variant="danger"
      />
    </div>
  )
}

export default CourseDetails
