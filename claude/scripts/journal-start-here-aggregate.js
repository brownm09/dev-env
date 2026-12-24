#!/usr/bin/env node
/**
 * Purpose: build the /journal-compose Step 8a "Start here" priority list (max 5, deduped by ref).
 *
 * Usage: node journal-start-here-aggregate.js <engineering-journal-root> <YYYY-MM-DD> <mapfile> <outfile>
 *
 * Sources, in order, until 5 entries: (1) `priorities` in the compose date's manifests (per-session
 * shards plus the legacy per-day file), (2) open-PR records (per-PR shards plus the legacy
 * open-prs.jsonl), (3) open issues labeled `start-here` in each repo listed in <mapfile>, which
 * journal-project-repo-map.py --json wrote. Up to 2 places are reserved for Source 3 when it has
 * issues, taken from Source 2 only, so open PRs cannot starve it (dev-env#1059). Writes a JSON array of
 * {source, project, label, ref, why, url?} to <outfile> and prints PRIORITY_COUNT=N.
 *
 * This used to be an inline `node -e "..."` block in the skill. That block wrote a file, so the
 * shell-content write guard (ADR-138) blocked every compose that followed the skill literally
 * (dev-env#1101). Shipped as a file, the skill's step is a one-line command.
 *
 * Exit 0 on success, 2 on a usage error. An unreadable manifest or open-PR file is skipped, never
 * fatal. A Source 3 failure, including a `gh` call that runs past 30 seconds, is
 * reported on stderr (SOURCE3_MAP_UNREADABLE, SOURCE3_QUERY_FAILED, SOURCE3_QUERY_UNPARSEABLE) and
 * never aborts.
 *
 * Source 2 asks `gh` for each record's live PR state before listing it (dev-env#891). The records
 * are read from disk, and Step 9.5, which removes merged and closed ones, runs after this step and
 * only for the projects composed that day, so a record can name a PR merged hours ago. A MERGED or
 * CLOSED PR is left out (SOURCE2_SKIPPED_RESOLVED on stderr); a state `gh` cannot report keeps the
 * entry, as Step 9.5 does (SOURCE2_STATE_UNKNOWN).
 */
'use strict';
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const [root, date, mapFile, outFile] = process.argv.slice(2);
if (!root || !/^\d{4}-\d{2}-\d{2}$/.test(date || '') || !mapFile || !outFile) {
  console.error('usage: node journal-start-here-aggregate.js <engineering-journal-root> <YYYY-MM-DD> <mapfile> <outfile>');
  process.exit(2);
}
const sessionsDir = path.join(root, 'sessions');
if (!fs.existsSync(sessionsDir)) {
  console.error('not an engineering-journal checkout (no sessions/): ' + root);
  process.exit(2);
}

