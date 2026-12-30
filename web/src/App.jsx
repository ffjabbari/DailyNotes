import { useCallback, useEffect, useRef, useState } from 'react'

// DailyNotes version 1a (Docs/007). The page and its API live under /docs2/dailynotes/, behind the website's sign-in with MFA.
const API = '/docs2/dailynotes/api'
// Same-origin hint for the website's home page: "this browser has signed in lately", so it may ask for the Today strip.
// It holds no secret; the API itself is still behind the sign-in gate.
const HINT = 'ffj.signedIn'
const HINT_DAYS = 30
const COLORS = ['default', 'red', 'orange', 'yellow', 'green', 'teal', 'blue', 'purple', 'gray']

async function call(method, path, body) {
  let r
  try {
    r = await fetch(API + path, { method, credentials: 'same-origin', headers: body ? { 'content-type': 'application/json' } : {}, body: body ? JSON.stringify(body) : undefined })
  } catch {
    localStorage.removeItem(HINT)
    throw new Error('signin')  // the sign-in gate redirected (session expired)
  }
  if (r.redirected || r.status === 401) { localStorage.removeItem(HINT); throw new Error('signin') }
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.error || `error ${r.status}`)
  return data
}

function say(text) {
  try { window.speechSynthesis.cancel(); window.speechSynthesis.speak(new SpeechSynthesisUtterance(text)) } catch { /* no speech in this browser */ }
}

function useVoice(onText) {
  const [listening, setListening] = useState(false)
  const rec = useRef(null)
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
  const start = () => {
    if (!Recognition) { alert('This browser has no speech recognition. Use Chrome or Safari.'); return }
    const r = new Recognition()
    r.lang = 'en-US'; r.interimResults = false; r.maxAlternatives = 1
    r.onresult = (e) => onText(e.results[0][0].transcript)
    r.onend = () => setListening(false)
    r.onerror = () => setListening(false)
    rec.current = r; setListening(true); r.start()
  }
  const stop = () => { rec.current?.stop(); setListening(false) }
  return { listening, start, stop, supported: !!Recognition }
}

function Capture({ onSaved, setError }) {
  const [text, setText] = useState('')
  const [reply, setReply] = useState('')
  const [busy, setBusy] = useState(false)
  const send = useCallback(async (t, voice) => {
    if (!t.trim()) return
    setBusy(true); setReply('')
    try {
      const r = await call('POST', '/capture', { text: t, voice })
      setReply(r.reply); if (voice) say(r.reply); setText(''); onSaved()
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }, [onSaved, setError])
  const voice = useVoice((t) => { setText(t); send(t, true) })
  return (
    <section className="panel capture">
      <h2>Capture</h2>
      <div className="row">
        <input value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && send(text, false)}
          placeholder="Say or type a thought: call the bank about the form by Friday" aria-label="Capture a thought" />
        <button className="mic" onClick={voice.listening ? voice.stop : voice.start} aria-label="Speak" title={voice.supported ? 'Speak' : 'No speech recognition here'}>
          {voice.listening ? '■' : '🎙'}
        </button>
        <button onClick={() => send(text, false)} disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
      </div>
      {reply && <p className="reply">{reply}</p>}
    </section>
  )
}

function Ask({ setError, onOpen }) {
  const [q, setQ] = useState('')
  const [a, setA] = useState(null)
  const [busy, setBusy] = useState(false)
  const voice = useVoice((t) => { setQ(t); go(t, true) })
  async function go(question, spoken) {
    if (!question.trim()) return
    setBusy(true); setA(null)
    try { const r = await call('POST', '/ask', { question }); setA(r); if (spoken) say(r.answer.replace(/\[n\d+\]/g, '')) } catch (e) { setError(e.message) } finally { setBusy(false) }
  }
  return (
    <section className="panel">
      <h2>Ask your notes</h2>
      <div className="row">
        <input value={q} onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => e.key === 'Enter' && go(q, false)} placeholder="What did I decide about the Moodle server?" aria-label="Ask" />
        <button className="mic" onClick={voice.listening ? voice.stop : voice.start} aria-label="Ask by voice">{voice.listening ? '■' : '🎙'}</button>
        <button onClick={() => go(q, false)} disabled={busy}>{busy ? 'Thinking…' : 'Ask'}</button>
      </div>
      {a && <div className="answer"><p>{a.answer}</p>
        {a.sources.length > 0 && <p className="sources">From: {a.sources.map((s) => <button key={s.id} className="link" onClick={() => onOpen(s.id)}>[{s.marker}] {s.title || 'note'}</button>)}</p>}
      </div>}
    </section>
  )
}

