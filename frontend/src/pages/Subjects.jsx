import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import PageHeader from '../components/PageHeader'
import {
  CBadge,
  CButton,
  CCol,
  CDropdown,
  CDropdownItem,
  CDropdownMenu,
  CDropdownToggle,
  CFormInput,
  CFormSelect,
  CRow,
} from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPlus } from '@coreui/icons'

import SmartTable from '../components/SmartTable'
import GenericModalForm from '../components/GenericModalForm'
import SubjectForm from '../components/Forms/SubjectForm'
import RoomTypeBadge from '../components/RoomTypeBadge'
import ConfirmationModal from '../components/ConfirmationModal'
import { TECHNOLOGICAL_BLOCK_DEFAULT } from '../utils/subjectBlocks'
import { getApiErrorMessage } from '../utils/apiErrors'
import { useAttemptScope } from '../hooks/useAttemptScope'

// Hooks de Dados
import {
  useSubjects,
  useCreateSubject,
  useUpdateSubject,
  useDeleteSubject,
  useUpdateSubjectBlockSettings,
} from '../features/catalog/data'

const NEW_MODULE_WARNING = 'Disciplina atualizada. Os módulos novos não foram marcados nas turmas. Marque-os nas turmas que os vão ter.'
const SUBJECT_REMOVAL_EFFECTS = 'As associações a turmas e cursos serão retiradas e o histórico de horários e progresso será preservado. Se estiver no horário atual, a remoção é bloqueada.'

const BATCH_ACTIONS = [
  {
    label: 'Marcar como tecnológicas',
    changes: { is_technological: true, ...TECHNOLOGICAL_BLOCK_DEFAULT },
    effect: 'Ficam tecnológicas, com 2 a 4 horas seguidas, no máximo 4 por dia e num só turno. Os valores que já tinham são substituídos.',
  },
  {
    label: 'Marcar como concentradas',
    changes: { is_concentrated: true },
    effect: 'Cada professor acaba a disciplina numa turma antes de começar na seguinte.',
  },
  {
    label: 'Retirar a marca tecnológica',
    changes: { is_technological: false, block_min: null, block_max: null, block_day_max: null, block_single_shift: false },
    effect: 'Deixam de ser tecnológicas e ficam sem regras de blocos.',
  },
  {
    label: 'Retirar a marca concentrada',
    changes: { is_concentrated: false },
    effect: 'Deixam de ser concentradas.',
  },
  {
    label: 'Marcar que precisam de computadores',
    changes: { requires_computers: true },
    effect: 'As aulas desta disciplina ficam só em salas com computadores.',
  },
  {
    label: 'Retirar a marca de computadores',
    changes: { requires_computers: false },
    effect: 'As aulas desta disciplina deixam de precisar de computadores.',
  },
]

const MARK_FILTERS = {
  technological: ['Tecnológicas', (subject) => subject.is_technological],
  'not-technological': ['Não tecnológicas', (subject) => !subject.is_technological],
  concentrated: ['Concentradas', (subject) => subject.is_concentrated],
  'not-concentrated': ['Não concentradas', (subject) => !subject.is_concentrated],
  computers: ['Precisam de computadores', (subject) => subject.requires_computers],
  'not-computers': ['Não precisam de computadores', (subject) => !subject.requires_computers],
}

const searchKey = (text) => text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase('pt-PT')
const countLabel = (count) => `${count} ${count === 1 ? 'disciplina' : 'disciplinas'}`

const Marks = ({ subject }) => {
  if (!subject.is_technological && !subject.is_concentrated && !subject.requires_computers) return '—'
  return (
    <span className="d-inline-flex flex-wrap gap-1">
      {subject.is_technological && <CBadge color="secondary" shape="rounded-pill">Tecnológica</CBadge>}
      {subject.is_concentrated && <CBadge color="secondary" shape="rounded-pill">Concentrada</CBadge>}
      {subject.requires_computers && <CBadge color="secondary" shape="rounded-pill">Computadores</CBadge>}
    </span>
  )
}

