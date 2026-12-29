import { useState } from 'react'
import {
  CButton,
  CTable,
  CTableBody,
  CTableDataCell,
  CTableHead,
  CTableHeaderCell,
  CTableRow,
} from '@coreui/react'
import PageHeader from '../components/PageHeader'
import FeedbackBanner from '../components/FeedbackBanner'
import PortugueseDateInput from '../components/PortugueseDateInput'
import StatePanel from '../components/StatePanel'
import EschoolingPanel from '../features/exports/EschoolingPanel'
import { useDownloadExportPdf, useEschoolingVerify, useExportContext } from '../features/exports/data'
import { getApiErrorMessage } from '../utils/apiErrors'
import { formatDate, formatDateTime } from '../utils/formatUtils'
import './Exports.css'

const EXPORT_KIND_LABELS = {
  PDF_CLASSES: 'Turmas (PDF)',
  PDF_TEACHERS: 'Professores (PDF)',
  PDF_ZIP: 'ZIP',
  ESCHOOLING: 'eSchooling',
}

const MAX_RANGE_DAYS = 83
const DOWNLOAD_ERROR_FALLBACK = 'Não foi possível preparar o ficheiro. Tente novamente.'

function validateDateRange(dateFrom, dateTo) {
  if (!dateFrom || !dateTo) return 'Indique a data inicial e a data final.'
  if (dateTo < dateFrom) return 'A data final tem de ser depois da data inicial.'
  const days = Math.round(
    (Date.parse(`${dateTo}T00:00:00Z`) - Date.parse(`${dateFrom}T00:00:00Z`)) / 86_400_000,
  )
  if (!Number.isFinite(days)) return 'Indique datas válidas.'
  if (days > MAX_RANGE_DAYS) return 'Escolha um período até 12 semanas.'
  return ''
}

function countLabel(count, singular, plural) {
  return `${count} ${count === 1 ? singular : plural}`
}

function formatFileSize(bytes) {
  const value = Number(bytes)
  if (!Number.isFinite(value) || value < 0) return '—'
  if (value < 1024) return `${value} B`
  const units = ['KB', 'MB', 'GB']
  let size = value / 1024
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  return `${size.toLocaleString('pt-PT', { maximumFractionDigits: 1 })} ${units[unit]}`
}

function kindLabel(kind) {
  return EXPORT_KIND_LABELS[kind] ?? 'Exportação'
}

function downloadErrorMessage(error) {
  const detail = error?.response?.data?.detail
  if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message.trim()) {
    return detail.message
  }
  return getApiErrorMessage(error, DOWNLOAD_ERROR_FALLBACK)
}