function Today({ todos, onToggle }) {
  const today = new Date().toLocaleDateString('en-CA', { timeZone: 'America/Chicago' })
  return (
    <section className="panel">
      <h2>Today</h2>
      {todos.length === 0 ? <p className="muted">Nothing due in the next 7 days.</p> : (
        <ul className="todos">{todos.map((t) => (
          <li key={`${t.note_id}-${t.index}`} className={t.due < today ? 'overdue' : t.due === today ? 'due' : ''}>
            <input type="checkbox" checked={!!t.done} onChange={() => onToggle(t.note_id, t.index)} aria-label={`Done: ${t.text}`} />
            <span className="txt">{t.text}</span><span className="when">{t.due < today ? 'overdue · ' : ''}{t.due}</span>
          </li>))}</ul>)}
    </section>
  )
}

const REPEATS = ['none', 'daily', 'weekly', 'monthly', 'yearly']
function Editor({ note, onSave, onCancel, onOpen }) {
  const [d, setD] = useState(() => ({ title: '', body: '', items: [], labels: [], color: 'default', remind: null, ...(note || {}) }))
  const [labels, setLabels] = useState((note?.labels || []).join(', '))
  const [sug, setSug] = useState(null)
  const [sugBusy, setSugBusy] = useState(false)
  const current = () => labels.split(',').map((x) => x.trim()).filter(Boolean)
  async function suggest() {
    setSugBusy(true)
    try { setSug(await call('POST', '/suggest', { id: d.id, title: d.title, body: d.body, items: d.items.filter((i) => i.text.trim()), labels: current() })) }
    catch (e) { setSug({ labels: [], related: [], error: e.message }) } finally { setSugBusy(false) }
  }
  const addLabel = (l) => { const c = current(); if (!c.includes(l)) setLabels([...c, l].join(', ')) }
  const set = (k, v) => setD((x) => ({ ...x, [k]: v }))
  const setItem = (i, k, v) => set('items', d.items.map((it, j) => (j === i ? { ...it, [k]: v } : it)))
  return (
    <div className={`note editing c-${d.color}`}>
      <input className="title" value={d.title} onChange={(e) => set('title', e.target.value)} placeholder="Title" />
      <textarea value={d.body} onChange={(e) => set('body', e.target.value)} placeholder="Note" rows={4} />
      {d.items.map((it, i) => (
        <div className="item" key={i}>
          <input type="checkbox" checked={!!it.done} onChange={(e) => setItem(i, 'done', e.target.checked)} />
          <input value={it.text} onChange={(e) => setItem(i, 'text', e.target.value)} placeholder="To-do" />
          <input type="date" value={it.due || ''} onChange={(e) => setItem(i, 'due', e.target.value || null)} />
          <button className="link" onClick={() => set('items', d.items.filter((_, j) => j !== i))} aria-label="Remove item">✕</button>
        </div>))}
      <button className="link" onClick={() => set('items', [...d.items, { text: '', done: false, due: null }])}>+ checklist item</button>
      <div className="row small">
        <input value={labels} onChange={(e) => setLabels(e.target.value)} placeholder="labels, comma separated" />
        <button className="ghost" onClick={suggest} disabled={sugBusy}>{sugBusy ? 'Thinking…' : 'Suggest'}</button>
        <select value={d.color} onChange={(e) => set('color', e.target.value)}>{COLORS.map((c) => <option key={c}>{c}</option>)}</select>
      </div>
      {sug && <div className="suggest">
        {sug.error ? <span className="muted">{sug.error}</span> : <>
          {sug.labels.length > 0 ? <>Labels: {sug.labels.map((l) => <button key={l} className="chip" onClick={() => addLabel(l)}>+ {l}</button>)}</> : <span className="muted">No new labels to suggest.</span>}
          {sug.related.length > 0 && <div>Related: {sug.related.map((r) => <button key={r.id} className="link" onClick={() => onOpen(r.id)}>{r.title}</button>)}</div>}
        </>}
      </div>}
      <div className="row small remind">
        <label>⏰ Remind me <input type="datetime-local" value={d.remind?.at || ''} onChange={(e) => set('remind', e.target.value ? { at: e.target.value, repeat: d.remind?.repeat || 'none' } : null)} /></label>
        <select value={d.remind?.repeat || 'none'} disabled={!d.remind} onChange={(e) => set('remind', { ...d.remind, repeat: e.target.value })} aria-label="Repeat">
          {REPEATS.map((r) => <option key={r} value={r}>{r === 'none' ? 'once' : r}</option>)}</select>
        {d.remind && <button className="link" onClick={() => set('remind', null)}>no reminder</button>}
      </div>
      <div className="row small">
        <button onClick={() => onSave({ ...d, items: d.items.filter((i) => i.text.trim()), labels: current() })}>Save</button>
        <button className="ghost" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}

function when(r) {
  const t = new Date(r.at).toLocaleString('en-US', { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
  return r.repeat && r.repeat !== 'none' ? `${t}, ${r.repeat}` : t
}
function Note({ n, onEdit, onToggle, onPin, onArchive, onDelete, onSend, highlight }) {
  return (
    <div id={`note-${n.id}`} className={`note c-${n.color} ${highlight ? 'hl' : ''}`}>
      <div className="head"><b>{n.title || '(untitled)'}</b>{n.pinned && <span title="Pinned">📌</span>}</div>
      {n.body && <p className="body">{n.body}</p>}
      {n.remind && <p className="when-remind">⏰ {when(n.remind)}</p>}
      {n.items?.length > 0 && <ul className="items">{n.items.map((it, i) => (
        <li key={i}><input type="checkbox" checked={!!it.done} onChange={() => onToggle(n.id, i)} /><span className={it.done ? 'done' : ''}>{it.text}</span>
          {it.due && <span className="when">{it.due}</span>}</li>))}</ul>}
      <div className="foot">
        <span className="labels">{n.labels.map((l) => <span key={l} className="label">{l}</span>)}{n.source !== 'typed' && <span className="label src">{n.source}</span>}</span>
        <span className="actions">
          <button className="link" onClick={() => onEdit(n)}>Edit</button>
          <button className="link" onClick={() => onPin(n)}>{n.pinned ? 'Unpin' : 'Pin'}</button>
          <button className="link" onClick={() => onArchive(n)}>{n.archived ? 'Unarchive' : 'Archive'}</button>
          <button className="link" onClick={() => onDelete(n)}>Delete</button>
          <button className="link" title="Find a meeting in this note and send it to DailyCalendar as a draft" onClick={() => onSend(n, 'calendar')}>→ Calendar</button>
          <button className="link" title="Send this note to DailyDocuments" onClick={() => onSend(n, 'documents')}>→ Document</button>
        </span>
      </div>
    </div>
  )
}

// What goes to Fred's iPhone (an iMessage from the Mac, within 5 minutes): one switch per kind, and a test.
function Phone({ setError }) {
  const [kinds, setKinds] = useState(null)
  const [note, setNote] = useState('')
  useEffect(() => { call('GET', '/phone').then(setKinds).catch(() => setKinds([])) }, [])
  async function flip(k) {
    try { await call('PUT', '/phone', { kind: k.kind, on: !k.on }); setKinds((ks) => ks.map((x) => (x.kind === k.kind ? { ...x, on: !k.on } : x))) }
    catch (e) { setError(e.message) }
  }
  async function test() { try { setNote((await call('POST', '/phone/test')).reply) } catch (e) { setError(e.message) } }
  if (!kinds || kinds.length === 0) return null
  return (
    <section className="panel phone">
      <div className="bar"><h2>📱 To my iPhone</h2><span className="muted">sent as an iMessage from the Mac within 5 minutes; the morning message with AWS costs comes at 7:45</span></div>
      <div className="row phone-row">
        {kinds.map((k) => (
          <label key={k.kind} className="switch"><input type="checkbox" checked={k.on} onChange={() => flip(k)} /> {k.label}</label>))}
        <button className="ghost" onClick={test}>Send a test</button>
      </div>
      {note && <p className="muted">{note}</p>}
    </section>
  )
}

// Contact-form messages (label "messages"): open until the "Reply to ..." to-do is ticked.
function Messages({ notes, onToggle, onOpen }) {
  const msgs = notes.filter((n) => n.labels.includes('messages') && !n.archived)
  if (msgs.length === 0) return null
  const open = msgs.filter((n) => n.items?.some((i) => !i.done))
  return (
    <section className="panel messages" id="messages">
      <div className="bar"><h2>Messages</h2><span className="muted">{open.length} waiting for a reply</span></div>
      <ul className="msgs">{msgs.slice(0, 10).map((n) => {
        const email = (n.body.match(/<([^<>\s]+@[^<>\s]+)>/) || [])[1]
        const text = n.body.split('\n\nFrom:')[0]
        const idx = n.items.findIndex((i) => !i.done)
        return (
          <li key={n.id} className={idx < 0 ? 'replied' : ''}>
            <div className="m-head"><b>{n.title.replace(/^Message from /, '')}</b><span className="when">{n.created.slice(0, 10)}</span></div>
            <p className="m-body">{text.length > 240 ? text.slice(0, 240) + '…' : text}</p>
            <div className="m-actions">
              {email && <a href={`mailto:${email}?subject=${encodeURIComponent('Re: your message to FFJ Consulting')}`}>Reply by email</a>}
              {idx >= 0 ? <button className="link" onClick={() => onToggle(n.id, idx)}>Mark replied</button> : <span className="muted">replied</span>}
              <button className="link" onClick={() => onOpen(n.id)}>Open note</button>
            </div>
          </li>)
      })}</ul>
    </section>
  )
}

// This morning's Daily Tasks results (AWS costs first), from the file the DailyTask runner writes; same sign-in, same site.
function DailyTasksToday() {
  const [run, setRun] = useState(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    fetch('/docs2/dailytasks/data/latest.json', { cache: 'no-cache', credentials: 'same-origin' })
      .then((r) => (r.ok ? r.json() : Promise.reject(r.status))).then(setRun).catch(() => setFailed(true))
  }, [])
  if (failed) return null
  if (!run) return <section className="panel"><h2>This morning</h2><p className="muted">Loading…</p></section>
  const tasks = run.tasks.filter((t) => t.status !== 'skipped' && t.app !== 'dailynotes')
  const when = new Date(run.finished || run.started).toLocaleString('en-US', { timeZone: 'America/Chicago', weekday: 'short', hour: 'numeric', minute: '2-digit' })
  return (
    <section className="panel morning">
      <div className="bar"><h2>This morning</h2><span className="muted">{when}</span><a className="more" href="/docs2/dailytasks/">All daily tasks →</a></div>
      {tasks.map((t) => {
        const r = t.result || {}
        const d = r.data || {}
        return (
          <div key={`${t.app}/${t.task}`} className={`task s-${t.status}`}>
            <b>{t.title}</b> <span className={`badge s-${t.status}`}>{t.status}</span>
            <p>{r.summary || t.reason}</p>
            {r.widget === 'table' && Array.isArray(d.columns) && (
              <div className="tbl"><table><thead><tr>{d.columns.map((c, i) => <th key={i}>{String(c)}</th>)}</tr></thead>
                <tbody>{(d.rows || []).slice(0, 10).map((row, i) => <tr key={i}>{row.map((c, j) => <td key={j}>{c === null || c === undefined ? '—' : String(c)}</td>)}</tr>)}</tbody></table></div>)}
          </div>)
      })}
    </section>
  )
}

export default function App() {
  const [notes, setNotes] = useState([])
  const [todos, setTodos] = useState([])
  const [label, setLabel] = useState('')
  const [q, setQ] = useState('')
  const [results, setResults] = useState(null)
  const [editing, setEditing] = useState(null)  // null, 'new', or a note
  const [error, setError] = useState('')
  const [highlight, setHighlight] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [notice, setNotice] = useState('')
  const fileRef = useRef(null)

  const load = useCallback(async () => {
    try {
      const [n, t] = await Promise.all([call('GET', '/notes' + (label ? `?label=${encodeURIComponent(label)}` : '')), call('GET', '/todos?days=7')])
      setNotes(n); setTodos(t); setError('')
      localStorage.setItem(HINT, String(Date.now() + HINT_DAYS * 864e5))
    } catch (e) { setError(e.message) } finally { setLoaded(true) }
  }, [label])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    const m = window.location.hash.match(/^#note-(n[0-9a-f]{12})$/)
    if (m && loaded) open(m[1])
  }, [loaded])  // eslint-disable-line react-hooks/exhaustive-deps

  const act = (fn) => async (...a) => { try { await fn(...a); await load(); if (q) search(q) } catch (e) { setError(e.message) } }
  const toggle = act((id, i) => call('POST', `/notes/${id}/items/${i}/toggle`))
  const pin = act((n) => call('PUT', `/notes/${n.id}`, { pinned: !n.pinned }))
  const archive = act((n) => call('PUT', `/notes/${n.id}`, { archived: !n.archived }))
  const remove = act((n) => (confirm('Delete this note? It can be recovered for 30 days.') ? call('DELETE', `/notes/${n.id}`) : null))
  const save = act(async (d) => { if (d.id) await call('PUT', `/notes/${d.id}`, d); else await call('POST', '/notes', d); setEditing(null) })
  async function send(n, to) {
    try { const r = await call('POST', `/notes/${n.id}/send`, { to }); setNotice(r.reply) } catch (e) { setError(e.message) }
  }
  // Google Keep import: unzip the Takeout file, then pick every .json file in Takeout/Keep. Sent 25 at a time; importing twice adds nothing.
  async function importKeep(files) {
    const list = [...files].filter((f) => f.name.endsWith('.json'))
    if (!list.length) { setError('Pick the .json files from the Takeout/Keep folder.'); return }
    const done = { imported: 0, already: 0, skipped: 0 }
    try {
      for (let i = 0; i < list.length; i += 25) {
        setNotice(`Importing ${Math.min(i + 25, list.length)} of ${list.length}…`)
        const batch = (await Promise.all(list.slice(i, i + 25).map((f) => f.text().then((t) => { try { return JSON.parse(t) } catch { return null } })))).filter(Boolean)
        const r = await call('POST', '/import', { notes: batch })
        Object.keys(done).forEach((k) => { done[k] += r[k] || 0 })
      }
      setNotice(`Keep import: ${done.imported} imported, ${done.already} already here, ${done.skipped} skipped (trashed, empty or image only).`)
      await load()
    } catch (e) { setError(e.message) } finally { if (fileRef.current) fileRef.current.value = '' }
  }
  async function search(text) {
    setQ(text)
    if (!text.trim()) { setResults(null); return }
    try { setResults(await call('GET', `/search?q=${encodeURIComponent(text)}`)) } catch (e) { setError(e.message) }
  }
  async function exportAll() {
    try {
      const data = await call('GET', '/export')
      const a = document.createElement('a')
      a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: 'application/json' }))
      a.download = `dailynotes-${new Date().toISOString().slice(0, 10)}.json`; a.click()
    } catch (e) { setError(e.message) }
  }
  function open(id) {
    setQ(''); setResults(null); setLabel(''); setHighlight(id)
    setTimeout(() => document.getElementById(`note-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 300)
  }

  const shown = results || notes
  const allLabels = [...new Set(notes.flatMap((n) => n.labels))].sort()

  return (
    <>
      <nav className="topnav"><a href="/">← FFJ Consulting</a><span className="title">DailyNotes</span><span><a href="/docs2/dailycalendar/">DailyCalendar</a> · <a href="/docs2/dailydocuments/">DailyDocuments</a> · <a href="/docs2/dailytasks/">Daily Tasks</a></span></nav>
      <main className="wrap">
        {error === 'signin' ? <div className="error">Your sign-in has expired. <a href="/docs2/dailynotes/">Sign in again</a>.</div>
          : error && <div className="error">{error} <button className="link" onClick={() => setError('')}>dismiss</button></div>}
        {notice && <div className="notice">{notice} <button className="link" onClick={() => setNotice('')}>dismiss</button></div>}
        <DailyTasksToday />
        <Messages notes={notes} onToggle={toggle} onOpen={open} />
        <Phone setError={setError} />
        <div className="top">
          <Capture onSaved={load} setError={setError} />
          <Today todos={todos} onToggle={toggle} />
        </div>
        <Ask setError={setError} onOpen={open} />
        <section className="panel">
          <div className="bar">
            <h2>Notes</h2>
            <input className="search" value={q} onChange={(e) => search(e.target.value)} placeholder="Search notes" aria-label="Search" />
            <select value={label} onChange={(e) => setLabel(e.target.value)} aria-label="Label"><option value="">All labels</option>{allLabels.map((l) => <option key={l}>{l}</option>)}</select>
            <button onClick={() => setEditing('new')}>New note</button>
            <button className="ghost" onClick={exportAll}>Export</button>
            <button className="ghost" onClick={() => fileRef.current?.click()} title="Pick the .json files in Takeout/Keep">Import Keep</button>
            <input ref={fileRef} type="file" accept=".json,application/json" multiple hidden onChange={(e) => importKeep(e.target.files)} />
          </div>
          {editing === 'new' && <Editor onSave={save} onCancel={() => setEditing(null)} onOpen={open} />}
          {loaded && shown.length === 0 && !editing && <p className="muted">{results ? 'No notes match.' : 'No notes yet. Capture one above.'}</p>}
          <div className="grid">{shown.map((n) => (editing && editing !== 'new' && editing.id === n.id
            ? <Editor key={n.id} note={n} onSave={save} onCancel={() => setEditing(null)} onOpen={(id) => { setEditing(null); open(id) }} />
            : <Note key={n.id} n={n} highlight={highlight === n.id} onEdit={setEditing} onToggle={toggle} onPin={pin} onArchive={archive} onDelete={remove} onSend={send} />))}</div>
        </section>
        <footer>DailyNotes · part of the Daily suite · voice is recognized in your browser; no audio is kept</footer>
      </main>
    </>
  )
}
