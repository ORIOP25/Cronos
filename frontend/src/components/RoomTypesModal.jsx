import { useRef, useState } from 'react'
import {
  CButton,
  CForm,
  CFormInput,
  CFormSelect,
  CModal,
  CModalBody,
  CModalFooter,
  CModalHeader,
  CModalTitle,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilTrash } from '@coreui/icons'
import { toast } from 'react-hot-toast'
import ConfirmationModal from './ConfirmationModal'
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

const MergeRoomTypeModal = ({ source, roomTypes, error, isLoading, onClose, onConfirm }) => {
  const targets = roomTypes.filter((roomType) => roomType.id !== source.id)
  const normal = targets.find((roomType) => roomType.is_normal)
  const [targetId, setTargetId] = useState(() => String(normal?.id ?? targets[0]?.id ?? ''))
  const target = targets.find((roomType) => String(roomType.id) === targetId)

  return (
    <CModal
      visible
      alignment="center"
      scrollable
      backdrop={isLoading ? 'static' : true}
      keyboard={!isLoading}
      onClose={() => { if (!isLoading) onClose() }}
      aria-labelledby="room-type-merge-title"
    >
      <CModalHeader onClose={isLoading ? undefined : onClose}>
        <CModalTitle id="room-type-merge-title">Mover salas e disciplinas</CModalTitle>
      </CModalHeader>
      <CModalBody>
        <p>
          As salas e disciplinas ativas do tipo «{source.name}» passam para o tipo escolhido e o tipo
          «{source.name}» é removido.
        </p>
        <CFormSelect
          id="room-type-merge-target"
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
      </CModalBody>
      <CModalFooter>
        <CButton type="button" color="secondary" variant="outline" onClick={onClose} disabled={isLoading}>
          {TXT.CANCEL}
        </CButton>
        <CButton
          type="button"
          color="primary"
          onClick={() => onConfirm(Number(targetId))}
          disabled={isLoading || !target}
        >
          {isLoading ? 'A mover…' : 'Mover salas e disciplinas'}
        </CButton>
      </CModalFooter>
    </CModal>
  )
}

/**
 * Janela "Tipos de sala" da página Salas e da configuração da escola. Lista os
 * tipos da escola e cria, renomeia, move ou remove. O tipo Normal é fixo.
 */
const RoomTypesModal = ({ onClose, embedded = false }) => {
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

  const handleRemoveConfirm = async () => {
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
        onRemove={setRemoving}
      />
    )
  }

  const body = <>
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
      <ConfirmationModal
        visible={removing !== null}
        onClose={() => setRemoving(null)}
        onConfirm={handleRemoveConfirm}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        message={`Remover o tipo ${removing?.name ?? ''}? Se uma sala ou disciplina ativa o usar, a remoção fica bloqueada.`}
        isLoading={deleteMutation.isPending}
      />
      {merging && (
        <MergeRoomTypeModal
          source={merging}
          roomTypes={roomTypes}
          error={mergeError}
          isLoading={mergeMutation.isPending}
          onClose={closeMerge}
          onConfirm={handleMergeConfirm}
        />
      )}
    </>

  if (embedded) return <section
    aria-labelledby={onClose ? 'room-types-title' : undefined}
    aria-label={onClose ? undefined : 'Tipos de sala'}
  >
    {onClose && (
      <div className="d-flex align-items-center justify-content-between gap-3 mb-3">
        <h3 id="room-types-title" className="h5 mb-0">Tipos de sala</h3>
        <CButton type="button" color="secondary" variant="outline" disabled={isSaving || deleteMutation.isPending || mergeMutation.isPending} onClick={onClose}>Voltar à sala</CButton>
      </div>
    )}
    {body}
  </section>

  return (
    <CModal visible alignment="center" scrollable size="lg" onClose={onClose} aria-labelledby="room-types-title">
      <CModalHeader onClose={onClose}>
        <CModalTitle id="room-types-title">Tipos de sala</CModalTitle>
      </CModalHeader>
      <CModalBody>{body}</CModalBody>
    </CModal>
  )
}

export default RoomTypesModal
