// The design sign-off queue beside the chat (dev-env#1477, ADR-170).
//
// A row above the prompt counts the PRs waiting for the user's sign-off; `/signoff-queue` or its
// Open button opens a pane showing one PR at a time, its readout and three answers: Approve merge,
// Request changes, Hold. The mod holds no queue or approval logic: it draws what
// `claude/scripts/signoff-queue.py --json` prints and calls that script's `--approve` and
// `--request-changes` modes, the same code the queue's page runs, so the mod, the page and the
// merge gate read and write approvals one way. It writes only when the user presses a button.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Answer, QueueItem, Snapshot, View } from '../types'

const PANE = 'signoff-queue'
const TITLE = 'Sign-off queue'
const STORE_KEY = 'snapshot'
// Each build spends 6 of GitHub's 30 searches a minute, so sessions share one build in `$.store`
// and rebuild unasked only when it is older than this.
const STALE_MS = 10 * 60 * 1000
const RUN_MS = 2 * 60 * 1000
const PENDING_LABEL = 'signoff-pending'

const snapshot = atom({ plugin: 'signoff-queue', key: 'snapshot' } as const, null, { shape: 'snapshot-1' })
const answers = atom({ plugin: 'signoff-queue', key: 'answers' } as const, {}, { shape: 'answers-1' })
const IDLE: View = { busy: '', flash: null }
const view = atom({ plugin: 'signoff-queue', key: 'view' } as const, IDLE)

type Reply = { ok: boolean; error?: string; items?: QueueItem[]; item?: QueueItem | null } & Partial<Answer>

const nameOf = (it: QueueItem) => `${it.repo}#${it.number}`
// An answer holds for the commit it was given on; a new commit puts the PR back in the queue.
const keyOf = (it: QueueItem) => `${nameOf(it)}@${it.head}`
const canAnswer = (it: QueueItem) => (it.status === 'ready' || it.status === 'approved') && it.readout !== null

async function scriptArgv($: EngineInterface): Promise<string[]> {
  // The script beside the mod in the same dev-env checkout, so the two never come from different versions.
  const script = `${$.plugin.root}/../../scripts/signoff-queue.py`
  const { platform } = await $.session.info()
  return platform === 'windows' ? ['py', '-3', script] : ['python3', script]
}

/** Runs the script and returns its JSON reply, or `{ ok: false, error }` saying why there is none. */
async function run($: EngineInterface, args: string[], stdin?: string): Promise<Reply> {
  try {
    const r = await $.process.run([...(await scriptArgv($)), ...args], { timeoutMs: RUN_MS, stdin })
    try {
      return JSON.parse(r.stdout) as Reply
    } catch {
      const why = (r.stderr || r.stdout || `exit code ${r.exitCode}`).trim().split('\n').slice(-2).join(' ')
      return { ok: false, error: `signoff-queue.py printed no answer: ${why}` }
    }
  } catch (err) {
    return { ok: false, error: `signoff-queue.py could not run: ${String(err)}` }
  }
}

/** The shared build as stored, or null when unset or not in this version's shape. */
function asSnapshot(value: unknown): Snapshot | null {
  if (typeof value !== 'object' || value === null) return null
  const { at, items, error } = value as Record<string, unknown>
  if (typeof at !== 'number' || !Array.isArray(items)) return null
  // The items are this mod's own writes of the script's `--json` items.
  return { at, items: items as QueueItem[], ...(typeof error === 'string' ? { error } : {}) }
}

const setView =($: EngineInterface, change: Partial<View>) => update($, view, v => ({ ...v, ...change }))

/** Rebuilds the queue: always when asked (`force`), else only when the shared build is stale and
 * this session wins the versioned claim, so one session rebuilds for all. */
async function refresh($: EngineInterface, force: boolean): Promise<void> {
  const now = await $.clock.now()
  const held = await $.store.get(STORE_KEY, { isVersioned: true })
  const shared = asSnapshot(held.value)
  if (!force) {
    if (shared && now - shared.at < STALE_MS) {
      await update($, snapshot, () => shared)
      return
    }
    const claim = await $.store.set(STORE_KEY, { at: now, items: shared?.items ?? [] }, { ifVersion: held.version })
    if (!claim.isSet) return
  }
  await setView($, { busy: 'Reading the queue from GitHub...' })
  const out = await run($, ['--json'])
  const built: Snapshot = out.ok
    ? { at: now, items: out.items ?? [] }
    : { at: now, items: (await read($, snapshot))?.items ?? shared?.items ?? [], error: out.error }
  if (!out.ok) $.ui.log(`signoff-queue: ${out.error}`, { to: 'debug' })
  await $.store.set(STORE_KEY, built)
  await update($, snapshot, () => built)
  await setView($, { busy: '' })
}

