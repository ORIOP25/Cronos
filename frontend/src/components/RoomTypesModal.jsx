import { useId, useRef, useState } from 'react'
import {
  CButton,
  CForm,
  CFormInput,
  CFormSelect,
  CModal,
  CModalBody,
  CModalHeader,
  CModalTitle,
  CSpinner,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilTrash } from '@coreui/icons'
import { toast } from 'react-hot-toast'
import FeedbackBanner from './FeedbackBanner'
import StatePanel from './StatePanel'
import { TXT } from '../utils/terminology'
import {
  getApiErrorCode,
  getApiErrorMessage,
  getRoomTypeErrorMessage,
  isApiErrorTransient,
  ROOM_TYPE_MESSAGES,
  ROOM_TYPE_NAME_MESSAGE,
} from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'
import {
  useCreateRoomType,
  useDeleteRoomType,
  useMergeRoomType,
  useRoomTypes,
  useUpdateRoomType,
} from '../features/catalog/data'

const NAME_MAX_LENGTH = 60
const TRANSIENT_TOAST_MS = 6000

const isValidName = (name) => name.length > 0 && name.length <= NAME_MAX_LENGTH

/** Reports a failed write: transient failures toast, business blocks stay in the modal. */
const reportFailure = (failure, showInContext) => {
  if (isApiErrorTransient(failure)) {
    toast.error(getApiErrorMessage(failure, TXT.ERROR_SAVING), { duration: TRANSIENT_TOAST_MS })
    return
  }
  showInContext(getRoomTypeErrorMessage(failure))
}

const MERGE_ROOM_TYPE_ERROR_CODES = ['room_type_fixed', 'resource_not_found']

const mergeErrorMessage = (failure) => {
  const code = getApiErrorCode(failure)
  if (code === 'room_type_merge_same') return 'Escolha um tipo de destino diferente do tipo de origem.'
  if (MERGE_ROOM_TYPE_ERROR_CODES.includes(code)) return ROOM_TYPE_MESSAGES[code]
  return getApiErrorMessage(failure, 'Não foi possível mover as salas e disciplinas. Tente novamente.')
}

const RoomTypeActions = ({ roomType, onEdit, onMerge, onRemove }) => {
  if (roomType.is_normal) return <span className="text-muted">Fixo</span>
  return (
    <div className="d-flex justify-content-end align-items-center gap-2">
      <button
        className="btn btn-ghost-primary btn-sm zen-table-action-trigger"
        onClick={() => onEdit(roomType)}
        title={TXT.EDIT}
        aria-label={`${TXT.EDIT} ${roomType.name}`}
        type="button"
      >
        <CIcon icon={cilPencil} size="sm" />
      </button>
      <CButton
        type="button"
        color="primary"
        variant="outline"
        size="sm"
        onClick={() => onMerge(roomType)}
        aria-label={`Mover salas e disciplinas para… (${roomType.name})`}
      >
        Mover salas e disciplinas para…
      </CButton>
      <button
        className="btn btn-ghost-danger btn-sm zen-table-action-trigger"
        onClick={() => onRemove(roomType)}
        title={TXT.REMOVE}
        aria-label={`${TXT.REMOVE} ${roomType.name}`}
        type="button"
      >
        <CIcon icon={cilTrash} size="sm" />
      </button>
    </div>
  )
}

const RoomTypesTable = ({ roomTypes, onEdit, onMerge, onRemove }) => (
  <table className="zen-table">
    <thead>
      <tr>
        <th>Nome</th>
        <th>Salas</th>
        <th>Disciplinas</th>
        <th className="text-end">Ações</th>
      </tr>
    </thead>
    <tbody>
      {roomTypes.map((roomType) => (
        <tr key={roomType.id}>
          <td>{roomType.name}</td>
          <td>{roomType.room_count}</td>
          <td>{roomType.subject_count}</td>
          <td className="text-end">
            <RoomTypeActions
              roomType={roomType}
              onEdit={onEdit}
              onMerge={onMerge}
              onRemove={onRemove}
            />
          </td>
        </tr>
      ))}
    </tbody>
  </table>
)

const RemoveRoomTypePanel = ({ roomType, isLoading, onBack, onConfirm }) => {
  const titleId = useId()

  return (
    <section aria-labelledby={titleId}>
      <h4 id={titleId} className="h6 mb-3">{TXT.CONFIRM_DELETE}</h4>
      <FeedbackBanner tone="warning">
        <p className="confirmation-modal__message">
          {`Remover o tipo ${roomType.name}? Se uma sala ou disciplina ativa o usar, a remoção fica bloqueada.`}
        </p>
      </FeedbackBanner>
      <div className="d-flex justify-content-end gap-2 mt-4">
        <CButton type="button" color="secondary" variant="outline" onClick={onBack} disabled={isLoading}>
          Voltar
        </CButton>
        <CButton type="button" color="danger" onClick={onConfirm} disabled={isLoading}>
          {isLoading ? <><CSpinner size="sm" className="me-1" />A remover…</> : TXT.REMOVE}
        </CButton>
      </div>
    </section>
  )
}

