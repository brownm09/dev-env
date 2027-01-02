// The design sign-off queue beside the chat (dev-env#1477, ADR-170).
//
// A row above the prompt counts the PRs waiting for the user's sign-off; `/signoff-queue` or its
// Open button opens a pane showing one PR at a time, its readout and three answers: Approve merge,
// Request changes, Hold. The mod holds no queue or approval logic: it draws what
// `claude/scripts/signoff-queue.py` prints for `--json` and `--sessions`, and calls its `--approve` and
// `--request-changes` modes, the same code the queue's page runs, so the mod, the page and the
// merge gate read and write approvals one way. It writes only when the user presses a button.
//
// Switchyard's waits on the user (dev-env#1656) are drawn too, on a view of their own: each one's
// question, options, URLs and the commands to paste. Nothing there acts: Switchyard is answered
// from a terminal, and `approve-fallback` spends money.
//
// So are the Claude sessions waiting on the user's answer (dev-env#1655), on a third view: each
// one's link, `#local_<id>`, and its questions and options as asked. Nothing there acts either:
// the user answers in that session.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Answer, Asked, QueueItem, Sessions, Snapshot, Switchyard, View } from '../types'

const PANE = 'signoff-queue'
const TITLE = 'Sign-off queue'
// The shared build, named by its shape: sessions not yet reloaded after a change read only their own.
// `-2` added Switchyard's waits, which a session still on `-1` would drop when it shares a build;
// `-3` gave each wait its label and labelled links, which a `-2` build lacks; `-4` added the
// waiting sessions.
const STORE_KEY = 'snapshot-4'
// Each build spends 8 of GitHub's 30 searches a minute, so sessions share one build in `$.store`,
// read it every minute (a local file), and rebuild unasked only when it is older than STALE_MS.
const STALE_MS = 10 * 60 * 1000
const POLL_MS = 60 * 1000
// Opening the pane rebuilds unless the shared build is this recent.
const OPEN_FRESH_MS = 60 * 1000
// A build is a few dozen `gh` calls; an action up to 9, each allowed 60 seconds by the script.
const BUILD_MS = 3 * 60 * 1000
const ACT_MS = 10 * 60 * 1000
// The waiting sessions alone are local files and one `claude agents`, which the script stops at 30 seconds.
const SESSIONS_MS = 45 * 1000
const PENDING_LABEL = 'signoff-pending'

// `latest`: the newest build this session has seen, for the row above the prompt. `snapshot`: the
// build the pane draws, which changes only when the pane opens, on Refresh, or after the user's own
// answer, never under the user's finger from a background read.
const latest = atom({ plugin: 'signoff-queue', key: 'latest' } as const, null, { shape: 'snapshot-4' })
const snapshot = atom({ plugin: 'signoff-queue', key: 'snapshot' } as const, null, { shape: 'snapshot-4' })
// The waiting sessions, read on their own when the pane opens and on Refresh (dev-env#1821): a build
// reads every PR from GitHub first, and a dialog may have closed by then. Not written to the shared
// build, since any write there makes a build in progress in another session drop its result.
const asked = atom({ plugin: 'signoff-queue', key: 'asked' } as const, null, { shape: 'asked-2' })
const UNREAD: Asked = { sessions: null, failed: null, reading: null }
const answers = atom({ plugin: 'signoff-queue', key: 'answers' } as const, {}, { shape: 'answers-1' })
const IDLE: View = { busy: '', reading: false, flash: null }
const view = atom({ plugin: 'signoff-queue', key: 'view' } as const, IDLE, { shape: 'view-1' })

type Reply = { ok: boolean; error?: string; written?: boolean; items?: QueueItem[]; item?: QueueItem | null; switchyard?: Switchyard; sessions?: Sessions } & Partial<Answer>

const waitCount = (s: Snapshot | null) => s?.switchyard?.entries.length ?? 0
/** The waiting sessions to draw: of this session's own read and the build's, the one read later. A
 * later read that failed keeps them, and says so. */
function sessionsNow(s: Snapshot | null, own: Asked | null): Sessions | undefined {
  const mine = own?.sessions
  const theirs = s?.sessions
  const shown = mine && (mine.readAt ?? 0) >= (theirs?.readAt ?? 0) ? mine : theirs
  if (!own?.failed || own.failed.at <= (shown?.readAt ?? 0)) return shown
  return { entries: shown?.entries ?? [], note: `The waiting sessions could not be read again: ${own.failed.why}` }
}
/** What a build carries besides its PRs: Switchyard's waits and the waiting sessions, when present. */
const extras = (s: Pick<Snapshot, 'switchyard' | 'sessions'> | null | undefined) => ({
  ...(s?.switchyard ? { switchyard: s.switchyard } : {}),
  ...(s?.sessions ? { sessions: s.sessions } : {}),
})
/** A build from the script's `--json` reply. */
const built = (at: number, out: Reply): Snapshot => ({ at, items: out.items ?? [], ...extras(out) })