/** `refresh` started without waiting for it (at the start, on the timer, on opening): a failure
 * goes to the debug log, never to an unhandled rejection. */
function refreshInBackground($: EngineInterface, force: boolean): void {
  refresh($, force).catch(err => {
    try {
      $.ui.log(`signoff-queue: refresh failed: ${String(err)}`, { to: 'debug' })
    } catch {
      // The module was unloaded meanwhile; nothing is left to tell.
    }
  })
}

/** Puts the PR as GitHub has it now in place of the one shown, here and in the shared build. */
async function replaceItem($: EngineInterface, old: QueueItem, fresh: QueueItem): Promise<void> {
  const swap = (s: Snapshot | null) => s && { ...s, items: s.items.map(it => (nameOf(it) === nameOf(old) ? fresh : it)) }
  await update($, snapshot, swap)
  const shared = asSnapshot(await $.store.get(STORE_KEY))
  if (shared) await $.store.set(STORE_KEY, swap(shared))
}

async function act($: EngineInterface, it: QueueItem, action: 'approve' | 'changes' | 'hold', text = ''): Promise<void> {
  if ((await read($, view)).busy) return
  const name = nameOf(it)
  let answer: Answer
  if (action === 'hold') {
    answer = { name, decision: canAnswer(it) ? 'Held' : 'Skipped', notes: ['nothing written'], link: it.url }
  } else {
    if (action === 'changes' && !text.trim()) {
      await setView($, { flash: { text: 'Say what to change, then press Enter to post the request.', isError: true } })
      return
    }
    const ref = `${it.repo}#${it.number}`
    await setView($, { busy: `${action === 'approve' ? 'Approving' : 'Posting the request on'} ${name}...`, flash: null })
    const out =
      action === 'approve'
        ? await run($, ['--approve', ref, '--head', it.head, '--shown', it.readout?.digest ?? ''])
        : await run($, ['--request-changes', ref, '--head', it.head], text)
    await setView($, { busy: '' })
    if (out.item) await replaceItem($, it, out.item)
    if (!out.ok) {
      // Stay on this PR, now drawn as GitHub has it, as the page does after a refusal.
      await setView($, { flash: { text: out.error ?? 'The script refused without saying why.', isError: true } })
      return
    }
    answer = { name, decision: out.decision ?? '', notes: out.notes ?? [], link: out.link ?? it.url }
  }
  await update($, answers, a => ({ ...a, [keyOf(it)]: answer }))
  await setView($, { flash: { text: `${answer.decision}: ${name} (${answer.notes.join('; ')}).`, isError: false } })
}

async function openPane($: EngineInterface): Promise<void> {
  await $.ui.open({ id: PANE, title: TITLE, focus: true })
  refreshInBackground($, true)
}

/** The part of a readout the user signs: everything above its folded review, as `/signoff` Step 5
 * prints it in chat, without HTML comments, and without the Approve merge box, which would draw as
 * a checkbox that does nothing here: the Approve merge button above it is the one that ticks it. */
