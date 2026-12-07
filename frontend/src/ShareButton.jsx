import { useEffect, useRef, useState } from 'react'
import { buildShareText, trimForLink } from './shareText'

export default function ShareButton({ message, question }) {
  const [open, setOpen] = useState(false)
  const [includeQuestion, setIncludeQuestion] = useState(true)
  const [status, setStatus] = useState('')
  const timer = useRef(null)

  useEffect(() => () => clearTimeout(timer.current), [])

  const canNativeShare = typeof navigator !== 'undefined' && !!navigator.share
  const text = buildShareText({ question, message, includeQuestion })
  const subject = 'Scam Support: please check this with me'

  function flash(msg) {
    setStatus(msg)
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setStatus(''), 4000)
  }

  async function handleNativeShare() {
    try {
      await navigator.share({ title: subject, text })
    } catch (err) {
      // AbortError just means the person closed the share sheet.
      if (err.name !== 'AbortError') flash('Sharing did not work. Try Copy instead.')
    }
  }

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(text)
      flash('Copied. You can now paste it into a message or email.')
    } catch {
      flash('Could not copy. Please select the text and copy it yourself.')
    }
  }

  const emailHref = `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(trimForLink(text))}`
  const smsHref = `sms:?&body=${encodeURIComponent(trimForLink(text, 600))}`

  return (
    <div className="share">
      <button
        type="button"
        className="share-toggle"
        aria-expanded={open}
        aria-controls={`share-${message.id}`}
        onClick={() => setOpen((o) => !o)}
      >
        Share this answer
      </button>

      {open && (
        <div id={`share-${message.id}`} className="share-panel">
          <p>Send this answer to a family member, caregiver, or your bank.</p>

          {question && (
            <label className="share-check">
              <input
                type="checkbox"
                checked={includeQuestion}
                onChange={(e) => setIncludeQuestion(e.target.checked)}
              />
              Include the message I pasted
            </label>
          )}

          <div className="share-actions">
            {canNativeShare && (
              <button type="button" onClick={handleNativeShare}>
                Share…
              </button>
            )}
            <a className="share-link" href={emailHref}>Email</a>
            <a className="share-link" href={smsHref}>Text message</a>
            <button type="button" onClick={handleCopy}>Copy</button>
          </div>
        </div>
      )}

      <p role="status" className="share-status">{status}</p>
    </div>
  )
}