const nameOf = (it: QueueItem) => `${it.repo}#${it.number}`
// An answer holds for the commit it was given on; a new commit puts the PR back in the queue.
const keyOf = (it: QueueItem) => `${nameOf(it)}@${it.head}`
const canAnswer = (it: QueueItem) => (it.status === 'ready' || it.status === 'approved') && it.readout !== null
// Answers that wrote nothing, so the PR can be reopened and answered again (dev-env#1501).
const unwritten = (a: Answer | undefined) => a !== undefined && (a.decision === 'Held' || a.decision === 'Skipped')

async function scriptArgv($: EngineInterface): Promise<string[]> {
  // The script beside the mod in the same dev-env checkout, so the two never come from different
  // versions. `pyw` on Windows: `py` started from the desktop app flashes a console (ADR-007).
  const script = `${$.plugin.root}/../../scripts/signoff-queue.py`
  const { platform } = await $.session.info()
  return platform === 'windows' ? ['pyw', '-3', script] : ['python3', script]
}

/** Runs the script and returns its JSON reply, or `{ ok: false, error }` saying why there is none;
 * `written` is then unknown, since a script stopped mid-run may have written first. */
async function run($: EngineInterface, args: string[], timeoutMs: number, stdin?: string): Promise<Reply> {
  try {
    const r = await $.process.run([...(await scriptArgv($)), ...args], { timeoutMs, stdin })
    try {
      return JSON.parse(r.stdout) as Reply
    } catch {
      const why = (r.stderr || r.stdout || `exit code ${r.exitCode}`).trim().split('\n').slice(-2).join(' ')
      return { ok: false, error: `signoff-queue.py printed no answer: ${why}` }
    }
  } catch (err) {
    return { ok: false, error: `signoff-queue.py did not finish: ${String(err)}` }
  }
}

/** The shared build as stored, or null when unset or not in this version's shape. */
function asSnapshot(value: unknown): Snapshot | null {
  if (typeof value !== 'object' || value === null) return null
  const { at, items, switchyard, sessions, error, claimedAt } = value as Record<string, unknown>
  if (typeof at !== 'number' || !Array.isArray(items)) return null
  // The items are this mod's own writes of the script's `--json` items, under a key named by shape.
  return {
    at,
    items: items as QueueItem[],
    ...(typeof switchyard === 'object' && switchyard !== null ? { switchyard: switchyard as Switchyard } : {}),
    // An older version of this mod shares no `readAt`. Dated here, once, by its build, so a failed
    // rebuild that carries the list on can't make it look new.
    ...(typeof sessions === 'object' && sessions !== null ? { sessions: { readAt: at, ...(sessions as Sessions) } } : {}),
    ...(typeof error === 'string' ? { error } : {}),
    ...(typeof claimedAt === 'number' ? { claimedAt } : {}),
  }
}

const setView = ($: EngineInterface, change: Partial<View>) => update($, view, v => ({ ...v, ...change }))

/** Sets `change` only while nothing else is running in this session's pane; `update` retries on a
 * concurrent write, so of two presses before a redraw exactly one wins. */
async function claimView($: EngineInterface, change: Partial<View>): Promise<boolean> {
  let won = false
  await update($, view, v => {
    won = !v.busy && !v.reading
    return won ? { ...v, ...change } : v
  })
  return won
}

const log = ($: EngineInterface, msg: string) => {
  try {
    $.ui.log(`signoff-queue: ${msg}`, { to: 'debug' })
  } catch {
    // The module was unloaded meanwhile; nothing is left to tell.
  }
}

/** Writes the shared build only if nobody wrote since `version`: a slow build never overwrites a
 * newer one, or an answer another session recorded. A missed or refused write leaves the store to
 * the next build. */
async function share($: EngineInterface, value: Snapshot, version: number): Promise<void> {
  try {
    await $.store.set(STORE_KEY, value, { ifVersion: version })
  } catch (err) {
    log($, `the shared build was not written: ${String(err)}`)
  }
}

/** Takes in a build: always for the row above the prompt; for the pane only while it has none. */
async function adopt($: EngineInterface, s: Snapshot): Promise<void> {
  await update($, latest, () => s)
  await update($, snapshot, cur => cur ?? s)
}

