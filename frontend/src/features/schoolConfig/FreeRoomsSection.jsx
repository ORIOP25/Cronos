import PublicLinkSection from './PublicLinkSection'
import {
  useFreeRooms,
  useRegenerateFreeRooms,
  useSetFreeRoomsEnabled,
} from './data'

export default function FreeRoomsSection() {
  return (
    <PublicLinkSection
      sectionId="free-rooms"
      heading="Link das salas livres"
      description="Uma página sem conta mostra as salas livres de cada dia. Não mostra turmas, professores nem disciplinas."
      switchLabel="Mostrar as salas livres num link público"
      loadingText="A carregar as salas livres…"
      loadErrorText="Não foi possível carregar as salas livres."
      saveErrorText="Não foi possível guardar as salas livres."
      linkPath="/salas-livres/"
      useLinkSettings={useFreeRooms}
      useSetLinkEnabled={useSetFreeRoomsEnabled}
      useRegenerateLink={useRegenerateFreeRooms}
    />
  )
}
