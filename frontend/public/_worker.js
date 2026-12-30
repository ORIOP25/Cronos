const PUBLIC_ROUTES = new Set([
  '/',
  '/vantagens',
  '/como-funciona',
  '/sobre',
  '/ajuda',
  '/contacto',
  '/privacidade',
  '/termos',
  '/dpa',
  '/cookies',
  '/about',
  '/contact',
  '/privacy',
])

const APPLICATION_ROUTES = new Set([
  '/dashboard',
  '/imports',
  '/exports',
  '/members',
  '/rooms',
  '/subjects',
  '/courses',
  '/config',
  '/schedules',
  '/absences',
  '/lesson-approvals',
  '/school-rules',
  '/my-schedules',
  '/my-progress',
  '/my-availability',
  '/foundation',
  '/foundation/waiting',
  '/guide',
  '/recuperar-palavra-passe',
])

const AUTH_ROUTE_PATTERN = /^\/(?:login|register|sign-in|sign-up)(?:\/.*)?$/
// The public class timetable and free rooms pages are reachable by their secret links only; never index them.
const PUBLIC_TIMETABLE_ROUTE_PATTERN = /^\/(?:horario|salas-livres)\/[A-Za-z0-9_-]{16,64}$/
const COURSE_ROUTE_PATTERNS = [
  /^\/courses\/[^/]+$/,
  /^\/courses\/[^/]+\/classes\/[^/]+$/,
  /^\/courses\/[^/]+\/classes\/[^/]+\/subjects$/,
]

const SECURITY_HEADERS = {
  'Content-Security-Policy': "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; script-src 'self' https://clerk.cronos.pt https://challenges.cloudflare.com https://*.protect.clerk.com; connect-src 'self' https://api.cronos.pt https://clerk.cronos.pt https://*.protect.clerk.com:* https://challenges.cloudflare.com; img-src 'self' data: https://img.clerk.com; font-src 'self' data:; style-src 'self' 'unsafe-inline'; worker-src 'self' blob:; frame-src 'self' https://challenges.cloudflare.com https://*.protect.clerk.com; upgrade-insecure-requests",
  'X-Frame-Options': 'DENY',
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'strict-origin-when-cross-origin',
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=()',
  'Strict-Transport-Security': 'max-age=31536000; includeSubDomains',
}

const CACHE_CONTROL = {
  noStore: 'no-store',
  publicAsset: 'no-cache, max-age=0, must-revalidate',
  hashedAsset: 'public, max-age=31536000, immutable',
}

// The application calls both on every start. Without this, the browser opens the
// connections only after it has downloaded and run the JavaScript.
const APPLICATION_PRECONNECT = ['https://api.cronos.pt', 'https://clerk.cronos.pt']
  .map((origin) => `<${origin}>; rel=preconnect; crossorigin`)
  .join(', ')

export function normalizePathname(pathname) {
  return pathname.length > 1 ? pathname.replace(/\/$/, '') : pathname
}

const HTML_MEDIA_TYPES = ['text/html', 'application/xhtml+xml']

const QUALITY_PATTERN = /^(?:0(?:\.\d{0,3})?|1(?:\.0{0,3})?)$/

function mediaRangeQuality(parameters) {
  for (const parameter of parameters) {
    const match = parameter.match(/^\s*q\s*=\s*(.*)$/i)
    if (!match) continue
    const value = match[1].trim()
    return QUALITY_PATTERN.test(value) ? Number(value) : 0
  }
  return 1
}

function effectiveQuality(qualities, mediaType) {
  const exact = qualities.get(mediaType)
  if (exact !== undefined) return { quality: exact, explicit: true }
  const subtype = qualities.get(`${mediaType.split('/')[0]}/*`)
  if (subtype !== undefined) return { quality: subtype, explicit: false }
  const wildcard = qualities.get('*/*')
  if (wildcard !== undefined) return { quality: wildcard, explicit: false }
  return null
}

export function acceptsMarkdown(acceptHeader = '') {
  const qualities = new Map()
  for (const value of acceptHeader.split(',')) {
    const [mediaType, ...parameters] = value.trim().toLowerCase().split(';')
    const type = mediaType.trim()
    if (!type) continue
    const quality = mediaRangeQuality(parameters)
    qualities.set(type, qualities.has(type) ? Math.max(qualities.get(type), quality) : quality)
  }

  const markdown = qualities.get('text/markdown')
  if (markdown === undefined || markdown <= 0) return false

  let html = null
  for (const mediaType of HTML_MEDIA_TYPES) {
    const match = effectiveQuality(qualities, mediaType)
    if (!match) continue
    if (!html || match.quality > html.quality || (match.quality === html.quality && match.explicit && !html.explicit)) {
      html = match
    }
  }
  if (!html) return true
  if (markdown !== html.quality) return markdown > html.quality

  // An explicit HTML type wins a tie; an explicit Markdown range wins against a wildcard.
  return !html.explicit
}

