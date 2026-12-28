import { useState } from 'react'
import { CFormSwitch } from '@coreui/react'
import ConfirmationModal from '../../components/ConfirmationModal'
import { getApiErrorMessage } from '../../utils/apiErrors'

export default function PublicLinkSection({
  sectionId,
  heading,
  description,
  switchLabel,
  loadingText,
  loadErrorText,
  saveErrorText,
  linkPath,
  useLinkSettings,
  useSetLinkEnabled,
  useRegenerateLink,
}) {
  const settingsQuery = useLinkSettings()
  const switchMutation = useSetLinkEnabled()
  const regenerateMutation = useRegenerateLink()
  const [confirmingNewLink, setConfirmingNewLink] = useState(false)
  const [copied, setCopied] = useState(false)
  const settings = settingsQuery.data
  const isSaving = switchMutation.isPending || regenerateMutation.isPending
  const failure = switchMutation.error ?? regenerateMutation.error

  if (settingsQuery.isLoading) {
    return <div className="d-flex justify-content-center p-5" role="status">{loadingText}</div>
  }

  if (settingsQuery.isError) {
    return <div className="alert alert-danger" role="alert">
      {getApiErrorMessage(settingsQuery.error, loadErrorText)}
    </div>
  }

  if (!settings) return null

  const link = settings.token ? `${globalThis.location.origin}${linkPath}${settings.token}` : null

  const changeEnabled = (event) => {
    setCopied(false)
    regenerateMutation.reset()
    switchMutation.mutate(event.target.checked)
  }

  const copyLink = async () => {
    await globalThis.navigator?.clipboard?.writeText(link)
    setCopied(true)
  }

  const generateNewLink = () => {
    setCopied(false)
    switchMutation.reset()
    regenerateMutation.mutate(undefined, { onSettled: () => setConfirmingNewLink(false) })
  }

  const headingId = `${sectionId}-intro`

  return (
    <section aria-labelledby={headingId}>
      <h2 id={headingId} className="h5">{heading}</h2>
      <p className="text-body-secondary">{description}</p>

      <CFormSwitch
        id={`${sectionId}-enabled`}
        label={switchLabel}
        checked={settings.enabled}
        disabled={isSaving}
        onChange={changeEnabled}
      />

      {settings.enabled && link && (
        <div className="mt-4">
          <p className="mb-2 fw-semibold">Link para partilhar</p>
          <p className="text-break"><code>{link}</code></p>
          <div className="d-flex flex-wrap gap-2">
            <button className="btn btn-primary" type="button" onClick={copyLink}>Copiar link</button>
            <button
              className="btn btn-outline-secondary"
              type="button"
              disabled={isSaving}
              onClick={() => setConfirmingNewLink(true)}
            >
              Gerar novo link
            </button>
          </div>
          {copied && <p className="small text-success mt-2" role="status">Link copiado.</p>}
        </div>
      )}

      {failure && (
        <div className="alert alert-danger mt-4" role="alert">
          {getApiErrorMessage(failure, saveErrorText)}
        </div>
      )}

      <ConfirmationModal
        visible={confirmingNewLink}
        onClose={() => setConfirmingNewLink(false)}
        onConfirm={generateNewLink}
        title="Gerar novo link"
        message="O link atual deixa de funcionar. Quem o tiver guardado precisa do novo link."
        confirmText="Gerar novo link"
        variant="warning"
        isLoading={regenerateMutation.isPending}
        pendingText="A gerar o novo link…"
      />
    </section>
  )
}
