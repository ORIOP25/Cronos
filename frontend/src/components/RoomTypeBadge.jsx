import { CBadge } from '@coreui/react'

const isPlainRoomType = (roomType) => (
  !roomType?.name
  || Boolean(roomType.is_normal)
  || Boolean(roomType.is_fixed)
  || roomType.name.trim().toLowerCase() === 'normal'
)

const RoomTypeBadge = ({ roomType }) => {
  if (isPlainRoomType(roomType)) {
    return <span>{roomType?.name || '—'}</span>
  }
  return <CBadge color="secondary" shape="rounded-pill">{roomType.name}</CBadge>
}

export default RoomTypeBadge