const items = [];
const seen = new Set();
// Normalize refs to a single canonical form so manifest-style 'repo#N' and
// open-prs-derived 'owner/repo#N' dedup against each other. Convention:
// strip the owner prefix -- manifests are owner-less by convention.
const normRef = (r) => {
  const s = (r || '').trim();
  if (!s) return '';
  const m = s.match(/^[^\/]+\/([^#]+#\d+)$/);
  return m ? m[1] : s;
};
const push = (it) => {
  const norm = normRef(it.ref);
  const key = norm || ('__no_ref_' + items.length);
  if (seen.has(key)) return;
  seen.add(key);
  items.push(it);
};
const projects = fs.readdirSync(sessionsDir).filter(d =>
  fs.statSync(path.join(sessionsDir, d)).isDirectory());

// Source 1: the compose date's manifests -- per-session shards (ADR-056) + legacy per-day file
for (const proj of projects) {
  const projDir = path.join(sessionsDir, proj);
  const manifestLines = [];
  // per-session shards: <date>_*.manifest.jsonl (one JSON object each)
  let names = [];
  try { names = fs.readdirSync(projDir); } catch (e) { names = []; }
  for (const name of names) {
    if (name.startsWith(date + '_') && name.endsWith('.manifest.jsonl')) {
      try { manifestLines.push(fs.readFileSync(path.join(projDir, name), 'utf8').trim()); } catch (e) {}
    }
  }
  // legacy per-day file: <date>.manifest.jsonl (one object per line)
  const legacy = path.join(projDir, date + '.manifest.jsonl');
  if (fs.existsSync(legacy)) {
    try {
      for (const line of fs.readFileSync(legacy, 'utf8').split('\n').filter(Boolean)) manifestLines.push(line);
    } catch (e) {}
  }
  for (const line of manifestLines) {
    try {
      const m = JSON.parse(line);
      for (const p of (m.priorities || [])) {
        push({ source: 'manifest', project: proj, label: p.label, ref: p.ref || '', why: p.why || '' });
      }
    } catch (e) {}
  }
}

// A PR's live state as {state, why}: state is '' when `gh` cannot say, and why says what went wrong
// (gh absent, a failing or timed-out call, or no URL to ask about).
const prState = (url) => {
  if (!url) return { state: '', why: 'record has no url' };
  try {
    const out = execFileSync('gh', ['pr', 'view', url, '--json', 'state', '--jq', '.state'],
      { encoding: 'utf8', windowsHide: true, timeout: 30000, stdio: ['ignore', 'pipe', 'pipe'] }).trim();
    return { state: out, why: out ? '' : 'gh printed no state' };
  } catch (e) {
    const detail = (e.code === 'ENOENT') ? 'gh not found' : String(e.stderr || e.message || e).trim();
    return { state: '', why: detail.split('\n')[0] };
  }
};

// Source 3 is queried before Source 2 is listed: up to RESERVE places are held for its issues,
// taken from Source 2 only, so open PRs cannot starve it (dev-env#1059, ADR-032 Amendment 4).
// Project -> repo slug comes from journal-project-repo-map.py (<mapfile>), which reads the root
// README's canonical mapping and reports every project it could not resolve. Do NOT re-derive
// slugs here -- dev-env#1045 was exactly that, and it was silent. query_order is already deduped
// by slug, so each repo is queried once even when two projects share it.
const RESERVE = 2;
const issueCandidates = [];
if (items.length < 5) {
  let repoMap = { query_order: [] };
  // Never swallow this read: an empty map here would silently zero out Source 3, which is the
  // exact failure mode dev-env#1045 existed to end. Report and continue with zero entries.
  try { repoMap = JSON.parse(fs.readFileSync(mapFile, 'utf8')); }
  catch (e) { console.error('SOURCE3_MAP_UNREADABLE -- Source 3 contributing nothing: ' + e.message); }
  for (const entry of (repoMap.query_order || [])) {
    if (items.length + issueCandidates.length >= 5) break;
    const slug = entry.slug;
    let out = '';
    try {
      out = execFileSync('gh', ['issue', 'list', '--repo', slug, '--label', 'start-here', '--state', 'open',
        '--json', 'number,title,url', '--limit', '5'], { encoding: 'utf8', windowsHide: true, timeout: 30000 });
    } catch (e) { console.error('SOURCE3_QUERY_FAILED ' + slug + ' -- ' + e.message); continue; }
    let issues = [];
    try { issues = JSON.parse(out); } catch (e) { console.error('SOURCE3_QUERY_UNPARSEABLE ' + slug); continue; }
    for (const iss of issues) {
      if (items.length + issueCandidates.length >= 5) break;
      const ref = slug + '#' + iss.number;
      if (seen.has(normRef(ref))) continue;  // already a flagged priority
      issueCandidates.push({ source: 'issue', project: entry.project, label: iss.title, ref, why: 'open issue', url: iss.url });
    }
  }
}
const reserved = Math.min(RESERVE, issueCandidates.length, 5 - items.length);
const prCap = 5 - reserved;

// Source 2: open PRs across projects -- per-PR shards (ADR-056) + legacy file (fills to 5, less
// the places reserved for Source 3)
if (items.length < prCap) {
  for (const proj of projects) {
    if (items.length >= prCap) break;
    const projDir = path.join(sessionsDir, proj);
    const prLines = [];
    // per-PR shards: open-prs/<N>.json (one object each)
    const shardDir = path.join(projDir, 'open-prs');
    if (fs.existsSync(shardDir)) {
      let shardNames = [];
      try { shardNames = fs.readdirSync(shardDir); } catch (e) { shardNames = []; }
      for (const name of shardNames) {
        if (name.endsWith('.json')) {
          try { prLines.push(fs.readFileSync(path.join(shardDir, name), 'utf8').trim()); } catch (e) {}
        }
      }
    }
    // legacy single file (pre-ADR-056)
    const legacy = path.join(projDir, 'open-prs.jsonl');
    if (fs.existsSync(legacy)) {
      try {
        for (const line of fs.readFileSync(legacy, 'utf8').split('\n').filter(Boolean)) prLines.push(line);
      } catch (e) {}
    }
    for (const line of prLines) {
      if (items.length >= prCap) break;
      try {
        const o = JSON.parse(line);
        const ref = (o.url || '').replace(/^https:\/\/github.com\//, '').replace(/\/pull\//, '#');
        if (ref && seen.has(normRef(ref))) continue;  // already listed: no `gh` call needed
        const { state, why } = prState(o.url);
        if (state === 'MERGED' || state === 'CLOSED') {
          console.error('SOURCE2_SKIPPED_RESOLVED ' + ref + ' ' + state);
          continue;
        }
        if (state !== 'OPEN') {
          console.error('SOURCE2_STATE_UNKNOWN ' + (ref || 'pr ' + o.pr) + ' -- listed as open (' + (why || 'state ' + state) + ')');
        }
        push({ source: 'open-prs', project: proj, label: o.topic || ('PR #' + o.pr), ref, why: 'open since ' + o.opened, url: o.url });
      } catch (e) {}
    }
  }
}

// Source 3, listed last: its reserved places, plus any Source 2 left empty (fills to 5).
for (const it of issueCandidates) {
  if (items.length >= 5) break;
  push(it);
}

fs.writeFileSync(outFile, JSON.stringify(items.slice(0, 5), null, 2));
console.log('PRIORITY_COUNT=' + Math.min(items.length, 5));
