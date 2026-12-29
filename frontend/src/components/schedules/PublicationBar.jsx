import { useState } from 'react'
import {
  CButton,
  CModal,
  CModalBody,
  CModalFooter,
  CModalHeader,
  CModalTitle,
} from '@coreui/react'
import { toast } from 'react-hot-toast'
import FeedbackBanner from '../FeedbackBanner'
import { useSchedulerPublication, useSetPublication } from '../../features/scheduling/data'
import { getApiErrorCode, getApiErrorMessage } from '../../utils/apiErrors'
import { formatDate, formatDurationMinutes } from '../../utils/formatUtils'

const DATE_LABEL = 'Último dia publicado'

function publishedLabel(publication) {
  return publication?.published_until
    ? `Publicado até ${formatDate(publication.published_until)}`
    : 'Nada publicado ainda'
}

function publishButtonLabel(publication) {
  if (!publication?.can_publish) return publication?.limit_reason || 'Publicar'
  return publication?.proposed_until
    ? `Publicar até ${formatDate(publication.proposed_until)}`
    : 'Publicar'
}

function TargetCounts({ publication, withdrawing = false }) {
  const pendingAbsences = publication?.pending_absences_in_period ?? 0
  const unplacedMinutes = withdrawing ? 0 : (publication?.unplaced_minutes_in_year ?? 0)
  if (pendingAbsences <= 0 && unplacedMinutes <= 0) return null
  return (
    <ul className="mb-0">
      {pendingAbsences > 0 && (
        <li>{`Faltas por decidir nessas semanas: ${pendingAbsences}`}</li>
      )}
      {unplacedMinutes > 0 && (
        <li>{`Horas por colocar no ano: ${formatDurationMinutes(unplacedMinutes)}`}</li>
      )}
    </ul>
  )
}

