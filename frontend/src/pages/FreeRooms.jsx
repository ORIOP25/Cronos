import { useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import StatePanel from '../components/StatePanel'
import { isDayOutside, useFreeRooms } from '../features/freeRooms/data'
import { isUnavailableLink } from '../utils/publicRequest'
import { DAY_LABELS } from '../constants'
import { addDays } from '../utils/formatUtils'

const DAY_PATTERN = /^\d{4}-\d{2}-\d{2}$/

function isIsoDay(value) {
  if (!DAY_PATTERN.test(value ?? '')) return false
  const [year, month, day] = value.split('-').map(Number)
  const date = new Date(year, month - 1, day, 12)
  return date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day
}

function dayLabel(isoDay, today) {
  const monthDay = new Date(`${isoDay}T12:00:00`).toLocaleDateString('pt-PT', {
    day: 'numeric',
    month: 'long',
  })
  if (isoDay === today) return `Hoje, ${monthDay}`
  if (isoDay === addDays(today, 1)) return `Amanhã, ${monthDay}`
  const weekday = DAY_LABELS[(new Date(`${isoDay}T12:00:00`).getDay() + 6) % 7]
  return `${weekday}, ${monthDay}`
}

function dayOptions(today, lastDay) {
  const options = []
  for (let day = today; day && day <= lastDay; day = addDays(day, 1)) {
    options.push({ value: day, label: dayLabel(day, today) })
  }
  return options
}

function roomMeta(room) {
  const places = `${room.capacity} ${room.capacity === 1 ? 'lugar' : 'lugares'}`
  if (!room.computers) return places
  return `${places}, ${room.computers} ${room.computers === 1 ? 'computador' : 'computadores'}`
}

function FreeRoomsHead() {
  return (
    <>
      <title>Salas livres</title>
      <meta name="robots" content="noindex, nofollow" />
    </>
  )
}

function RoomRow({ room }) {
  return (
    <li className="free-rooms__room">
      <div className="free-rooms__room-info">
        <strong className="free-rooms__room-name">{room.name}</strong>
        <span className="free-rooms__room-meta">{roomMeta(room)}</span>
      </div>
      <ul className="free-rooms__hours">
        {room.free.map((interval, index) => (
          <li
            key={`${interval.start_time}-${interval.end_time}-${index}`}
            className="free-rooms__tag"
            aria-label={`Livre das ${interval.start_time} às ${interval.end_time}`}
          >
            <span aria-hidden="true">{interval.start_time} a {interval.end_time}</span>
          </li>
        ))}
      </ul>
    </li>
  )
}

function BuildingRooms({ building, showHeading }) {
  return (
    <section className="free-rooms__building">
      {showHeading && <h3 className="free-rooms__building-name">{building.name}</h3>}
      <ul className="free-rooms__rooms">
        {building.rooms.map((room) => <RoomRow key={room.name} room={room} />)}
      </ul>
    </section>
  )
}

function FreeRoomsFilters({
  frame,
  day,
  onDayChange,
  buildingNames,
  showBuildingSelect,
  selectedBuilding,
  onBuildingChange,
}) {
  return (
    <>
      <h1 className="free-rooms__school h3">{frame.school_name}</h1>
      <h2 className="free-rooms__title h4">Salas livres</h2>
      <div className="free-rooms__filters">
        <div className="free-rooms__field">
          <label className="form-label fw-semibold" htmlFor="free-rooms-day">Dia</label>
          <select
            id="free-rooms-day"
            className="form-select"
            value={day}
            onChange={(event) => onDayChange(event.target.value)}
          >
            {dayOptions(frame.today, frame.last_day).map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </div>
        {showBuildingSelect && (
          <div className="free-rooms__field">
            <label className="form-label fw-semibold" htmlFor="free-rooms-building">Edifício</label>
            <select
              id="free-rooms-building"
              className="form-select"
              value={selectedBuilding}
              onChange={(event) => onBuildingChange(event.target.value)}
            >
              <option value="">Todos</option>
              {buildingNames.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </div>
        )}
      </div>
    </>
  )
}

export default function FreeRooms() {
  const { token } = useParams()
  const [searchParams, setSearchParams] = useSearchParams()
  const [selectedBuilding, setSelectedBuilding] = useState('')
  const rawDay = searchParams.get('dia')
  const urlDay = isIsoDay(rawDay) ? rawDay : null
  const query = useFreeRooms(token, urlDay)
  const answer = query.data
  const unavailable = isUnavailableLink(query.error)
  const dayOutside = isDayOutside(query.error)

  useEffect(() => {
    if (rawDay && !urlDay) {
      setSearchParams((current) => {
        const next = new URLSearchParams(current)
        next.delete('dia')
        return next
      }, { replace: true })
    }
  }, [rawDay, urlDay, setSearchParams])

  useEffect(() => {
    if (urlDay && dayOutside) {
      setSearchParams((current) => {
        const next = new URLSearchParams(current)
        next.delete('dia')
        return next
      }, { replace: true })
    }
  }, [urlDay, dayOutside, setSearchParams])

  const chooseDay = (nextDay) => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current)
      next.set('dia', nextDay)
      return next
    }, { replace: true })
  }

  const frame = unavailable || (query.error && !dayOutside) ? null : answer
  const buildingNames = frame ? frame.buildings.map((building) => building.name) : []
  if (frame && selectedBuilding && !buildingNames.includes(selectedBuilding)) {
    buildingNames.push(selectedBuilding)
  }
  const selectedDay = frame && urlDay && urlDay >= frame.today && urlDay <= frame.last_day
    ? urlDay
    : (frame?.today ?? '')

  let content
  if (unavailable) {
    content = (
      <StatePanel
        state="empty"
        title="Esta ligação não está disponível."
        description="Peça a ligação atual à escola."
      />
    )
  } else if (query.error && !dayOutside) {
    content = (
      <StatePanel
        state="error"
        title="Não foi possível carregar as salas livres."
        description="Verifique a ligação e tente novamente."
        action={<button className="btn btn-primary" type="button" onClick={() => query.refetch()}>Tentar novamente</button>}
      />
    )
  } else if (!answer || query.isLoading || query.isPlaceholderData || dayOutside) {
    content = <StatePanel state="loading" title="A carregar as salas livres" />
  } else if (answer.state === 'NO_LESSONS') {
    content = <StatePanel state="empty" title="Neste dia não há aulas." description="Escolha outro dia." />
  } else if (answer.state === 'NO_SCHEDULE') {
    content = <StatePanel state="empty" title="O horário ainda não está disponível." />
  } else {
    const displayed = answer.buildings.filter((building) => (
      building.rooms.length > 0 && (!selectedBuilding || building.name === selectedBuilding)
    ))
    if (displayed.length === 0) {
      content = (
        <StatePanel
          state="empty"
          title={selectedBuilding ? 'Nenhuma sala livre neste edifício neste dia.' : 'Nenhuma sala livre neste dia.'}
        />
      )
    } else {
      const showHeadings = answer.buildings.length > 1
      content = displayed.map((building) => (
        <BuildingRooms key={building.name} building={building} showHeading={showHeadings} />
      ))
    }
  }

  return (
    <main className="free-rooms p-4">
      <FreeRoomsHead />
      <div className="free-rooms__content">
        {frame && (
          <FreeRoomsFilters
            frame={frame}
            day={selectedDay}
            onDayChange={chooseDay}
            buildingNames={buildingNames}
            showBuildingSelect={buildingNames.length > 1 || Boolean(selectedBuilding)}
            selectedBuilding={selectedBuilding}
            onBuildingChange={setSelectedBuilding}
          />
        )}
        {content}
      </div>
    </main>
  )
}