const MergeRoomTypePanel = ({ source, roomTypes, error, isLoading, onBack, onConfirm }) => {
  const titleId = useId()
  const selectId = useId()
  const targets = roomTypes.filter((roomType) => roomType.id !== source.id)
  const normal = targets.find((roomType) => roomType.is_normal)
  const [targetId, setTargetId] = useState(() => String(normal?.id ?? targets[0]?.id ?? ''))
  const target = targets.find((roomType) => String(roomType.id) === targetId)

  return (
    <section aria-labelledby={titleId}>
      <h4 id={titleId} className="h6 mb-3">Mover salas e disciplinas</h4>
      <p>
        As salas e disciplinas ativas do tipo «{source.name}» passam para o tipo escolhido e o tipo
        «{source.name}» é removido.
      </p>
      <CFormSelect
        id={selectId}
        label="Mover para o tipo de sala"
        value={targetId}
        onChange={(event) => setTargetId(event.target.value)}
        disabled={isLoading || targets.length === 0}
      >
        {targets.map((roomType) => (
          <option key={roomType.id} value={String(roomType.id)}>{roomType.name}</option>
        ))}
      </CFormSelect>
      {error && <div className="mt-3"><FeedbackBanner tone="danger">{error}</FeedbackBanner></div>}
      <div className="d-flex justify-content-end gap-2 mt-4">
        <CButton type="button" color="secondary" variant="outline" onClick={onBack} disabled={isLoading}>
          Voltar
        </CButton>
        <CButton
          type="button"
          color="primary"
          onClick={() => onConfirm(Number(targetId))}
          disabled={isLoading || !target}
        >
          {isLoading ? <><CSpinner size="sm" className="me-1" />A mover…</> : 'Mover salas e disciplinas'}
        </CButton>
      </div>
    </section>
  )
}

/**
 * Janela "Tipos de sala" da página Salas e da configuração da escola. Lista os
 * tipos da escola e cria, renomeia, move ou remove. O tipo Normal é fixo.
 */