const Exports = () => {
  const [range, setRange] = useState(null)
  const [downloadError, setDownloadError] = useState('')
  const localInvalidRange = Boolean(
    range !== null && (!range.from || !range.to || range.to < range.from),
  )
  const { data: context, isError, error } = useExportContext(
    localInvalidRange ? undefined : range?.from,
    localInvalidRange ? undefined : range?.to,
    { enabled: !localInvalidRange },
  )
  const localEschoolingDisabled = Boolean(range !== null && validateDateRange(range.from, range.to))
  const {
    data: eschooling,
    isError: isEschoolingError,
    error: eschoolingError,
  } = useEschoolingVerify(
    localEschoolingDisabled ? undefined : range?.from,
    localEschoolingDisabled ? undefined : range?.to,
    { enabled: !localEschoolingDisabled },
  )
  const download = useDownloadExportPdf()

  const header = (
    <PageHeader
      title="Exportar"
      description="Descarregue os horários em PDF e consulte o registo das exportações."
    />
  )

  if (!context) {
    return (
      <div className="exports-page">
        {header}
        {isError
          ? (
            <FeedbackBanner tone="danger">
              {getApiErrorMessage(error, 'Não foi possível carregar os dados de exportação.')}
            </FeedbackBanner>
          )
          : <StatePanel state="loading" title="A carregar as datas de exportação" />}
      </div>
    )
  }

  const dateFrom = range?.from ?? context.date_from ?? ''
  const dateTo = range?.to ?? context.date_to ?? ''
  const validationError = validateDateRange(dateFrom, dateTo)
  const isBusy = download.isPending
  const history = context.history ?? []

  const changeFrom = (value) => {
    setDownloadError('')
    setRange({ from: value, to: dateTo })
  }
  const changeTo = (value) => {
    setDownloadError('')
    setRange({ from: dateFrom, to: value })
  }
  const startDownload = async (mode) => {
    if (isBusy || validationError) return
    setDownloadError('')
    try {
      await download.mutateAsync({ dateFrom, dateTo, mode })
    } catch (failure) {
      setDownloadError(downloadErrorMessage(failure))
    }
  }

  return (
    <div className="exports-page">
      {header}
      {isError && (
        <div className="exports-error">
          <FeedbackBanner tone="danger">
            {getApiErrorMessage(error, 'Não foi possível atualizar os dados de exportação.')}
          </FeedbackBanner>
        </div>
      )}

      <section className="exports-section" aria-labelledby="exports-dates-title">
        <h2 id="exports-dates-title" className="h5 exports-section__title">Datas</h2>
        <div className="exports-dates">
          <div className="exports-dates__field">
            <label className="form-label" htmlFor="exports-date-from">Data inicial</label>
            <PortugueseDateInput
              id="exports-date-from"
              value={dateFrom}
              onChange={changeFrom}
            />
          </div>
          <div className="exports-dates__field">
            <label className="form-label" htmlFor="exports-date-to">Data final</label>
            <PortugueseDateInput
              id="exports-date-to"
              value={dateTo}
              onChange={changeTo}
            />
          </div>
        </div>
        {((context.unpublished_warning && !validationError) || validationError) && (
          <div className="exports-notices">
            {context.unpublished_warning && !validationError && (
              <FeedbackBanner tone="warning">
                Estas semanas ainda não estão publicadas
              </FeedbackBanner>
            )}
            {validationError && (
              <FeedbackBanner tone="danger">{validationError}</FeedbackBanner>
            )}
          </div>
        )}
        <p className="exports-summary">
          <span>{countLabel(context.active_class_count, 'turma ativa', 'turmas ativas')}</span>
          <span>{countLabel(context.active_teacher_count, 'professor ativo', 'professores ativos')}</span>
          <span>Revisão {context.revision_number}</span>
        </p>
      </section>

      <section
        className="exports-section"
        aria-labelledby="exports-pdf-title"
        aria-busy={isBusy || undefined}
      >
        <h2 id="exports-pdf-title" className="h5 exports-section__title">PDF</h2>
        <div className="exports-actions">
          <CButton
            color="primary"
            disabled={isBusy || Boolean(validationError)}
            onClick={() => void startDownload('classes')}
          >
            Horários das turmas (PDF)
          </CButton>
          <CButton
            color="primary"
            variant="outline"
            disabled={isBusy || Boolean(validationError)}
            onClick={() => void startDownload('teachers')}
          >
            Horários dos professores (PDF)
          </CButton>
          <CButton
            color="secondary"
            variant="outline"
            disabled={isBusy || Boolean(validationError)}
            onClick={() => void startDownload('zip')}
          >
            Um PDF para cada (ZIP)
          </CButton>
        </div>
        <p className="exports-status" role="status" aria-live="polite">
          {isBusy ? 'A preparar ficheiro…' : '\u00A0'}
        </p>
        {downloadError && (
          <div className="exports-error">
            <FeedbackBanner tone="danger">{downloadError}</FeedbackBanner>
          </div>
        )}
      </section>

      {isEschoolingError && (
        <section className="exports-section" aria-label="eSchooling">
          <FeedbackBanner tone="danger">
            {getApiErrorMessage(eschoolingError, 'Não foi possível carregar os dados do eSchooling.')}
          </FeedbackBanner>
        </section>
      )}

      {eschooling?.enabled === true && !isEschoolingError && !localEschoolingDisabled && (
        <EschoolingPanel
          data={eschooling}
          dateFrom={dateFrom}
          dateTo={dateTo}
          validationError={validationError}
        />
      )}

      <section className="exports-section" aria-labelledby="exports-history-title">
        <h2 id="exports-history-title" className="h5 exports-section__title">Registo de exportações</h2>
        {history.length === 0 ? (
          <StatePanel
            state="empty"
            compact
            title="Ainda não há exportações."
            description="As exportações que fizer aparecem aqui."
          />
        ) : (
          <div className="exports-table-scroll">
            <CTable small className="exports-table align-middle" aria-label="Registo de exportações">
              <CTableHead>
                <CTableRow>
                  <CTableHeaderCell scope="col">Quando</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Tipo</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Datas</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Revisão</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Quem</CTableHeaderCell>
                  <CTableHeaderCell scope="col">Tamanho</CTableHeaderCell>
                </CTableRow>
              </CTableHead>
              <CTableBody>
                {history.map((row, index) => (
                  <CTableRow key={`${row.created_at}-${row.export_kind}-${row.sha256 ?? index}`}>
                    <CTableDataCell data-label="Quando" className="text-nowrap">{formatDateTime(row.created_at)}</CTableDataCell>
                    <CTableDataCell data-label="Tipo" className="text-nowrap">{kindLabel(row.export_kind)}</CTableDataCell>
                    <CTableDataCell data-label="Datas" className="text-nowrap">
                      {formatDate(row.date_from)} – {formatDate(row.date_to)}
                    </CTableDataCell>
                    <CTableDataCell data-label="Revisão">{row.revision_number}</CTableDataCell>
                    <CTableDataCell data-label="Quem">{row.exported_by_name || '—'}</CTableDataCell>
                    <CTableDataCell data-label="Tamanho" className="text-nowrap">{formatFileSize(row.file_size_bytes)}</CTableDataCell>
                  </CTableRow>
                ))}
              </CTableBody>
            </CTable>
          </div>
        )}
      </section>
    </div>
  )
}

export default Exports
