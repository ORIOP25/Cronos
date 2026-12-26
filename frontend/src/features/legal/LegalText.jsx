import { Link } from 'react-router-dom'

export default function LegalText({ text }) {
  const parts = []
  const linkPattern = /\[([^\]]+)\]\(([^)]+)\)/g
  let cursor = 0
  let match

  while ((match = linkPattern.exec(text)) !== null) {
    if (match.index > cursor) parts.push(text.slice(cursor, match.index))
    const [, label, url] = match
    const key = `${match.index}-${label}`
    parts.push(
      url.startsWith('/') && !url.startsWith('//')
        ? <Link key={key} to={url}>{label}</Link>
        : <a key={key} href={url}>{label}</a>,
    )
    cursor = match.index + match[0].length
  }
  if (cursor < text.length) parts.push(text.slice(cursor))
  return <>{parts}</>
}
