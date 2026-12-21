import { useRef, useState } from 'react'
import { toast } from 'react-hot-toast'
import { CBadge, CButton, CForm, CFormInput, CSpinner } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilTrash } from '@coreui/icons'
import { getApiErrorMessage } from '../../utils/apiErrors'
import { TXT } from '../../utils/terminology'
import { useAttemptScope } from '../../hooks/useAttemptScope'
import ConfirmationModal from '../../components/ConfirmationModal'
import FeedbackBanner from '../../components/FeedbackBanner'
import StatePanel from '../../components/StatePanel'
import {
  useCreateRoleType,
  useDeleteRoleType,
  useUpdateRoleType,
} from './data'
import { getRoleTypeErrorMessage } from './errors'

const NAME_MAX_LENGTH = 100

export default function RoleTypesSection({
  roleTypes = [],
  isLoading,
  isError,
  error,
  refetch,
}) {
  const createMutation = useCreateRoleType()
  const updateMutation = useUpdateRoleType()
  const deleteMutation = useDeleteRoleType()
  const attemptScope = useAttemptScope()
  const busyRef = useRef(false)

  const [draftName, setDraftName] = useState('')
  const [editing, setEditing] = useState(null)
  const [formError, setFormError] = useState('')
  const [listError, setListError] = useState('')
  const [removing, setRemoving] = useState(null)

  const isSaving = createMutation.isPending || updateMutation.isPending || deleteMutation.isPending

  const resetForm = () => {
    setEditing(null)
    setDraftName('')
    setFormError('')
  }

  const startEdit = (roleType) => {
    setEditing(roleType)
    setDraftName(roleType.name)
    setFormError('')
    setListError('')
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (busyRef.current || isSaving) return
    const name = draftName.trim()
    if (!name || name.length > NAME_MAX_LENGTH) {
      setFormError('Indique o nome do tipo de cargo com até 100 caracteres.')
      return
    }
    const attempt = attemptScope.capture()
    busyRef.current = true
    setFormError('')
    setListError('')
    try {
      if (editing) {
        await updateMutation.mutateAsync({ id: editing.id, name })
        if (!attemptScope.isCurrent(attempt)) return
        toast.success('Tipo de cargo atualizado.')
      } else {
        await createMutation.mutateAsync({ name })
        if (!attemptScope.isCurrent(attempt)) return
        toast.success('Tipo de cargo criado.')
      }
      resetForm()
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setFormError(getRoleTypeErrorMessage(failure, 'Não foi possível guardar o tipo de cargo.'))
    } finally {
      busyRef.current = false
    }
  }

  const archive = async (roleType) => {
    if (busyRef.current || isSaving) return
    const attempt = attemptScope.capture()
    busyRef.current = true
    setListError('')
    try {
      await updateMutation.mutateAsync({ id: roleType.id, is_archived: true })
      if (!attemptScope.isCurrent(attempt)) return
      toast.success('Tipo de cargo arquivado.')
      if (editing?.id === roleType.id) resetForm()
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setListError(getRoleTypeErrorMessage(failure, 'Não foi possível arquivar o tipo de cargo.'))
    } finally {
      busyRef.current = false
    }
  }

  const confirmRemove = async () => {
    if (!removing || busyRef.current || isSaving) return
    const attempt = attemptScope.capture()
    busyRef.current = true
    setListError('')
    try {
      await deleteMutation.mutateAsync(removing.id)
      if (!attemptScope.isCurrent(attempt)) return
      toast.success('Tipo de cargo removido.')
      if (editing?.id === removing.id) resetForm()
      setRemoving(null)
    } catch (failure) {
      if (!attemptScope.isCurrent(attempt)) return
      setRemoving(null)
      setListError(getRoleTypeErrorMessage(failure, 'Não foi possível remover o tipo de cargo.'))
    } finally {
      busyRef.current = false
    }
  }

  let content
  if (isLoading) {
    content = <p className="text-muted small mb-0" role="status">A carregar tipos de cargo…</p>
  } else if (isError) {
    content = (
      <FeedbackBanner
        tone="warning"
        action={<CButton color="link" className="p-0" onClick={() => refetch()}>Tentar novamente</CButton>}
      >
        {getApiErrorMessage(error, 'Não foi possível carregar os tipos de cargo.')}
      </FeedbackBanner>
    )
  } else if (roleTypes.length === 0) {
    content = <StatePanel state="empty" title="Sem tipos de cargo" description="Crie o primeiro tipo de cargo da escola." compact />
  } else {
    content = (
      <div className="table-responsive">
        <table className="table align-middle mb-0">
          <thead>
            <tr>
              <th>Nome</th>
              <th>Código</th>
              <th>Origem</th>
              <th className="text-end">Ações</th>
            </tr>
          </thead>
          <tbody>
            {roleTypes.map((roleType) => (
              <tr key={roleType.id}>
                <td className="fw-semibold">{roleType.name}</td>
                <td><code>{roleType.code}</code></td>
                <td>
                  <CBadge color={roleType.is_system ? 'dark' : 'secondary'}>
                    {roleType.is_system ? 'Sistema' : 'Personalizado'}
                  </CBadge>
                </td>
                <td className="text-end text-nowrap">
                  <CButton
                    type="button"
                    color="primary"
                    variant="ghost"
                    size="sm"
                    aria-label={`Editar tipo de cargo ${roleType.name}`}
                    title={TXT.EDIT}
                    disabled={isSaving}
                    onClick={() => startEdit(roleType)}
                  >
                    <CIcon icon={cilPencil} />
                  </CButton>
                  <CButton
                    type="button"
                    color="secondary"
                    variant="ghost"
                    size="sm"
                    aria-label={`Arquivar tipo de cargo ${roleType.name}`}
                    title="Arquivar"
                    disabled={isSaving}
                    onClick={() => { void archive(roleType) }}
                  >
                    Arquivar
                  </CButton>
                  <CButton
                    type="button"
                    color="danger"
                    variant="ghost"
                    size="sm"
                    aria-label={`Remover tipo de cargo ${roleType.name}`}
                    title={TXT.REMOVE}
                    disabled={isSaving}
                    onClick={() => setRemoving(roleType)}
                  >
                    <CIcon icon={cilTrash} />
                  </CButton>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    )
  }

  return (
    <section aria-labelledby="role-types-title">
      <h3 id="role-types-title" className="h5">Tipos de cargo</h3>
      <p className="text-body-secondary small">
        Os tipos de cargo do sistema não podem ser alterados nem removidos. Os restantes podem ser renomeados, arquivados ou removidos se não estiverem em uso.
      </p>

      <CForm onSubmit={handleSubmit} className="mb-3" aria-label="Tipo de cargo">
        <div className="d-flex flex-wrap align-items-end gap-2">
          <div style={{ minWidth: 260 }}>
            <CFormInput
              id="role-type-name"
              label="Nome do tipo de cargo"
              value={draftName}
              maxLength={NAME_MAX_LENGTH}
              disabled={isSaving}
              onChange={(event) => {
                setDraftName(event.target.value)
                setFormError('')
              }}
            />
          </div>
          <CButton type="submit" color="primary" disabled={isSaving}>
            {isSaving && <CSpinner size="sm" className="me-1" />}
            {editing ? TXT.SAVE_CHANGES : 'Criar tipo de cargo'}
          </CButton>
          {editing && (
            <CButton type="button" color="secondary" variant="outline" onClick={resetForm} disabled={isSaving}>
              Cancelar edição
            </CButton>
          )}
        </div>
        {formError && <div className="mt-2"><FeedbackBanner tone="danger">{formError}</FeedbackBanner></div>}
      </CForm>

      {listError && <div className="mb-3"><FeedbackBanner tone="danger">{listError}</FeedbackBanner></div>}
      {content}

      <ConfirmationModal
        visible={removing !== null}
        onClose={() => { if (!deleteMutation.isPending) setRemoving(null) }}
        onConfirm={() => { void confirmRemove() }}
        title="Remover tipo de cargo"
        message={`Remover o tipo de cargo “${removing?.name ?? ''}”? Se estiver em uso por cargos ou reuniões, a remoção fica bloqueada.`}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        isLoading={deleteMutation.isPending}
      />
    </section>
  )
}