/** The background read, every POLL_MS: adopts the shared build, and rebuilds it when it is stale
 * and this session wins the claim, so one session rebuilds for all. */
async function poll($: EngineInterface): Promise<void> {
  const now = await $.clock.now()
  const held = await $.store.get(STORE_KEY, { isVersioned: true })
  const shared = asSnapshot(held.value)
  if (shared) await adopt($, shared)
  const building = shared?.claimedAt !== undefined && now - shared.claimedAt < BUILD_MS
  if ((shared && now - shared.at < STALE_MS) || building) return
  // The claim keeps `at`, so the data still reads as stale, and blocks other builds for BUILD_MS.
  const claim = await $.store.set(
    STORE_KEY,
    { at: shared?.at ?? 0, items: shared?.items ?? [], ...extras(shared), claimedAt: now },
    { ifVersion: held.version },
  )
  if (!claim.isSet) return
  const out = await run($, ['--json'], BUILD_MS)
  if (!out.ok) {
    // One session's failure (no Python, a timeout) need not be every session's: release the claim
    // so the next session tries, and show the error in this session's pane only.
    log($, out.error ?? 'the queue could not be read')
    if (shared) await share($, shared, claim.version)
    else await $.store.delete(STORE_KEY, { ifVersion: claim.version }).catch(err => log($, String(err)))
    await update($, snapshot, cur => cur ?? { at: now, items: [], error: out.error })
    return
  }
  const fresh = built(now, out)
  await share($, fresh, claim.version)
  await adopt($, fresh)
}

function pollInBackground($: EngineInterface): void {
  poll($).catch(err => log($, `refresh failed: ${String(err)}`))
}

/** Opening the pane or pressing Refresh: the pane redraws from a build no older than `maxAgeMs`,
 * built now if the shared one is older. One at a time, and never while an answer is being written. */
async function refreshPane($: EngineInterface, maxAgeMs: number): Promise<void> {
  if (!(await claimView($, { reading: true }))) return
  try {
    const now = await $.clock.now()
    const held = await $.store.get(STORE_KEY, { isVersioned: true })
    const shared = asSnapshot(held.value)
    let shown: Snapshot
    if (shared && now - shared.at < maxAgeMs) {
      shown = shared
    } else {
      const out = await run($, ['--json'], BUILD_MS)
      if (out.ok) {
        shown = built(now, out)
        await share($, shown, held.version)
      } else {
        log($, out.error ?? 'the queue could not be read')
        const prev = (await read($, snapshot)) ?? shared
        shown = { at: now, items: prev?.items ?? [], ...extras(prev), error: out.error }
      }
    }
    if (!shown.error) await update($, latest, () => shown)
    await update($, snapshot, () => shown)
  } finally {
    await setView($, { reading: false })
  }
}

/** Reads the waiting sessions alone. Never waits on `claimView`: a GitHub build running in the pane
 * must not hold this back. So two reads can overlap, and an older one that ends last is dropped. */
async function readSessions($: EngineInterface): Promise<void> {
  const at = await $.clock.now()
  await update($, asked, cur => ({ ...(cur ?? UNREAD), reading: at }))
  const out = await run($, ['--sessions'], SESSIONS_MS)
  const sessions = out.ok ? out.sessions : undefined
  const why = out.error ?? 'the script listed none'
  if (!sessions) log($, `the waiting sessions could not be read: ${why}`)
  await update($, asked, cur => {
    const was = cur ?? UNREAD
    const isNewer = sessions && (sessions.readAt ?? 0) >= (was.sessions?.readAt ?? 0)
    return {
      sessions: isNewer ? sessions : was.sessions,
      failed: !sessions && at >= (was.failed?.at ?? 0) ? { at, why } : was.failed,
      reading: was.reading === at ? null : was.reading,
    }
  })
}

function refreshPaneInBackground($: EngineInterface, maxAgeMs: number): void {
  readSessions($).catch(err => log($, `the waiting sessions were not read: ${String(err)}`))
  refreshPane($, maxAgeMs).catch(err => log($, `refresh failed: ${String(err)}`))
}

/** Puts the PR as GitHub has it now in place of the one shown, here and in the shared build. */
async function replaceItem($: EngineInterface, old: QueueItem, fresh: QueueItem): Promise<void> {
  const swap = (s: Snapshot | null) => s && { ...s, items: s.items.map(it => (nameOf(it) === nameOf(old) ? fresh : it)) }
  await update($, snapshot, swap)
  await update($, latest, swap)
  try {
    const held = await $.store.get(STORE_KEY, { isVersioned: true })
    const shared = swap(asSnapshot(held.value))
    if (shared) await share($, shared, held.version)
  } catch (err) {
    log($, `the shared build was not updated: ${String(err)}`)
  }
}