function readoutTop(body: string): string {
  const cut = body.replace(/\r\n/g, '\n').split(/^<details>/m)[0] ?? ''
  return cut
    .replace(/<!--[\s\S]*?-->/g, '')
    .replace(/^- \[[ xX]\] \*\*Approve merge\*\* for .*$/gm, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    const started = await next(e)
    await $.command.register({ name: 'signoff-queue', description: 'Read and answer the design sign-offs waiting for you' })
    refreshInBackground($, false)
    $.clock.every(STALE_MS, () => refreshInBackground($, false))
    return started
  })

  on('command.run', { command: 'signoff-queue' }, async $ => {
    await openPane($)
    return { text: 'Sign-off queue opened.' }
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const snap = await read($, snapshot)
    const count = snap?.items.filter(it => it.waiting).length ?? 0
    if (e.props.hasSurvey || count === 0) return next(e)
    const { Box, Button, Text } = $.ui.resolve(e)
    return (
      <Box>
        <Text>
          Sign-off: {count} PR{count === 1 ? ' waits' : 's wait'} for you{' '}
        </Text>
        <Button key="open" label="Open the queue" onPress={() => openPane($)} />
      </Box>
    )
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Button, Input, Link, Markdown, Text } = $.ui.resolve(e)
    const snap = await read($, snapshot)
    const done = await read($, answers)
    const { busy, flash } = await read($, view)
    const items = snap?.items ?? []
    const waiting = items.filter(it => it.waiting).length

    if (e.props.placement === 'widget') {
      return <Text>{snap ? `Sign-off: ${waiting} waiting` : 'Sign-off: reading...'}</Text>
    }

    const i = items.findIndex(it => !(keyOf(it) in done))
    const it = i === -1 ? null : items[i]
    const nav = items.map((x, n) => `${n + 1}. ${x.repo.split('/')[1]}#${x.number} (${done[keyOf(x)]?.decision ?? (n === i ? 'current' : 'waiting')})`)
    const head = (
      <Box flexDirection="column">
        {nav.length > 0 && <Text dimColor>{nav.join('  ')}</Text>}
        {busy && <Text>Working: {busy}</Text>}
        {flash && <Text color={flash.isError ? 'red' : 'green'}>{flash.isError ? 'Not written: ' : ''}{flash.text}</Text>}
        {snap?.error && <Text color="red">The queue could not be read: {snap.error}</Text>}
      </Box>
    )
    const refreshButton = <Button key="refresh" label="Refresh" hotkey="r" dimColor onPress={() => refresh($, true)} />

    if (!snap) {
      return <Box flexDirection="column">{head}<Text>Reading the queue from GitHub...</Text></Box>
    }

    if (!it) {
      const rows = Object.values(done)
      const held = rows.filter(a => a.decision === 'Held' || a.decision === 'Skipped').length
      return (
        <Box flexDirection="column">
          {head}
          <Text bold>{items.length === 0 ? 'Nothing awaits your sign-off.' : `Done: ${rows.length} answered.`}</Text>
          {held > 0 && <Text>{held} held or skipped: they stay in the queue, and Start over shows them again.</Text>}
          {rows.map((a, n) => (
            <Box key={`row-${n}`}>
              <Text>{n + 1}. {a.name}: {a.decision} ({a.notes.join('; ')}) </Text>
              <Link href={a.link} label="on GitHub" />
            </Box>
          ))}
          <Box>
            {refreshButton}
            {rows.length > 0 && <Button key="again" label="Start over" onPress={() => update($, answers, () => ({}))} />}
          </Box>
        </Box>
      )
    }

    const facts = (
      <Box>
        <Text dimColor>{it.stateLine}{it.head ? ` · head commit ${it.head.slice(0, 7)} · ` : ' · '}</Text>
        <Link href={it.readout?.url ?? it.url} label={it.readout ? 'readout on GitHub' : 'PR on GitHub'} />
      </Box>
    )
    const title = (
      <Box>
        <Text bold>{i + 1} of {items.length}: </Text>
        <Link href={it.url} label={nameOf(it)} />
        <Text bold> {it.title}</Text>
      </Box>
    )

    if (!canAnswer(it)) {
      const why =
        it.status === 'error'
          ? `The queue could not read this PR: ${it.error}`
          : it.status === 'no-box'
            ? 'The readout for the head commit has no unticked Approve merge box.'
            : `There is no readout for the head commit ${it.head.slice(0, 7)} yet.`
      return (
        <Box flexDirection="column">
          {head}
          {title}
          {facts}
          <Text>{why} Run /signoff {it.url} in a session to post one; it will be in the queue next time.</Text>
          <Box>
            <Button key="skip" label="Skip" hotkey="s" variant="primary" onPress={() => act($, it, 'hold')} />
            {refreshButton}
          </Box>
        </Box>
      )
    }

    const approveLabel = it.status === 'ready' ? 'Approve merge' : `Remove the ${PENDING_LABEL} label`
    return (
      <Box flexDirection="column">
        {head}
        {title}
        {facts}
        <Box>
          <Button key="approve" label={approveLabel} hotkey="a" variant="primary" onPress={() => act($, it, 'approve')} />
          <Button key="hold" label="Hold" hotkey="h" onPress={() => act($, it, 'hold')} />
          {refreshButton}
        </Box>
        <Input
          key={`changes-${keyOf(it)}`}
          label="Request changes: "
          placeholder="What should change? Enter posts it on the PR as your reply."
          submitLabel="post request"
          onSubmit={text => act($, it, 'changes', text)}
        />
        <Text dimColor>
          Approve merge ticks the readout's box on GitHub, the record the merge gate reads; Hold writes nothing.
          {it.status === 'approved' ? ' You already ticked the box on GitHub; only the label is left.' : ''}
        </Text>
        <Markdown text={`${readoutTop(it.readout?.body ?? '')}\n\n[Full review, findings disposition and tests](${it.readout?.url ?? it.url})`} />
      </Box>
    )
  })
}
