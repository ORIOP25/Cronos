import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useAuth, useOrganization } from '@clerk/react'
import { useApiClient } from '../../ApiClientContext'
import { downloadBlob } from '../imports/data'
import { DYNAMIC_OPTS, invalidateOrgQueries, orgQueryKey } from '../queryKeys'

function exportPdfUrl() {
  const base = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '')
  return `${base}/exports/pdf`
}

function filenameFromDisposition(header) {
  if (!header) return null
  const utf8 = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header)
  if (utf8) {
    try {
      return decodeURIComponent(utf8[1].trim())
    } catch {
      // Malformed encoded name: fall back to the plain filename parameter.
    }
  }
  const quoted = /filename\s*=\s*"([^"]+)"/i.exec(header)
  if (quoted) return quoted[1]
  const bare = /filename\s*=\s*([^;]+)/i.exec(header)
  return bare ? bare[1].trim() : null
}

function fallbackFilename({ dateFrom, dateTo, mode }) {
  const prefix = mode === 'teachers' ? 'professores' : mode === 'zip' ? 'horarios' : 'turmas'
  const extension = mode === 'zip' ? 'zip' : 'pdf'
  return `${prefix}-${dateFrom}-${dateTo}.${extension}`
}

async function readDownloadError(response) {
  let data = null
  try {
    data = await response.json()
  } catch {
    // Non-JSON error body: the page falls back to the shared error copy.
  }
  const error = new Error('Não foi possível preparar o ficheiro.')
  error.response = { status: response.status, data }
  return error
}

export function useExportContext(dateFrom, dateTo, { enabled = true } = {}) {
  const apiClient = useApiClient()
  const orgId = useOrganization().organization?.id
  const params = {}
  if (dateFrom) params.date_from = dateFrom
  if (dateTo) params.date_to = dateTo
  return useQuery({
    queryKey: orgQueryKey('exports', orgId, 'context', dateFrom || null, dateTo || null),
    queryFn: async () => apiClient.get('/exports/context', { params }),
    enabled: Boolean(orgId) && enabled,
    placeholderData: keepPreviousData,
    ...DYNAMIC_OPTS,
  })
}

export function useDownloadExportPdf() {
  const { getToken } = useAuth()
  const queryClient = useQueryClient()
  const orgId = useOrganization().organization?.id
  return useMutation({
    mutationFn: async ({ dateFrom, dateTo, mode }) => {
      const token = await getToken(orgId ? { organizationId: orgId } : undefined)
      const response = await fetch(exportPdfUrl(), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({ date_from: dateFrom, date_to: dateTo, mode }),
      })
      if (!response.ok) throw await readDownloadError(response)
      const blob = await response.blob()
      const filename = filenameFromDisposition(response.headers.get('Content-Disposition'))
        || fallbackFilename({ dateFrom, dateTo, mode })
      downloadBlob(blob, filename)
      return {
        fileName: filename,
        revision: response.headers.get('X-Export-Revision'),
        unpublishedWarning: response.headers.get('X-Export-Unpublished-Warning') === '1',
      }
    },
    onSuccess: () => invalidateOrgQueries(queryClient, orgId, ['exports']),
  })
}