/** What a failed action wrote, in the words the user acts on. */
function failure(out: Reply): string {
  const why = out.error ?? 'The script stopped without saying why.'
  if (out.written === false) return `Not written: ${why}`
  return `Not confirmed: ${why} Something may have been written; check the PR on GitHub before answering again.`
}

/** One answer on the PR `it`, as drawn when the user pressed. One at a time: a second press, or a
 * press left over from an earlier drawing of a PR already approved or with changes requested, does
 * nothing. A PR held or skipped can be answered again. */
async function act($: EngineInterface, it: QueueItem, action: 'approve' | 'changes' | 'hold', text = ''): Promise<void> {
  const name = nameOf(it)
  if (action === 'changes' && !text.trim()) {
    await setView($, { flash: { text: 'Say what to change, then press Enter to post the request.', isError: true } })
    return
  }
  const doing = action === 'hold' ? 'Holding' : action === 'approve' ? `Approving ${name}...` : `Posting the request on ${name}...`
  if (!(await claimView($, { busy: doing, flash: null }))) {
    // A second press while an answer is written needs no word; one lost to the queue's own read does.
    if ((await read($, view)).reading) {
      await setView($, { flash: { text: 'Nothing was done: the queue was still being read from GitHub. Press again once it has been read.', isError: true } })
    }
    return
  }
  try {
    const prior = (await read($, answers))[keyOf(it)]
    if (prior && !unwritten(prior)) return
    let answer: Answer
    if (action === 'hold') {
      answer = { name, decision: canAnswer(it) ? 'Held' : 'Skipped', notes: ['nothing written'], link: it.url }
    } else {
      const ref = `${it.repo}#${it.number}`
      const out =
        action === 'approve'
          ? await run($, ['--approve', ref, '--head', it.head, '--shown', it.readout?.digest ?? ''], ACT_MS)
          : await run($, ['--request-changes', ref, '--head', it.head], ACT_MS, text)
      if (out.item) await replaceItem($, it, out.item)
      if (!out.ok) {
        // Stay on this PR, now drawn as GitHub has it, as the page does after a refusal.
        await setView($, { flash: { text: failure(out), isError: true } })
        return
      }
      answer = { name, decision: out.decision ?? '', notes: out.notes ?? [], link: out.link ?? it.url, ...(action === 'changes' ? { text: text.trim() } : {}) }
    }
    await update($, answers, a => ({ ...a, [keyOf(it)]: answer }))
    await setView($, { open: null, flash: { text: `${answer.decision}: ${name} (${answer.notes.join('; ')}).`, isError: false } })
  } finally {
    await setView($, { busy: '' })
  }
}

async function openPane($: EngineInterface): Promise<void> {
  await $.ui.open({ id: PANE, title: TITLE, focus: true })
  refreshPaneInBackground($, OPEN_FRESH_MS)
}

// The readout is written for the PR page (`/signoff` Step 3). In the pane the answers are the
// controls above it, so its directions for GitHub are reworded, as `READOUT_REWORD` in
// signoff-queue.py does on the queue's page; test_signoff_queue.py checks that every sentence the
// page rewords is reworded here too (dev-env#1493).
const READOUT_REWORD: [string, string][] = [
  ['Tick the box to approve on GitHub, or answer in the Claude session; either one records the approval.', 'In this pane, answer with the controls above.'],
  ['To request changes, reply below.', 'To request changes, type in the Request changes field above.'],
  // The same directions in readouts posted before dev-env#1494 changed the template.
  ['Tick the box to approve on GitHub, or answer in the Claude session.', 'In this pane, answer with the controls above.'],
  ['Request changes: reply below.', 'To request changes, type in the Request changes field above.'],
]

/** The part of a readout the user signs: everything above its folded review (the pane shows more
 * than the excerpt `/signoff` Step 5 prints in chat), without HTML comments, without the Approve
 * merge box, which would draw as a checkbox that does nothing here (the Approve button above it is
 * the one that ticks it), and with its directions for the PR page reworded for the pane. */
function readoutTop(body: string): string {
  const cut = body.replace(/\r\n/g, '\n').split(/^<details>/m)[0] ?? ''
  let top = cut
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/^- \[[ xX]\] \*\*Approve merge\*\* for .*$/gm, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
  for (const [old, now] of READOUT_REWORD) top = top.split(old).join(now)
  return top
}

