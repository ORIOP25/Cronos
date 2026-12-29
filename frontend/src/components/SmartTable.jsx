import { useState } from 'react'
import { CCard, CCardBody } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPencil, cilTrash, cilChevronRight } from '@coreui/icons'
import { toast } from 'react-hot-toast'
import ConfirmationModal from './ConfirmationModal'
import { TXT } from '../utils/terminology'
import { getApiErrorMessage, isApiErrorBlock } from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'
import StatePanel from './StatePanel'
import FeedbackBanner from './FeedbackBanner'
import { BulkRemovalActions, BulkSelectionCheckbox } from './BulkRemoval'
import { useBulkRemoval } from '../hooks/useBulkRemoval'

const RowActions = ({
  item,
  actions,
  isClickable,
  allowEdit,
  allowDelete,
  readOnly,
  onEdit,
  onRequestDelete,
  getRowLabel,
}) => {
  const label = getRowLabel?.(item) ?? item.name ?? ''
  return (
    <td className="text-end">
      <div className="d-flex justify-content-end align-items-center gap-2">
        {actions && (
          <>
            {allowEdit && <button
              className="btn btn-ghost-primary btn-sm zen-table-action-trigger"
              onClick={(e) => { e.stopPropagation(); onEdit(item) }}
              title={readOnly ? 'Consultar' : TXT.EDIT}
              data-tutorial-target={`edit-record-${item.id}`}
              aria-label={`${readOnly ? 'Consultar' : TXT.EDIT} ${label}`.trim()}
              type="button"
            >
              <CIcon icon={cilPencil} size="sm"/>
            </button>}
            {allowDelete && <button
              className="btn btn-ghost-danger btn-sm zen-table-action-trigger"
              onClick={(e) => { e.stopPropagation(); onRequestDelete(item) }}
              title={TXT.REMOVE}
              aria-label={`${TXT.REMOVE} ${label}`.trim()}
              type="button"
            >
              <CIcon icon={cilTrash} size="sm"/>
            </button>}
          </>
        )}
        {isClickable && (
          <CIcon
            icon={cilChevronRight}
            size="sm"
            className="text-muted zen-table-action-trigger zen-table-row-chevron"
            aria-hidden="true"
          />
        )}
      </div>
    </td>
  )
}

