import { CButton } from '@coreui/react'
import FeedbackBanner from './FeedbackBanner'

/** What a list shows while it cannot be chosen from; null once it can. */
export function listState(list) {
  if (list?.isError) {
    return (
      <FeedbackBanner
        tone="warning"
        action={<CButton type="button" color="link" className="p-0" onClick={() => list.refetch()}>Tentar novamente</CButton>}
      >
        Não foi possível carregar a lista.
      </FeedbackBanner>
    )
  }
  return list?.isLoading ? <span className="small text-body-secondary" role="status">A carregar…</span> : null
}