const Subjects = ({ readOnly = false, allowedActions }) => {
  const navigate = useNavigate()
  const [modalVisible, setModalVisible] = useState(false)
  const [selectedItem, setSelectedItem] = useState(null)
  const [search, setSearch] = useState('')
  const [mark, setMark] = useState('')
  const [batch, setBatch] = useState(null)

  // 1. Acesso aos Dados
  const { data: subjects, isLoading, isError, error, refetch } = useSubjects()
  const createMutation = useCreateSubject()
  const updateMutation = useUpdateSubject()
  const deleteMutation = useDeleteSubject()
  const blockSettingsMutation = useUpdateSubjectBlockSettings()
  const attemptScope = useAttemptScope()
  const isTutorial = Array.isArray(allowedActions)
  const canUpdate = !readOnly && (!isTutorial || allowedActions.includes('UPDATE_SUBJECT'))
  const canOpenDetails = canUpdate || readOnly
  const canCreate = !isTutorial && !readOnly
  const canDelete = !isTutorial && !readOnly

  // 2. Definição das Colunas
  const columns = [
    { key: 'name', label: 'Disciplina' },
    { key: 'room_type', label: 'Tipo de sala', render: (subject) => <RoomTypeBadge roomType={subject.room_type} /> },
    { key: 'marks', label: 'Marcas', render: (subject) => <Marks subject={subject} /> }
  ]

  const query = searchKey(search.trim())
  const visibleSubjects = (subjects || []).filter((subject) => (
    searchKey(subject.name).includes(query) && (!mark || MARK_FILTERS[mark][1](subject))
  ))
  const isFiltered = Boolean(subjects?.length) && !visibleSubjects.length

  // --- Handlers ---

  const handleCreate = () => {
    if (!canCreate) return
    // Wizard: Sempre começa do zero (Opção A - Decisão Arquitetural)
    setSelectedItem(null)
    setModalVisible(true)
  }

  const handleEdit = (item) => {
    if (!canOpenDetails) return
    setSelectedItem(item)
    setModalVisible(true)
  }

  const handleDelete = (id) => canDelete ? deleteMutation.mutateAsync(id) : Promise.resolve()

  const handleFormSubmit = async (formData) => {
    const attempt = attemptScope.capture()
    try {
      if (selectedItem) {
        await updateMutation.mutateAsync({ id: selectedItem.id, ...formData })
        if (!attemptScope.isCurrent(attempt)) return
        const addsModule = (formData.modules || []).some((module) => module.id == null)
        toast.success(addsModule ? NEW_MODULE_WARNING : 'Disciplina atualizada.')
      } else {
        await createMutation.mutateAsync(formData)
        if (!attemptScope.isCurrent(attempt)) return
        toast.success('Disciplina criada.')
      }
      setModalVisible(false)
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      return getApiErrorMessage(error, 'Não foi possível guardar a disciplina. Tente novamente.')
    }
  }

  const applyBatch = async () => {
    const { action, subjectIds, clearSelection } = batch
    const attempt = attemptScope.capture()
    try {
      await blockSettingsMutation.mutateAsync({ subject_ids: subjectIds, ...action.changes })
      if (!attemptScope.isCurrent(attempt)) return
      clearSelection()
      toast.success(`${countLabel(subjectIds.length)} ${subjectIds.length === 1 ? 'atualizada' : 'atualizadas'}.`)
    } catch (error) {
      if (!attemptScope.isCurrent(attempt)) return
      toast.error(getApiErrorMessage(error, 'Não foi possível atualizar as disciplinas. Tente novamente.'))
    }
    setBatch(null)
  }

  const renderBatchActions = (selected, clearSelection) => (
    <CDropdown>
      <CDropdownToggle color="secondary" variant="outline" size="sm">Marcar</CDropdownToggle>
      <CDropdownMenu>
        {BATCH_ACTIONS.map((action) => (
          <CDropdownItem key={action.label} as="button" type="button" onClick={() => setBatch({ action, subjectIds: selected.map((subject) => subject.id), clearSelection })}>
            {action.label}
          </CDropdownItem>
        ))}
      </CDropdownMenu>
    </CDropdown>
  )

  const activeMutation = selectedItem ? updateMutation : createMutation

  return (
    <div className="p-4">
      <PageHeader title="Disciplinas">
      {canCreate && <>
        <CButton color="secondary" variant="outline" onClick={() => navigate('/imports?resource=subjects')}>Importar CSV</CButton>
        <CButton color="primary" onClick={handleCreate} className="d-flex align-items-center gap-2" data-tutorial-target="new-subject">
          <CIcon icon={cilPlus} />
          Nova disciplina
        </CButton>
      </>}
      </PageHeader>

      {!isTutorial && Boolean(subjects?.length) && (
        <CRow className="g-3 mb-3">
          <CCol sm={7} md={5}>
            <CFormInput id="subjects-search" type="search" label="Procurar" value={search} onChange={(event) => setSearch(event.target.value)} />
          </CCol>
          <CCol sm={5} md={3}>
            <CFormSelect id="subjects-mark" label="Marca" value={mark} onChange={(event) => setMark(event.target.value)}>
              <option value="">Todas</option>
              {Object.entries(MARK_FILTERS).map(([value, [label]]) => <option key={value} value={value}>{label}</option>)}
            </CFormSelect>
          </CCol>
        </CRow>
      )}

      <SmartTable
            columns={columns}
            data={visibleSubjects}
            bulkActions={canUpdate ? renderBatchActions : undefined}
            emptyTitle={isFiltered ? 'Nenhuma disciplina corresponde à procura.' : undefined}
            emptyHint={isFiltered ? 'Mude o texto ou a marca.' : undefined}
            isLoading={isLoading}
            isError={isError}
            error={error}
            onRetry={() => refetch()}
            actions={true}
            onEdit={handleEdit}
            onDelete={handleDelete}
            allowEdit={canOpenDetails}
            allowDelete={canDelete}
            readOnly={readOnly}
            getRowLabel={(subject) => subject.name}
            deleteMessage={`Remover esta disciplina? ${SUBJECT_REMOVAL_EFFECTS}`}
            bulkDeleteMessage={SUBJECT_REMOVAL_EFFECTS}
          />

      <ConfirmationModal
        visible={batch !== null}
        onClose={() => setBatch(null)}
        onConfirm={() => void applyBatch()}
        title={batch?.action.label}
        confirmText="Aplicar"
        pendingText="A aplicar…"
        variant="primary"
        message={batch && (
          <>
            <p className="mb-2">Vai mudar {countLabel(batch.subjectIds.length)}.</p>
            <p className="small text-muted mb-0">{batch.action.effect}</p>
          </>
        )}
        isLoading={blockSettingsMutation.isPending}
      />

      {/* MODAL COM WIZARD (Opção A: Criação com módulos) */}
      <GenericModalForm
        visible={modalVisible}
        onClose={() => setModalVisible(false)}
        title="Disciplina"
        initialData={selectedItem}
        FormComponent={SubjectForm}
        onSubmit={handleFormSubmit}
        isLoading={activeMutation.isPending}
        tutorialTarget="subject-form"
        readOnly={readOnly}
      />
    </div>
  )
}

export default Subjects