export default function PublicationBar({ publication, refetchPublication }) {
  const [dialog, setDialog] = useState(null)
  const [actionError, setActionError] = useState('')
  const [conflictMessage, setConflictMessage] = useState('')
  const setPublicationMutation = useSetPublication()
  const targetDate = dialog?.step === 'confirm' ? dialog.date : null
  const targetQuery = useSchedulerPublication(Boolean(targetDate), targetDate)
  const isSaving = setPublicationMutation.isPending

  if (!publication?.enabled) return null

  const openForProposed = () => {
    setActionError('')
    setConflictMessage('')
    setPublicationMutation.reset()
    if (!publication.proposed_until) return
    setDialog({ step: 'confirm', date: publication.proposed_until })
  }

  const openOtherDates = () => {
    setActionError('')
    setConflictMessage('')
    setPublicationMutation.reset()
    const initialDate = publication.published_until
      || publication.proposed_until
      || publication.max_publish_date
      || ''
    setDialog({ step: 'other', date: initialDate, dateError: '' })
  }

  const closeDialog = () => {
    if (isSaving) return
    setDialog(null)
    setActionError('')
  }

  const continueFromOther = () => {
    const date = dialog?.date
    if (!date) {
      setDialog((current) => ({ ...current, dateError: 'Escolha uma data.' }))
      return
    }
    const withdrawing = Boolean(publication.published_until && date < publication.published_until)
    if (
      withdrawing
      && publication.min_withdraw_date
      && date < publication.min_withdraw_date
    ) {
      setDialog((current) => ({ ...current, dateError: 'Esta semana já começou.' }))
      return
    }
    if (publication.max_publish_date && date > publication.max_publish_date) {
      setDialog((current) => ({ ...current, dateError: 'Escolha uma data dentro do período permitido.' }))
      return
    }
    setActionError('')
    setDialog({ step: 'confirm', date })
  }

  const confirmPublish = async () => {
    if (!dialog || dialog.step !== 'confirm') return
    const date = dialog.date
    const withdrawing = Boolean(publication.published_until && date < publication.published_until)
    setActionError('')
    try {
      await setPublicationMutation.mutateAsync({
        published_until: date,
        expected_published_until: publication.published_until ?? null,
      })
      setDialog(null)
      toast.success(withdrawing
        ? `Semanas retiradas. Publicado até ${formatDate(date)}.`
        : `Publicado até ${formatDate(date)}.`)
    } catch (error) {
      if (getApiErrorCode(error) === 'publication_conflict') {
        setDialog(null)
        const current = error?.response?.data?.detail?.context?.published_until ?? null
        setConflictMessage(current
          ? `O último dia publicado mudou entretanto. Publicado até ${formatDate(current)}.`
          : 'O último dia publicado mudou entretanto. Nada publicado ainda.')
        void refetchPublication?.()
        return
      }
      setActionError(getApiErrorMessage(error, 'Não foi possível guardar a publicação.'))
    }
  }

  const withdrawing = Boolean(
    dialog?.step === 'confirm'
    && publication.published_until
    && dialog.date < publication.published_until,
  )
  const dialogTitle = dialog?.step === 'other'
    ? 'Outras datas'
    : withdrawing
      ? `Retirar semanas até ${formatDate(dialog?.date)}`
      : `Publicar até ${formatDate(dialog?.date)}`
  const canConfirm = Boolean(targetDate)
    && !targetQuery.isLoading
    && !targetQuery.isError
    && !isSaving

  return (
    <section className="d-flex flex-wrap align-items-center gap-2 gap-md-3 mb-3" aria-label="Publicação do horário">
      <span className="fw-semibold">{publishedLabel(publication)}</span>
      <div className="d-flex flex-wrap gap-2 ms-md-auto">
        <CButton
          type="button"
          color="primary"
          variant="outline"
          size="sm"
          disabled={!publication.can_publish}
          onClick={openForProposed}
        >
          {publishButtonLabel(publication)}
        </CButton>
        <CButton
          type="button"
          color="secondary"
          variant="outline"
          size="sm"
          onClick={openOtherDates}
        >
          Outras datas
        </CButton>
      </div>

      {conflictMessage && (
        <div className="w-100">
          <FeedbackBanner tone="warning">{conflictMessage}</FeedbackBanner>
        </div>
      )}

      <CModal
        visible={Boolean(dialog)}
        onClose={closeDialog}
        backdrop={isSaving ? 'static' : true}
        keyboard={!isSaving}
        scrollable
      >
        <CModalHeader closeButton={!isSaving}>
          <CModalTitle>{dialogTitle}</CModalTitle>
        </CModalHeader>
        <CModalBody>
          {dialog?.step === 'other' && (
            <>
              <label className="form-label fw-semibold" htmlFor="publication-other-date">
                {DATE_LABEL}
              </label>
              <input
                id="publication-other-date"
                className="form-control"
                type="date"
                value={dialog.date}
                max={publication.max_publish_date ?? undefined}
                onChange={(event) => setDialog((current) => ({
                  ...current,
                  date: event.target.value,
                  dateError: '',
                }))}
              />
              {dialog.dateError && (
                <p className="text-danger small mt-2 mb-0" role="alert">{dialog.dateError}</p>
              )}
            </>
          )}
          {dialog?.step === 'confirm' && (
            <>
              <p>
                {withdrawing
                  ? `As semanas depois de ${formatDate(dialog.date)} deixam de ficar visíveis.`
                  : `Os professores, alunos e links públicos passam a ver o horário até ${formatDate(dialog.date)}.`}
              </p>
              {!withdrawing && <p>Gerar de novo não altera estas semanas.</p>}
              {targetQuery.isLoading && (
                <p className="text-body-secondary mb-0" role="status">A contar as faltas e as horas por colocar…</p>
              )}
              {targetQuery.isError && (
                <FeedbackBanner
                  tone="danger"
                  action={(
                    <CButton
                      type="button"
                      color="secondary"
                      variant="outline"
                      size="sm"
                      onClick={() => { void targetQuery.refetch() }}
                    >
                      Tentar novamente
                    </CButton>
                  )}
                >
                  {getApiErrorMessage(targetQuery.error, 'Não foi possível contar as faltas e as horas por colocar.')}
                </FeedbackBanner>
              )}
              {targetQuery.data && (
                <TargetCounts publication={targetQuery.data} withdrawing={withdrawing} />
              )}
              {actionError && (
                <div className="mt-3">
                  <FeedbackBanner tone="danger">{actionError}</FeedbackBanner>
                </div>
              )}
            </>
          )}
        </CModalBody>
        <CModalFooter>
          <CButton
            type="button"
            color="secondary"
            variant="outline"
            disabled={isSaving}
            onClick={closeDialog}
          >
            Cancelar
          </CButton>
          {dialog?.step === 'other' ? (
            <CButton type="button" color="primary" onClick={continueFromOther}>
              Continuar
            </CButton>
          ) : (
            <CButton
              type="button"
              color="primary"
              disabled={!canConfirm}
              onClick={() => { void confirmPublish() }}
            >
              {isSaving
                ? (withdrawing ? 'A retirar…' : 'A publicar…')
                : (withdrawing ? 'Retirar' : 'Publicar')}
            </CButton>
          )}
        </CModalFooter>
      </CModal>
    </section>
  )
}
