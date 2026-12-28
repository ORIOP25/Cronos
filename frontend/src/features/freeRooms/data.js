import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { getJson } from '../../utils/publicRequest'

function freeRoomsEndpoint(token) {
  const apiBaseUrl = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '')
  return `${apiBaseUrl}/public/free-rooms/${encodeURIComponent(token)}`
}

export function isDayOutside(error) {
  return error?.response?.status === 422
}

export function useFreeRooms(token, day) {
  return useQuery({
    queryKey: ['public-free-rooms', token, day ?? null],
    enabled: Boolean(token),
    queryFn: () => {
      const endpoint = freeRoomsEndpoint(token)
      return getJson(day ? `${endpoint}?day=${encodeURIComponent(day)}` : endpoint)
    },
    placeholderData: keepPreviousData,
    staleTime: 0,
    refetchOnWindowFocus: true,
    retry: false,
  })
}