export function isKnownApplicationRoute(pathname) {
  const normalizedPath = normalizePathname(pathname)
  return APPLICATION_ROUTES.has(normalizedPath)
    || AUTH_ROUTE_PATTERN.test(normalizedPath)
    || PUBLIC_TIMETABLE_ROUTE_PATTERN.test(normalizedPath)
    || COURSE_ROUTE_PATTERNS.some((pattern) => pattern.test(normalizedPath))
}

function isStaticAssetPath(pathname) {
  return pathname.includes('.') || pathname === '/llms.txt' || pathname === '/robots.txt' || pathname === '/sitemap.xml'
}

function isPublicAssetPath(pathname) {
  return pathname === '/logo.png'
    || pathname === '/logo-white.png'
    || pathname === '/og-cronos.png'
    || /^\/favicon\.[^/]+$/.test(pathname)
    || pathname.startsWith('/marketing/')
}

function assetCacheControl(pathname, versioned = false) {
  if (pathname.startsWith('/assets/')) return CACHE_CONTROL.hashedAsset
  if (isPublicAssetPath(pathname)) return versioned ? CACHE_CONTROL.hashedAsset : CACHE_CONTROL.publicAsset
  return CACHE_CONTROL.noStore
}

function mergeVary(existingValue, requiredValue) {
  const values = (existingValue || '').split(',').map((value) => value.trim()).filter(Boolean)
  if (!values.some((value) => value.toLowerCase() === requiredValue.toLowerCase())) values.push(requiredValue)
  return values.join(', ')
}

export function withWorkerHeaders(response, { contentType, status, vary, cacheControl, robots, link } = {}, method = 'GET') {
  const headers = new Headers(response.headers)
  for (const [name, value] of Object.entries(SECURITY_HEADERS)) headers.set(name, value)
  if (robots) headers.set('X-Robots-Tag', robots)
  if (link) headers.set('Link', link)
  if (contentType) headers.set('Content-Type', contentType)
  if (vary) headers.set('Vary', mergeVary(headers.get('Vary'), vary))
  if (cacheControl) headers.set('Cache-Control', cacheControl)
  return new Response(method === 'HEAD' ? null : response.body, {
    status: status ?? response.status,
    statusText: response.statusText,
    headers,
  })
}

function assetRequest(request, pathname) {
  const url = new URL(request.url)
  url.pathname = pathname
  url.search = ''
  return new Request(url, request)
}

async function fetchAsset(env, request, pathname) {
  return env.ASSETS.fetch(assetRequest(request, pathname))
}

async function notFoundResponse(env, request, markdown) {
  const assetPath = markdown ? '/404.md' : '/404'
  const response = await fetchAsset(env, request, assetPath)
  return withWorkerHeaders(response, {
    contentType: markdown ? 'text/markdown; charset=utf-8' : 'text/html; charset=utf-8',
    status: 404,
    vary: 'Accept',
    cacheControl: CACHE_CONTROL.noStore,
  }, request.method)
}

async function handleRequest(request, env) {
  const url = new URL(request.url)
  const pathname = normalizePathname(url.pathname)
  const markdown = acceptsMarkdown(request.headers.get('Accept') || '')
  const method = request.method.toUpperCase()

  if (pathname === '/') {
    if (method !== 'GET' && method !== 'HEAD') return notFoundResponse(env, request, false)
    // Cloudflare Pages canonicalizes `/index.html` to `/`. Asking Assets for
    // the file path here would return a self-redirect (`308 Location: /`),
    // which makes the homepage impossible for crawlers to fetch.
    const response = await fetchAsset(env, request, markdown ? '/llms.txt' : '/')
    return withWorkerHeaders(response, {
      contentType: markdown ? 'text/markdown; charset=utf-8' : 'text/html; charset=utf-8',
      vary: 'Accept',
      cacheControl: CACHE_CONTROL.noStore,
    }, method)
  }

  if (method !== 'GET' && method !== 'HEAD') return notFoundResponse(env, request, markdown)

  const assetResponse = await fetchAsset(env, request, pathname)
  const isPublicRoute = PUBLIC_ROUTES.has(pathname)
  // A conditional revalidation (`If-None-Match`/`If-Modified-Since`) legitimately
  // yields 304, which is not `ok`. Pass it through for real route/asset paths so
  // clients keep their cached bytes instead of receiving the HTML 404 document.
  const assetServed = assetResponse.ok || assetResponse.status === 304
  if (assetServed && (isPublicRoute || isStaticAssetPath(pathname))) {
    return withWorkerHeaders(assetResponse, {
      cacheControl: isPublicRoute
        ? CACHE_CONTROL.noStore
        : assetCacheControl(pathname, Boolean(url.searchParams.get('v')?.trim())),
    }, method)
  }

  if (isKnownApplicationRoute(pathname)) {
    const shell = await fetchAsset(env, request, '/app-shell')
    return withWorkerHeaders(shell, {
      contentType: 'text/html; charset=utf-8',
      cacheControl: CACHE_CONTROL.noStore,
      robots: PUBLIC_TIMETABLE_ROUTE_PATTERN.test(pathname) ? 'noindex, nofollow' : undefined,
      link: APPLICATION_PRECONNECT,
    }, method)
  }

  return notFoundResponse(env, request, markdown)
}

export default {
  fetch: handleRequest,
}