const RoomTypesModal = ({ onClose, embedded = false }) => {
  const titleId = useId()
  const { data: roomTypes = [], isLoading, isError, error, refetch } = useRoomTypes()
  const createMutation = useCreateRoomType()
  const updateMutation = useUpdateRoomType()
  const deleteMutation = useDeleteRoomType()
  const mergeMutation = useMergeRoomType()
  const attemptScope = useAttemptScope()
  const [draftName, setDraftName] = useState('')
  const [editing, setEditing] = useState(null)
  const [removing, setRemoving] = useState(null)
  const [merging, setMerging] = useState(null)
  const [mergeError, setMergeError] = useState('')
  const [formError, setFormError] = useState('')
  const [listError, setListError] = useState('')
  const nameInputRef = useRef(null)
  const isSaving = createMutation.isPending || updateMutation.isPending
  const isBusy = isSaving || deleteMutation.isPending || mergeMutation.isPending

  const resetForm = () => {
    setEditing(null)
    setDraftName('')
    setFormError('')
  }

  const startEdit = (roomType) => {
    setEditing(roomType)
    setDraftName(roomType.name)
    setFormError('')
    nameInputRef.current?.focus()
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    const name = draftName.trim()
    if (!isValidName(name)) {
      setFormError(ROOM_TYPE_NAME_MESSAGE)
      nameInputRef.current?.focus()
      return
    }
    const attempt = attemptScope.capture()
    setFormError('')
    try {
      if (editing) {
        await updateMutation.mutateAsync({ id: editing.id, name })
        if (!attemptScope.isCurrent(attempt)) return
        toast.success('Tipo de sala atualizado.')
      } else {
        await createMutation.mutateAsync({ name })
        if (!attemptScope.isCurrent(attempt)) return
        toast.success('Tipo de sala criado.')
      }
      resetForm()
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      reportFailure(failure, setFormError)
    }
  }

  const startRemove = (roomType) => {
    setMerging(null)
    setMergeError('')
    setRemoving(roomType)
  }

  const closeRemove = () => {
    if (deleteMutation.isPending) return
    setRemoving(null)
  }

  const handleRemoveConfirm = async () => {
    if (!removing) return
    const attempt = attemptScope.capture()
    setListError('')
    try {
      const result = await deleteMutation.mutateAsync(removing.id)
      if (!attemptScope.isCurrent(attempt)) return
      toast.success(result?.remove_effect === 'archive' ? TXT.RECORD_ARCHIVED : TXT.RECORD_REMOVED)
      setRemoving(null)
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setRemoving(null)
      reportFailure(failure, setListError)
    }
  }

  const startMerge = (roomType) => {
    setRemoving(null)
    setMergeError('')
    setMerging(roomType)
  }

  const closeMerge = () => {
    if (mergeMutation.isPending) return
    setMerging(null)
    setMergeError('')
  }

  const handleMergeConfirm = async (targetId) => {
    const source = merging
    if (!source) return
    const attempt = attemptScope.capture()
    setMergeError('')
    try {
      const result = await mergeMutation.mutateAsync({ id: source.id, targetId })
      if (!attemptScope.isCurrent(attempt)) return
      const targetName = result?.target?.name
        ?? roomTypes.find((roomType) => roomType.id === targetId)?.name
        ?? ''
      toast.success(`Salas e disciplinas de ${source.name} movidas para ${targetName}.`)
      if (editing?.id === source.id) resetForm()
      setMerging(null)
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setMergeError(mergeErrorMessage(failure))
    }
  }

  let content
  if (isLoading) {
    content = <StatePanel state="loading" title={TXT.LOADING} />
  } else if (isError) {
    content = (
      <StatePanel
        state="error"
        title="Não foi possível carregar"
        description={getApiErrorMessage(error, TXT.ERROR_LOADING)}
        action={<button className="btn btn-outline-primary" type="button" onClick={() => refetch()}>Tentar novamente</button>}
      />
    )
  } else {
    content = (
      <RoomTypesTable
        roomTypes={roomTypes}
        onEdit={startEdit}
        onMerge={startMerge}
        onRemove={startRemove}
      />
    )
  }

  let body
  if (removing) {
    body = (
      <RemoveRoomTypePanel
        roomType={removing}
        isLoading={deleteMutation.isPending}
        onBack={closeRemove}
        onConfirm={handleRemoveConfirm}
      />
    )
  } else if (merging) {
    body = (
      <MergeRoomTypePanel
        source={merging}
        roomTypes={roomTypes}
        error={mergeError}
        isLoading={mergeMutation.isPending}
        onBack={closeMerge}
        onConfirm={handleMergeConfirm}
      />
    )
  } else {
    body = (
      <>
        <CForm onSubmit={handleSubmit} className="mb-4">
          <CFormInput
            id="room-type-name"
            ref={nameInputRef}
            label="Nome do tipo de sala"
            value={draftName}
            onChange={(event) => {
              setDraftName(event.target.value)
              setFormError('')
            }}
            aria-invalid={formError ? true : undefined}
            aria-describedby={formError ? 'room-type-form-error' : undefined}
          />
          {formError && (
            <div id="room-type-form-error" className="mt-2">
              <FeedbackBanner tone="danger">{formError}</FeedbackBanner>
            </div>
          )}
          <div className="d-flex gap-2 mt-3">
            <CButton type="submit" color="primary" disabled={isSaving}>
              {editing ? TXT.SAVE_CHANGES : 'Criar tipo de sala'}
            </CButton>
            {editing && (
              <CButton type="button" color="secondary" variant="outline" onClick={resetForm}>
                Cancelar edição
              </CButton>
            )}
          </div>
        </CForm>

        {listError && <div className="mb-3"><FeedbackBanner tone="danger">{listError}</FeedbackBanner></div>}
        {content}
      </>
    )
  }

  if (embedded) return (
    <section
      aria-labelledby={onClose ? titleId : undefined}
      aria-label={onClose ? undefined : 'Tipos de sala'}
    >
      {onClose && (
        <div className="d-flex align-items-center justify-content-between gap-3 mb-3">
          <h3 id={titleId} className="h5 mb-0">Tipos de sala</h3>
          <CButton type="button" color="secondary" variant="outline" disabled={isBusy} onClick={onClose}>Voltar à sala</CButton>
        </div>
      )}
      {body}
    </section>
  )

  return (
    <CModal
      visible
      alignment="center"
      scrollable
      size="lg"
      backdrop={isBusy ? 'static' : true}
      keyboard={!isBusy}
      onClose={() => { if (!isBusy) onClose?.() }}
      aria-labelledby={titleId}
    >
      <CModalHeader onClose={isBusy ? undefined : onClose}>
        <CModalTitle id={titleId}>Tipos de sala</CModalTitle>
      </CModalHeader>
      <CModalBody>{body}</CModalBody>
    </CModal>
  )
}

export default RoomTypesModal