const SmartTable = ({ 
  columns, 
  data, 
  isLoading, 
  isError,
  error,
  onRetry,
  actions, 
  onEdit, 
  onDelete,
  onRowClick,
  getRowLabel,
  emptyAction,
  emptyTitle = TXT.EMPTY_TABLE,
  emptyDescription,
  emptyHint = TXT.EMPTY_TABLE_HINT,
  bulkActions,
  deleteMessage,
  bulkDeleteMessage = deleteMessage,
  allowEdit = true,
  allowDelete = true,
  readOnly = false,
}) => {
  const isClickable = typeof onRowClick === 'function'
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [isDeleting, setIsDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState('')
  const attemptScope = useAttemptScope()
  const bulkEnabled = allowDelete && typeof onDelete === 'function'
  const bulk = useBulkRemoval(bulkEnabled ? (data || []) : [], onDelete)
  const selectedIds = new Set(bulk.selected)
  const availableIds = new Set(bulk.available.map((item) => item.id))

  const handleDeleteConfirm = async () => {
    if (!deleteTarget || !onDelete) return
    const attempt = attemptScope.capture()
    setIsDeleting(true)
    setDeleteError('')
    try {
      const result = await onDelete(deleteTarget.id)
      if (!attemptScope.isCurrent(attempt)) {
        setDeleteTarget(null)
        return
      }
      toast.success(result?.remove_effect === 'archive' ? TXT.RECORD_ARCHIVED : TXT.RECORD_REMOVED)
      setDeleteTarget(null)
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) {
        setDeleteTarget(null)
        return
      }
      if (isApiErrorBlock(error)) {
        setDeleteError(getApiErrorMessage(error))
        setDeleteTarget(null)
      } else {
        toast.error(getApiErrorMessage(error, 'Não foi possível remover. Tente novamente.'))
      }
    } finally {
      setIsDeleting(false)
    }
  }

  const activateRow = (event, item) => {
    if (!isClickable || event.target.closest('input, label, button, a, select, textarea')) return
    if (event.type === 'keydown') {
      if (!['Enter', ' '].includes(event.key)) return
      event.preventDefault()
    }
    onRowClick(item)
  }
  
  if (isError) {
    const msg = getApiErrorMessage(error, TXT.ERROR_LOADING)
    return <StatePanel state="error" title="Não foi possível carregar" description={msg} action={onRetry && <button className="btn btn-outline-primary" type="button" onClick={onRetry}>Tentar novamente</button>} />
  }

  if (isLoading) {
    return <StatePanel state="loading" title={TXT.LOADING} />
  }

  if (!data || data.length === 0) {
    return <StatePanel state="empty" title={emptyTitle} description={emptyDescription ?? emptyHint} action={emptyAction} />
  }

  return (
    <>
      {bulkEnabled && <BulkRemovalActions bulk={bulk} message={bulkDeleteMessage}>
        {bulkActions?.(bulk.available, bulk.clearSelection)}
      </BulkRemovalActions>}
      <CCard className="border-0 shadow-sm"><CCardBody className="p-0">
        <table className={`zen-table${bulkEnabled ? ' zen-table--selectable' : ''}`}>
          <thead>
            <tr>
              {bulkEnabled && <th className="selection-column" aria-label="Seleção">
                <BulkSelectionCheckbox label="Selecionar todos" checked={bulk.available.length === data.length} mixed={bulk.available.length > 0 && bulk.available.length < data.length} onChange={bulk.toggleAll} disabled={bulk.pending}>
                  <span className="selection-column__label">Selecionar todos</span>
                </BulkSelectionCheckbox>
              </th>}
              {columns.map((col) => (
                <th key={col.key || col.label} style={col._style}>
                  {col.label}
                </th>
              ))}
              {(actions || isClickable) && <th className="text-end" style={{ width: '120px' }}>{actions ? 'Ações' : ''}</th>}
            </tr>
          </thead>
          <tbody>
            {data.map((item, rowIndex) => (
              <tr 
                key={item.id || rowIndex}
                onClick={isClickable ? (event) => activateRow(event, item) : undefined}
                onKeyDown={isClickable ? (event) => activateRow(event, item) : undefined}
                tabIndex={isClickable ? 0 : undefined}
                aria-label={isClickable ? getRowLabel?.(item) : undefined}
                className={`${isClickable ? 'zen-table-row-interactive' : ''} ${availableIds.has(item.id) ? 'bulk-selected' : ''}`.trim()}
              >
                {bulkEnabled && <td className="selection-column"><BulkSelectionCheckbox label={`Selecionar ${getRowLabel?.(item) ?? item.name ?? item.id}`} checked={selectedIds.has(item.id)} onChange={() => bulk.toggle(item.id)} disabled={bulk.pending} /></td>}
                {columns.map((col) => (
                  <td key={col.key || col.label} data-label={col.label}>
                    {col.render ? col.render(item) : item[col.key]}
                  </td>
                ))}
                
                {(actions || isClickable) && (
                  <RowActions
                    item={item}
                    actions={actions}
                    isClickable={isClickable}
                    allowEdit={allowEdit}
                    allowDelete={allowDelete}
                    readOnly={readOnly}
                    onEdit={onEdit}
                    onRequestDelete={(row) => { setDeleteError(''); setDeleteTarget(row) }}
                    getRowLabel={getRowLabel}
                  />
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </CCardBody></CCard>

      {deleteError && <div className="mt-3"><FeedbackBanner tone="danger">{deleteError}</FeedbackBanner></div>}

      <ConfirmationModal
        visible={deleteTarget !== null}
        onClose={() => setDeleteTarget(null)}
        onConfirm={handleDeleteConfirm}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        message={typeof deleteMessage === 'function' ? deleteTarget && deleteMessage(deleteTarget) : deleteMessage}
        isLoading={isDeleting}
      />
    </>
  )
}

export default SmartTable
