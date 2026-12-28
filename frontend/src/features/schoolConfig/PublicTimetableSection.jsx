import PublicLinkSection from './PublicLinkSection'
import {
  usePublicTimetable,
  useRegeneratePublicTimetable,
  useSetPublicTimetableEnabled,
} from './data'

export default function PublicTimetableSection() {
  return (
    <PublicLinkSection
      sectionId="public-timetable"
      heading="Horário das turmas para os alunos"
      description="Quem tiver o link vê o horário aprovado de cada turma, sem conta. Mostra só a disciplina e a sala, nunca os professores."
      switchLabel="Mostrar o horário das turmas num link público"
      loadingText="A carregar o horário público…"
      loadErrorText="Não foi possível carregar o horário público."
      saveErrorText="Não foi possível guardar o horário público."
      linkPath="/horario/"
      useLinkSettings={usePublicTimetable}
      useSetLinkEnabled={useSetPublicTimetableEnabled}
      useRegenerateLink={useRegeneratePublicTimetable}
    />
  )
}
