import { useId, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { toast } from 'react-hot-toast'
import { CButton, CCol, CFormInput, CFormSelect, CModal, CModalBody, CModalHeader, CModalTitle, CNav, CNavItem, CNavLink, CRow } from '@coreui/react'
import CIcon from '@coreui/icons-react'
import { cilPlus } from '@coreui/icons'
import ConfirmationModal from '../components/ConfirmationModal'
import FeedbackBanner from '../components/FeedbackBanner'
import PageHeader from '../components/PageHeader'
import StatePanel from '../components/StatePanel'
import { useBuildings, useClasses, useCourses, useRooms, useSubjects } from '../features/catalog/data'
import { useMembers, useTeachers } from '../features/members/data'
import { useDeleteRule, useSchoolRules, useSetRuleStatus } from '../features/schoolRules/data'
import { getRuleErrorMessage } from '../features/schoolRules/errors'
import RuleForm from '../features/schoolRules/RuleForm'
import RuleRow from '../features/schoolRules/RuleRow'
import { KIND_LABELS, ruleType } from '../features/schoolRules/ruleModel'
import StudentGroups from '../features/studentGroups/StudentGroups'
import { useAttemptScope } from '../hooks/useAttemptScope'
import { TXT } from '../utils/terminology'

const FILTERS = {
  IN_FORCE: ['Em vigor', (rule) => rule.effective_status === 'ACTIVE' && rule.state === 'IN_FORCE'],
  NOT_STARTED: ['Ainda não começou', (rule) => rule.effective_status === 'ACTIVE' && rule.state === 'NOT_STARTED'],
  TO_CONFIRM: ['Por confirmar', (rule) => rule.effective_status === 'TO_CONFIRM'],
  OFF: ['Desligada', (rule) => rule.effective_status === 'OFF'],
}

const searchable = (text) => text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase('pt-PT')
const toConfirmFirst = (left, right) => (
  Number(right.effective_status === 'TO_CONFIRM') - Number(left.effective_status === 'TO_CONFIRM')
)

function noticeText(count) {
  return count === 1
    ? 'Há 1 regra por confirmar. Não se aplica até a confirmar.'
    : `Há ${count} regras por confirmar. Não se aplicam até as confirmar.`
}

const SchoolRules = () => {
  const rules = useSchoolRules()
  const teachers = useTeachers()
  const members = useMembers()
  const classes = useClasses()
  const subjects = useSubjects()
  const courses = useCourses()
  const rooms = useRooms()
  const buildings = useBuildings()
  const setStatus = useSetRuleStatus()
  const remove = useDeleteRule()
  const attemptScope = useAttemptScope()
  const editorTitleId = useId()
  const [searchParams, setSearchParams] = useSearchParams()
  const showGroups = searchParams.get('tab') === 'grupos'
  const showTab = (groups) => setSearchParams((previous) => {
    const next = new URLSearchParams(previous)
    if (groups) next.set('tab', 'grupos')
    else next.delete('tab')
    return next
  })

  const [history, setHistory] = useState(false)
  const [filter, setFilter] = useState('')
  const [kind, setKind] = useState('')
  const [search, setSearch] = useState('')
  const [editor, setEditor] = useState(null)
  const [deleting, setDeleting] = useState(null)

  // Only the team list says who no longer teaches; the server refuses them.
  const notTeaching = new Set((members.data?.items ?? [])
    .filter((member) => !member.capabilities.includes('teacher'))
    .map((member) => member.teacher_id))
  const teaching = { ...teachers, data: teachers.data?.filter((teacher) => !notTeaching.has(teacher.id)) }
  const all = rules.data ?? []
  const toConfirm = all.filter((rule) => rule.state !== 'ENDED' && rule.effective_status === 'TO_CONFIRM').length
  const inTab = all.filter((rule) => (rule.state === 'ENDED') === history)
  const visible = inTab
    .filter((rule) => !filter || FILTERS[filter][1](rule))
    .filter((rule) => !kind || ruleType(rule) === kind)
    .filter((rule) => searchable(rule.sentence).includes(searchable(search.trim())))
    .sort(toConfirmFirst)

  const run = async (mutation, variables, done, fallback) => {
    const attempt = attemptScope.capture()
    try {
      await mutation.mutateAsync(variables)
      if (!attemptScope.isCurrent(attempt)) return false
      toast.success(done)
      return true
    } catch (error) {
      if (attemptScope.isCurrent(attempt)) toast.error(getRuleErrorMessage(error, fallback))
      return false
    }
  }
  const changeStatus = (rule, status) => run(
    setStatus,
    { id: rule.id, status },
    status === 'OFF' ? 'Regra desligada.' : 'Regra ligada.',
    'Não foi possível alterar a regra.',
  )
  const confirmDelete = async () => {
    if (!deleting) return
    const succeeded = await run(remove, deleting.id, 'Regra removida.', 'Não foi possível remover a regra.')
    if (succeeded) setDeleting(null)
  }

  let content
  if (rules.isLoading) {
    content = <StatePanel state="loading" title="A carregar regras…" compact />
  } else if (rules.isError) {
    content = (
      <FeedbackBanner
        tone="warning"
        action={<CButton color="link" className="p-0" onClick={() => rules.refetch()}>Tentar novamente</CButton>}
      >
        {getRuleErrorMessage(rules.error, 'Não foi possível carregar as regras.')}
      </FeedbackBanner>
    )
  } else if (visible.length === 0) {
    content = inTab.length
      ? <StatePanel state="empty" title="Nenhuma regra com estes filtros" compact />
      : (
        <StatePanel
          state="empty"
          title={history ? 'Ainda não há regras terminadas' : 'Sem regras'}
          description={history ? undefined : 'Crie uma regra para pausas, limites ou exceções do horário.'}
          compact
        />
      )
  } else {
    content = (
      <ul className="list-group list-group-flush" aria-label="Lista de regras">
        {visible.map((rule) => (
          <RuleRow
            key={rule.id}
            rule={rule}
            disabled={setStatus.isPending || remove.isPending}
            onEdit={(item) => setEditor({ rule: item })}
            onCopy={(item) => setEditor({ rule: item, isCopy: true })}
            onStatus={changeStatus}
            onDelete={setDeleting}
          />
        ))}
      </ul>
    )
  }

  let editorTitle = 'Nova regra'
  if (editor?.isCopy) editorTitle = 'Nova regra (cópia)'
  else if (editor?.rule) editorTitle = 'Editar regra'

  return (
    <div>
      <PageHeader title="Regras">
        {!showGroups && (
          <CButton color="primary" className="d-flex align-items-center gap-2" onClick={() => setEditor({})}>
            <CIcon icon={cilPlus} />
            Nova regra
          </CButton>
        )}
      </PageHeader>

      <CNav variant="tabs" role="tablist" aria-label="Tipo de regras" className="mb-3">
        {[[false, 'Regras'], [true, 'Grupos']].map(([value, label]) => (
          <CNavItem key={label}>
            <CNavLink as="button" type="button" role="tab" aria-selected={showGroups === value} active={showGroups === value} onClick={() => showTab(value)}>
              {label}
            </CNavLink>
          </CNavItem>
        ))}
      </CNav>

      {showGroups ? <StudentGroups teachers={teaching} rooms={rooms} subjects={subjects} classes={classes} /> : (
        <>
          {toConfirm > 0 && <div className="mb-3"><FeedbackBanner tone="warning">{noticeText(toConfirm)}</FeedbackBanner></div>}

          <CNav variant="underline" role="tablist" aria-label="Estado das regras" className="mb-3">
            {[[false, 'Atuais'], [true, 'Histórico']].map(([value, label]) => (
              <CNavItem key={label}>
                <CNavLink as="button" type="button" role="tab" aria-selected={history === value} active={history === value} onClick={() => setHistory(value)}>
                  {label}
                </CNavLink>
              </CNavItem>
            ))}
          </CNav>

          <CRow className="g-3 mb-3">
            <CCol md={5}>
              <CFormInput id="rules-search" type="search" label="Procurar" value={search} onChange={(event) => setSearch(event.target.value)} />
            </CCol>
            <CCol sm={6} md={3}>
              <CFormSelect id="rules-state" label="Estado" value={filter} onChange={(event) => setFilter(event.target.value)}>
                <option value="">Todos</option>
                {Object.entries(FILTERS).map(([value, [label]]) => <option key={value} value={value}>{label}</option>)}
              </CFormSelect>
            </CCol>
            <CCol sm={6} md={4}>
              <CFormSelect id="rules-kind" label="Tipo" value={kind} onChange={(event) => setKind(event.target.value)}>
                <option value="">Todos</option>
                {Object.entries(KIND_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </CFormSelect>
            </CCol>
          </CRow>

          {content}
        </>
      )}

      <CModal aria-labelledby={editorTitleId} visible={editor !== null} onClose={() => setEditor(null)} size="lg" backdrop="static" scrollable>
        <CModalHeader>
          <CModalTitle id={editorTitleId}>{editorTitle}</CModalTitle>
        </CModalHeader>
        <CModalBody>
          {editor && (
            <RuleForm
              rule={editor.rule}
              isCopy={editor.isCopy}
              teachers={teaching}
              classes={classes}
              subjects={subjects}
              courses={courses}
              rooms={rooms}
              buildings={buildings}
              onSaved={() => setEditor(null)}
              onCancel={() => setEditor(null)}
            />
          )}
        </CModalBody>
      </CModal>

      <ConfirmationModal
        visible={deleting !== null}
        onClose={() => { if (!remove.isPending) setDeleting(null) }}
        onConfirm={() => { void confirmDelete() }}
        title="Remover regra"
        message={`A regra «${deleting?.sentence ?? ''}» será apagada. As aulas publicadas não mudam.`}
        confirmText={TXT.REMOVE}
        pendingText="A remover…"
        isLoading={remove.isPending}
      />
    </div>
  )
}

export default SchoolRules
