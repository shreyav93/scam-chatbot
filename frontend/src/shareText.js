const LEVEL_LABELS = {
  high: 'High confidence',
  medium: 'Medium confidence',
  low: 'Low confidence',
  none: 'Not rated',
}

const DISCLAIMER =
  'This answer comes from an automated scam-awareness tool. It points out warning signs but cannot guarantee a message is safe. Please confirm with your bank or the official organisation using a phone number or website you already trust.'

/**
 * Builds a plain-text version of one answer that is safe to paste
 * into a text message, email, or note.
 */
export function buildShareText({ question, message, includeQuestion = true }) {
  const lines = ['Scam Support: answer to check', '']

  if (includeQuestion && question) {
    lines.push('The message or question I asked about:', question, '')
  }

  lines.push('Answer:', message.text, '')

  const c = message.confidence
  if (c) {
    const level = LEVEL_LABELS[c.level] ?? c.level
    lines.push(
      `How well-supported: ${level}${c.level !== 'none' ? ` (${c.score} out of 100)` : ''}`,
      c.summary,
      '',
    )
  }

  const sources = [...(message.sources ?? [])].sort(
    (a, b) => Number(b.cited) - Number(a.cited),
  )
  if (sources.length > 0) {
    lines.push('Sources:')
    sources.forEach((s, i) => {
      lines.push(`${i + 1}. ${s.publisher}: ${s.title}`, `   ${s.url}`)
    })
    lines.push('')
  }

  lines.push(DISCLAIMER)
  return lines.join('\n')
}

/** mailto: and sms: links break on very long bodies, so trim them. */
export function trimForLink(text, max = 1500) {
  if (text.length <= max) return text
  return `${text.slice(0, max).trimEnd()}…\n\n(Shortened. Use Copy to get the full answer.)`
}