/** The approve button's label and what pressing it writes, said beside it, as `approve_wording` in
 * signoff-queue.py says it on the page (dev-env#1479, dev-env#1493). */
function approveWording(it: QueueItem): [string, string] {
  const labelToo = it.labels.includes(PENDING_LABEL) ? ` and removes the ${PENDING_LABEL} label` : ''
  if (it.status === 'approved') {
    return [`Remove the ${PENDING_LABEL} label`, "Your readout's box is already ticked on GitHub, so this removes the label and writes nothing else."]
  }
  if (it.state === 'merged') {
    return ['Approve (already merged)', `The PR has merged, so this records your sign-off: it ticks the Approve merge box in your readout on GitHub${labelToo}.`]
  }
  return ['Approve merge', `Ticks the Approve merge box in your readout on GitHub, the record the merge gate reads${labelToo}.`]
}

/** What the answers came to, counting decisions apart from Holds and Skips, which write nothing, as
 * `tally` in signoff-queue.py does on the page: "Of 3: 2 decided, 1 held. Nothing was written ...". */
function tally(rows: Answer[]): string {
  const held = rows.filter(a => a.decision === 'Held').length
  const skipped = rows.filter(a => a.decision === 'Skipped').length
  const parts = [`${rows.length - held - skipped} decided`, ...(held ? [`${held} held`] : []), ...(skipped ? [`${skipped} skipped`] : [])]
  const text = `Of ${rows.length}: ${parts.join(', ')}.`
  if (held + skipped === 0) return text
  const [them, stay] = held + skipped === 1 ? ['it', 'it stays'] : ['them', 'they stay']
  return `${text} Nothing was written for ${them}: ${stay} in the queue, and Go back below answers ${them} now.`
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await $.command.register({ name: 'signoff-queue', description: 'Read and answer the design sign-offs waiting for you' })
    // A `-p` run, a routine or a worker has no one to show the queue to: no reads, no timer.
    if (e.isInteractive) {
      // A reload of the mod runs this again, and the read it cut off would say "checking" for good.
      await update($, asked, cur => cur && { ...cur, reading: null })
      pollInBackground($)
      $.clock.every(POLL_MS, () => pollInBackground($))
    }
    return started
  })

  on('command.run', { command: 'signoff-queue' }, async $ => {
    await openPane($)
    return { text: 'Sign-off queue opened.' }
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const snap = await read($, latest)
    const count = snap?.items.filter(it => it.waiting).length ?? 0
    const sy = waitCount(snap)
    const se = sessionsNow(snap, await read($, asked))?.entries.length ?? 0
    if (e.props.hasSurvey || count + sy + se === 0) return next(e)
    const { Box, Button, Text } = $.ui.resolve(e)
    const parts = [
      ...(count ? [`Sign-off: ${count} PR${count === 1 ? ' waits' : 's wait'} for you`] : []),
      ...(sy ? [`Switchyard: ${sy} wait${sy === 1 ? '' : 's'}`] : []),
      ...(se ? [`Claude: ${se} session${se === 1 ? ' waits' : 's wait'} for your answer`] : []),
    ]
    return (
      <Box>
        <Text>{parts.join(' · ')} </Text>
        <Button key="open" label="Open the queue" onPress={() => openPane($)} />
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Button, Input, Link, Markdown, Text } = $.ui.resolve(e)
    const snap = await read($, snapshot)
    const newest = await read($, latest)
    const done = await read($, answers)
    const { busy, reading, flash, open, switchyard: showWaits, sessions: showSessions } = await read($, view)
    const items = snap?.items ?? []
    const waiting = items.filter(it => it.waiting).length
    const waits = snap?.switchyard
    const nWaits = waitCount(snap)
    const own = await read($, asked)
    const asking = sessionsNow(snap, own)
    const checking = own != null && own.reading !== null
    const nSessions = asking?.entries.length ?? 0
    // The desktop app shows a hotkey on its button, but the key doesn't reach the pane (dev-env#1821);
    // if it did, `a` would approve a merge beside a question dialog whose own options are A, B and C.
    const hotkey = (key: string) => (e.surface === 'desktop' ? {} : { hotkey: key })

    if (e.props.placement === 'widget') {
      return <Text>{snap ? `Sign-off: ${waiting} waiting${nWaits ? ` · Switchyard: ${nWaits}` : ''}${nSessions ? ` · Sessions: ${nSessions}` : ''}` : 'Sign-off: reading...'}</Text>
    }

    // The PR the user went back to, while it is still in the build drawn; else the next unanswered one.
    const opened = open ? items.findIndex(x => keyOf(x) === open && keyOf(x) in done) : -1
    const i = opened !== -1 ? opened : items.findIndex(x => !(keyOf(x) in done))
    const it = i === -1 ? null : items[i]
    const list = (
      <Box flexDirection="column">
        {items.map((x, n) => (
          <Text key={`pr-${n}`} dimColor={n !== i}>{`${n + 1}. ${x.repo.split('/')[1]}#${x.number} (${done[keyOf(x)]?.decision ?? (n === i ? 'current' : 'waiting')})`}</Text>
        ))}
      </Box>
    )
    const goBack = (x: QueueItem) => setView($, { open: keyOf(x), flash: null })
    const backButton = (x: QueueItem, n: number, label: string) => <Button key={`back-${n}`} label={label} onPress={() => goBack(x)} />
    const answered = items.flatMap((x, n) => (keyOf(x) in done && n !== i ? [{ x, n }] : []))
    // Never a bare 0 while a read runs: it would say that nothing waits.
    const counted = checking ? (nSessions > 0 ? `${nSessions} (checking)` : 'checking')
      : !asking ? 'not read yet' : asking.note ? `${nSessions} (may be wrong)` : `${nSessions}`
    const head = (
      <Box flexDirection="column">
        {it && answered.length > 0 && (
          <Box gap={1} flexWrap="wrap">
            <Text dimColor>Go back to:</Text>
            {answered.map(({ x, n }) => backButton(x, n, `${n + 1}. ${x.repo.split('/')[1]}#${x.number} (${done[keyOf(x)]?.decision})`))}
          </Box>
        )}
        {(busy || reading) && <Text>Working: {busy || 'Reading the queue from GitHub...'}</Text>}
        {flash && <Text color={flash.isError ? 'red' : 'green'}>{flash.text}</Text>}
        {snap?.error && <Text color="red">The queue could not be read: {snap.error}</Text>}
        {snap && newest && newest.at > snap.at && <Text dimColor>The queue has been read again since this was drawn: press Refresh to see it.</Text>}
        {!showWaits && nWaits > 0 && (
          <Box gap={1}>
            <Text>Switchyard also waits on you {nWaits === 1 ? 'once' : `${nWaits} times`} (not sign-offs)</Text>
            <Button key="switchyard" label="Show Switchyard waits" {...hotkey('w')} onPress={() => setView($, { switchyard: true, sessions: false, flash: null })} />
          </Box>
        )}
        {!showWaits && nWaits === 0 && waits?.note && <Text dimColor>Switchyard: {waits.note}</Text>}
        {/* Drawn even for none, and never wrapped: these are read apart from the queue, and a row that
            appeared or grew when they arrive would push Approve merge down from under the pointer. */}
        {!showSessions && (
          <Box gap={1}>
            <Text wrap="truncate-end">Claude sessions waiting: {counted}</Text>
            <Button key="sessions" label="Show waiting sessions" {...hotkey('c')} onPress={() => setView($, { sessions: true, switchyard: false, flash: null })} />
          </Box>
        )}
      </Box>
    )
    const refreshButton = <Button key="refresh" label="Refresh" {...hotkey('r')} onPress={() => refreshPaneInBackground($, 0)} />

    // The Claude sessions waiting on the user's answer: each one's link, then its questions and
    // options as asked, drawn as plain text, never Markdown, since a session wrote them.
    if (showSessions) {
      return (
        <Box flexDirection="column" gap={1}>
          {head}
          <Text bold>Claude sessions waiting on you</Text>
          <Text>Not sign-offs: each session waits on a question it asked you. Answer it in that session: find it by name in the sidebar. Its questions and options are the session's own words. This pane answers nothing.</Text>
          {(asking?.entries ?? []).map((s, n) => (
            <Box key={`session-${n}`} flexDirection="column">
              <Text bold>{n + 1}. {s.title}</Text>
              {/* A pane draws only URL links, and `#local_<id>` is the app's own: shown as text to find
                  the session by, and to paste into a message, where the app links it. */}
              <Text dimColor>Asked {s.askedAt} in {s.cwd}</Text>
              <Text dimColor>Session link: [{s.title}]({s.link})</Text>
              {s.questions.map((q, k) => (
                <Box key={`q-${n}-${k}`} flexDirection="column">
                  <Text>{q.header ? `${q.header}: ` : ''}{q.question}{q.multiSelect ? ' (choose one or more)' : ''}</Text>
                  <Box flexDirection="column" paddingLeft={2}>
                    {q.options.map((o, j) => (
                      <Text key={`o-${n}-${k}-${j}`}>- {o.label}{o.description ? `: ${o.description}` : ''}</Text>
                    ))}
                  </Box>
                </Box>
              ))}
            </Box>
          ))}
          {checking && <Text>Checking for waiting sessions...</Text>}
          {!checking && !asking && <Text>The waiting sessions have not been read yet.</Text>}
          {!checking && asking && nSessions === 0 && !asking.note && <Text>No Claude session is waiting for your answer.</Text>}
          {asking?.note && <Text dimColor>Note: {asking.note}</Text>}
          <Box gap={1}>
            <Button key="back-signoff" label="Back to the sign-offs" {...hotkey('q')} variant="primary" onPress={() => setView($, { sessions: false, flash: null })} />
            {refreshButton}
          </Box>
        </Box>
      )
    }

    if (!snap) {
      return <Box flexDirection="column" gap={1}>{head}{!reading && <Text>Reading the queue from GitHub...</Text>}{refreshButton}</Box>
    }

    // Switchyard's waits: text and links only. Its question comes from a worker or an issue, so it
    // is drawn as plain text, never Markdown.
    if (showWaits) {
      return (
        <Box flexDirection="column" gap={1}>
          {head}
          <Text bold>Switchyard waits on you</Text>
          <Text>Not sign-offs: answer each in a terminal with a command below, or review and merge the PR on GitHub. This pane runs no Switchyard command.</Text>
          {(waits?.entries ?? []).map((w, n) => (
            <Box key={`wait-${n}`} flexDirection="column">
              <Text bold>{n + 1}. {w.label}: {w.title}</Text>
              {w.question && <Text>{w.question}</Text>}
              {w.options.length > 0 && <Text>Options: {w.options.join(', ')}</Text>}
              {w.links.map((l, k) => (
                <Box key={`url-${n}-${k}`}>
                  <Text>{l.label}: </Text>
                  <Link href={l.url} label={l.url} />
                </Box>
              ))}
              {w.commands.map((c, k) => <Text key={`cmd-${n}-${k}`}>  $ {c}</Text>)}
              {w.note && <Text dimColor>{w.note}</Text>}
            </Box>
          ))}
          {nWaits === 0 && <Text>Nothing from Switchyard waits on you.</Text>}
          {waits?.note && <Text dimColor>Note: {waits.note}</Text>}
          <Box gap={1}>
            <Button key="back-signoff" label="Back to the sign-offs" {...hotkey('q')} variant="primary" onPress={() => setView($, { switchyard: false, flash: null })} />
            {refreshButton}
          </Box>
        </Box>
      )
    }

    if (!it) {
      const rows = Object.entries(done)
      return (
        <Box flexDirection="column" gap={1}>
          {head}
          <Text bold>{items.length === 0 ? 'Nothing awaits your sign-off.' : 'End of the queue.'}</Text>
          {rows.length > 0 && <Text>{tally(rows.map(([, a]) => a))}</Text>}
          {rows.map(([key, a], n) => {
            const x = items.find(y => keyOf(y) === key)
            return (
              <Box key={`row-${n}`} flexDirection="column">
                <Text>{n + 1}. {a.name}: {a.decision} ({a.notes.join('; ')})</Text>
                <Box gap={1}>
                  <Link href={a.link} label="on GitHub" />
                  {x && backButton(x, items.indexOf(x), 'Go back')}
                </Box>
              </Box>
            )
          })}
          <Box gap={1}>
            {refreshButton}
            {rows.length > 0 && <Button key="again" label="Start over" onPress={() => update($, answers, () => ({}))} />}
          </Box>
        </Box>
      )
    }

    // Texts and links that wrap don't share a row: the desktop app lays a row out as columns, so a
    // long title broke into three of them (dev-env#1821).
    const title = (
      <Box flexDirection="column">
        <Text bold>{i + 1} of {items.length}: {it.title}</Text>
        <Box columnGap={2} flexWrap="wrap">
          <Link href={it.url} label={nameOf(it)} />
          {it.readout && <Link href={it.readout.url} label="readout on GitHub" />}
        </Box>
        <Text dimColor>{it.stateLine}{it.head ? ` · head commit ${it.head.slice(0, 7)}` : ''}</Text>
      </Box>
    )

    const prior = done[keyOf(it)]
    const backToQueue = <Button key="queue" label="Back to the queue" {...hotkey('q')} onPress={() => setView($, { open: null, flash: null })} />

    // An approval or a change request is on GitHub: reopened, the pane shows what was written.
    if (prior && !unwritten(prior)) {
      // From the decision, as the page does: an answer stored before `text` existed has none.
      const replied = prior.decision === 'Changes requested'
      return (
        <Box flexDirection="column" gap={1}>
          {head}
          {title}
          <Box flexDirection="column">
            <Text>{prior.decision} ({prior.notes.join('; ')}). See:</Text>
            {/* Named for what it opens: the readout link above may sit beside it (a tester mixed them up). */}
            <Link href={prior.link} label={replied ? 'your reply on GitHub' : 'your approved readout on GitHub'} />
          </Box>
          <Text>This pane writes nothing more for this PR. To change your answer, edit or reply on GitHub.</Text>
          <Box gap={1}>
            {backToQueue}
            {refreshButton}
          </Box>
          {list}
          {replied ? (
            <Box flexDirection="column">
              <Text dimColor>What you posted:</Text>
              <Text>{prior.text ?? ''}</Text>
            </Box>
          ) : (
            <Box flexDirection="column">
              <Text dimColor>The readout you approved, as posted on GitHub:</Text>
              <Markdown text={readoutTop(it.readout?.body ?? '')} />
            </Box>
          )}
        </Box>
      )
    }

    // Said before the first answer, so moving on is expected and the way back is known (dev-env#1501).
    // A skipped PR has no readout yet, so it can't be answered: say so instead of "Answer it now".
    const movesOn = !prior ? (
      <Text dimColor>After an answer the pane moves to the next PR. Each PR you answer gets a button at the top to go back to it.</Text>
    ) : canAnswer(it) ? (
      <Text color="green">
        You {prior.decision.toLowerCase()} this PR earlier, so nothing was written for it. Answer it now, or press Back to the queue to leave it{' '}
        {prior.decision.toLowerCase()}.
      </Text>
    ) : (
      <Text color="green">You skipped this PR earlier, so nothing was written for it. It can be answered once its readout is posted.</Text>
    )

    if (!canAnswer(it)) {
      const why =
        it.status === 'error'
          ? `The queue could not read this PR: ${it.error}`
          : it.status === 'no-box'
            ? 'The readout for the head commit has no unticked Approve merge box.'
            : `There is no readout for the head commit ${it.head.slice(0, 7)} yet.`
      return (
        <Box flexDirection="column" gap={1}>
          {head}
          {title}
          <Text>{why} Run /signoff {it.url} in a session to post one; it will be in the queue next time.</Text>
          {movesOn}
          <Box gap={1}>
            <Button key="skip" label="Skip" {...hotkey('s')} variant="primary" onPress={() => act($, it, 'hold')} />
            {prior && backToQueue}
            {refreshButton}
          </Box>
          {list}
        </Box>
      )
    }

    // What each control writes is said beside it, not in one line below them all (dev-env#1493).
    const [approveLabel, approveWhat] = approveWording(it)
    return (
      <Box flexDirection="column" gap={1}>
        {head}
        {title}
        {movesOn}
        <Box gap={1}>
          <Button key="approve" label={approveLabel} {...hotkey('a')} variant="primary" onPress={() => act($, it, 'approve')} />
          <Text>{approveWhat}</Text>
        </Box>
        <Box gap={1}>
          <Button key="hold" label="Hold" {...hotkey('h')} onPress={() => act($, it, 'hold')} />
          <Text>Writes nothing: the PR stays in the queue, and you can go back to it from the top of the pane.</Text>
        </Box>
        <Box flexDirection="column">
          <Input
            key={`changes-${keyOf(it)}`}
            label="Request changes: "
            placeholder="What should change? Enter posts it on the PR as your reply."
            submitLabel="post request"
            onSubmit={text => act($, it, 'changes', text)}
          />
          <Text>{it.state === 'merged'
            ? "Posts your words as a reply on the PR. The PR has already merged, so this can't stop or undo the merge: the reply asks for a follow-up issue."
            : 'Posts your words as a reply on the PR. Once it is changed, its new readout brings it back here.'}</Text>
        </Box>
        <Box gap={1}>
          {prior && backToQueue}
          {refreshButton}
        </Box>
        {list}
        <Text dimColor>
          Below is the readout as posted on GitHub. Its Approve merge checkbox is left out here:{' '}
          {it.status === 'approved' ? 'it is already ticked.' : 'the Approve button above ticks it.'}
        </Text>
        <Markdown text={`${readoutTop(it.readout?.body ?? '')}\n\n[Full review, findings disposition and tests](${it.readout?.url ?? it.url})`} />
      </Box>
    )
  })
}
