// The roadmap page (B232). It shows what the service sends and asks for one change at a time.
// Everything a person wrote goes through E(), so it can only ever appear as words.
'use strict';
const $ = id => document.getElementById(id);
const E = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const KINDS = {new: 'New', improve: 'Improve', safe: 'Keep safe'};
const VERDICTS = {happy: 'Happy with it', change: 'Needs a change', unsure: 'Not sure yet'};
const SAYS = {add: 'Add it', have: 'We already have it', replace: 'Do this instead', not_now: 'Not now', none: 'No answer'};
const day = at => new Date(at).toLocaleDateString('en-GB', {day: 'numeric', month: 'long', year: 'numeric'});

let V = null;        // the roadmap, as the service last sent it
let open = null;     // the item shown in full
let only = null;     // the one kind being shown
let mode = {};       // what is being done to the open item: plan, review, thought, park, drop, edit
let drafts = {};     // words typed but not yet kept, by the id of their box, so a redraw can't lose them
let flash = null, busy = false, timer, looking;

const item = id => V.items[id];
const gate = id => item(id).kind === 'gate';
const title = id => `“${item(id).name}”`;
const list = names => names.map(title).join(names.length > 2 ? ', ' : ' and ');
const rank = id => V.order.filter(x => !gate(x)).indexOf(id) + 1;
const shown = () => V.order.filter(id => !only || item(id).kind === only);
const needs = id => (item(id).needs || []).filter(n => !V.done.includes(n));
const epic = id => V.epics.find(e => e.id === V.epic_of[id]);
const inEpic = e => V.order.filter(id => V.epic_of[id] === e);
const notes = on => Object.entries(V.notes).filter(([, n]) => n.on === on).sort((a, b) => b[1].at.localeCompare(a[1].at));

// --- talking to the service ---------------------------------------------------------------------

// In the one app the sign-in is the app's. A sign-in page coming back is not an answer.
const framed = () => document.body.classList.contains('framed');
const signedOut = a => framed() && (a.redirected || a.status === 401);
const OUT = 'You’ve been signed out. Copy anything you’ve typed, then reload to sign in.';

async function ask(path, data) {
  const answer = await fetch(path, data === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
  if (signedOut(answer)) return {ok: false, status: 0, got: {error: OUT}};
  const got = await answer.json().catch(() => ({error: 'The roadmap didn’t answer properly. Try again.'}));
  return {ok: answer.ok, status: answer.status, got};
}

async function change(what, after) {
  if (busy) return false;
  busy = true;
  try {
    const {ok, status, got} = await ask('/api/change', {rev: V.rev, ...what});
    if (status === 401) { signIn(got); return false; }
    if (got.roadmap) V = got.roadmap;
    if (ok && after) after();
    draw();
    say(ok ? got.said : got.error, ok && !['undo', 'analyse', 'explain', 'check'].includes(what.do));
    lookAgain();
    return ok;
  } catch {
    say('The roadmap isn’t answering, so nothing was changed. Try again in a minute.', false);
    return false;
  } finally { busy = false; }
}

async function load() {
  try {
    const {ok, got} = await ask('/api/roadmap');
    if (!ok) return signIn(got);
    V = got;
    $('wait').hidden = $('enter').hidden = true;
    $('app').hidden = $('tools').hidden = false;
    draw();
    lookAgain();
  } catch { $('wait').hidden = false; $('wait').textContent = 'The roadmap isn’t answering. Reload this page in a minute.'; }
}

function signIn(got) {
  if (framed()) { $('wait').hidden = false; $('wait').textContent = got.error; return; }
  $('wait').hidden = $('app').hidden = $('tools').hidden = true;
  $('toast').hidden = true;
  $('enter').hidden = false;
  $('how').textContent = got.ready === false
    ? 'No password has been set yet. In Terminal on this Mac, run ~/agent-platform/scripts/roadmap-password.sh and then come back.'
    : 'The password you set on this Mac.';
  $('password').focus();
}

$('enter').onsubmit = async e => {
  e.preventDefault();
  $('wrong').textContent = '';
  try {
    const {ok, got} = await ask('/api/sign-in', {password: $('password').value});
    if (ok) { $('password').value = ''; return load(); }
    $('wrong').textContent = got.error;
    $('password').select();
  } catch { $('wrong').textContent = 'The roadmap isn’t answering. Try again in a minute.'; }
};

$('leave').onclick = async () => { await ask('/api/sign-out', {}); V = null; drafts = {}; location.reload(); };

function say(message, undo = true) {
  $('tmsg').textContent = message;
  $('tundo').hidden = !undo;
  $('toast').hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => { $('toast').hidden = true; }, 7000);
}

// --- drawing ------------------------------------------------------------------------------------

function request(id) {
  const x = item(id), waits = needs(id).map(n => item(n).name);
  const said = notes(id).map(([, n]) => `- ${n.verdict ? VERDICTS[n.verdict] + (n.text ? ': ' : '') : ''}${n.text}`);
  return [`Please write a plan for this roadmap item: "${x.name}".${x.what ? ' ' + x.what : ''}`,
    `Kind of work: ${KINDS[x.kind]}. Domain: ${epic(id).name}. Place on my list: ${rank(id)}.`,
    ...(waits.length ? [`It waits for: ${waits.join(', ')}.`] : []),
    ...(said.length ? ['What I have written about it:', ...said] : []),
    'This is for a plan only. Don’t build anything until I say yes.'].join('\n');
}

const box = (id, label, rows, most) => `<p><label for="${id}">${label}</label><textarea id="${id}" rows="${rows}" maxlength="${most}">${E(drafts[id])}</textarea></p>`;
const ends = (id, word) => `<div class="row"><button class="btn main" type="button" data-do="${id}">${word}</button><button class="btn" type="button" data-shut="${id}">Cancel</button></div>`;

function noteHtml([key, n]) {
  const words = mode.note === key ? box('note-text', 'Your words', 4, 4000) + `<div class="row"><button class="btn main" type="button" data-keep="${key}">Keep it</button><button class="btn" type="button" data-shut="${key}">Cancel</button></div>`
    : `${n.verdict ? `<p class="verdict v-${n.verdict}">${VERDICTS[n.verdict]}</p>` : ''}${n.text ? `<p class="words">${E(n.text)}</p>` : ''}<p class="soft">${day(n.at)} <button class="link" type="button" data-change="${key}">Change</button> <button class="link" type="button" data-remove="${key}">Remove</button></p>`;
  return `<div class="note">${words}</div>`;
}

function analysis(id) {
  if (!item(id).own) return '';
  if (V.analyse.waiting[id]) return '<p class="soft">The Mac’s model is looking at this. It usually takes a minute or two, and longer if it’s busy or the kill switch is on.</p>';
  const a = V.analyse.answers[id];
  if (!a) return '';
  const now = `${item(id).name}. ${item(id).what || ''}`.trim();
  return `<h3>What the Mac’s model says</h3><div class="note"><p class="verdict">${SAYS[a.verdict] || SAYS.none}</p><p class="words">${E(a.why)}</p>
    <p class="soft">${day(a.at)}. ${a.idea === now ? '' : 'You have changed the words since. '}${a.verdict === 'none' ? '' : 'A first opinion from a small model, so check it. Nothing on the roadmap has changed.'}</p></div>`;
}

// While an idea is being looked at, ask for the answer now and then. A question older than ten minutes
// is held up by something, so the page stops asking and a reload shows the answer.
function lookAgain() {
  clearTimeout(looking);
  if (!Object.values(V.analyse.waiting).some(at => Date.now() - new Date(at) < 600000)) return;
  looking = setTimeout(async () => {
    try {
      const {ok, got} = await ask('/api/roadmap');
      if (ok && !busy && V && got.rev >= V.rev && !document.querySelector('.drag')) { V = got; draw(); }
    } catch { /* the next try may work */ }
    if (V) lookAgain();
  }, 5000);
}

function doing(id) {
  const x = item(id);
  switch (mode.what) {
    case 'plan': return `<p><label for="plan">Paste this into the project chat</label><textarea id="plan" rows="9" readonly>${E(request(id))}</textarea></p>${ends(id, 'Copy it')}`;
    case 'review': return `<fieldset><legend>What do you think of it?</legend><div class="pickone">${Object.entries(VERDICTS).map(([v, words]) => `<label><input type="radio" name="verdict" value="${v}" ${drafts.verdict === v ? 'checked' : ''}>${words}</label>`).join('')}</div></fieldset>${box('words', 'Why, if you want to say', 4, 4000)}${ends(id, 'Keep the review')}`;
    case 'thought': return box('words', 'Your thought', 4, 4000) + ends(id, 'Keep it');
    case 'park': case 'drop': return box('words', 'Why? It’s kept with the item.', 2, 400) + ends(id, mode.what === 'park' ? 'Park it' : 'Drop it');
    case 'edit': return `<p><label for="new-name">What is it?</label><input id="new-name" maxlength="90" autocomplete="off" value="${E(drafts['new-name'])}"></p>${box('words', 'Say more, if you like', 3, 400)}${ends(id, 'Keep it')}`;
  }
  const epics = V.epics.filter(e => e.id);
  const where = epics.length ? `<p><label for="regroup">Domain</label><select id="regroup" data-regroup="${id}">${V.epic_of[id] ? '' : '<option value="">Not grouped yet</option>'}${epics.map(e => `<option value="${e.id}" ${e.id === V.epic_of[id] ? 'selected' : ''}>${E(e.name)}</option>`).join('')}</select></p>` : '';
  return where + `<div class="row">${gate(id)
    ? `<button class="btn main" type="button" data-gate="${id}">${V.opened[id] ? 'Close this gate' : 'Open this gate'}</button>`
    : `<button class="btn main" type="button" data-mode="plan">Ask for a plan</button><button class="btn" type="button" data-mode="review">Review it</button>`}
    <button class="btn" type="button" data-mode="thought">Add a thought</button>
    ${x.own && !gate(id) && V.analyse.ready && !V.analyse.waiting[id] ? `<button class="btn" type="button" data-analyse="${id}">${V.analyse.answers[id] ? 'Analyse again' : 'Analyse'}</button>` : ''}
    ${x.own ? '<button class="btn" type="button" data-mode="edit">Change the words</button>' : ''}
    <button class="btn" type="button" data-mode="park">Park</button><button class="btn" type="button" data-mode="drop">Drop</button></div>`;
}

function row(id, i, L, held) {
  const x = item(id), full = open === id, g = gate(id), opened = V.opened[id];
  const early = needs(id).filter(n => V.epic_of[n] === V.epic_of[id] && V.order.indexOf(n) > V.order.indexOf(id));
  const away = needs(id).filter(n => n in V.parked || n in V.dropped);
  const said = notes(id);
  const state = g ? (opened ? `Open since ${day(opened)}` : 'Closed. It holds everything below it in this domain.') : V.analyse.waiting[id] ? 'Being analysed' : V.asked[id] ? 'Plan asked for' : x.own ? 'Your idea' : x.state;
  return `<li class="it${g ? ' gate' : ''}${opened ? ' open' : ''}${flash === id ? ' flash' : ''}" data-id="${id}"><div class="top">
    <button class="grip" type="button" data-grip="${id}" aria-hidden="true" tabindex="-1" title="Drag to move"><svg width="14" height="22" viewBox="0 0 14 22" fill="currentColor"><path d="M2 3h3v3H2zM9 3h3v3H9zM2 10h3v3H2zM9 10h3v3H9zM2 17h3v3H2zM9 17h3v3H9z"/></svg></button>
    ${g ? '' : `<span class="no">${rank(id)}</span>`}
    <button class="name" type="button" data-open="${id}" aria-expanded="${full}"><b>${E(x.name)}</b><span class="meta">${g ? '' : `<span class="k c-${x.kind}">${KINDS[x.kind]}</span>`}<span>${E(state)}</span>${held && !g ? `<span>Held by ${E(title(held))}</span>` : ''}${said.length ? `<span>${said.length} note${said.length === 1 ? '' : 's'}</span>` : ''}</span></button>
    <span class="mv"><button type="button" data-up="${id}" aria-label="Move ${E(x.name)} up" ${i ? '' : 'disabled'}>↑</button><button type="button" data-down="${id}" aria-label="Move ${E(x.name)} down" ${i < L.length - 1 ? '' : 'disabled'}>↓</button></span></div>
    ${early.length ? `<p class="warn">This comes before ${E(list(early))}, which it waits for. <button class="link" type="button" data-fix="${id}">Move it back below</button></p>` : ''}
    ${away.length ? `<p class="warn">It waits for ${E(list(away))}, which you put aside.</p>` : ''}
    ${full ? `<div class="body">${x.what ? `<p class="words">${E(x.what)}</p>` : ''}${needs(id).length ? `<p class="soft">Waits for ${E(list(needs(id)))}.</p>` : ''}${doing(id)}${analysis(id)}${said.length ? `<h3>What you wrote</h3>${said.map(noteHtml).join('')}` : ''}</div>` : ''}</li>`;
}

function section(e, i, all) {
  const L = shown().filter(id => V.epic_of[id] === e.id);
  if (only && !L.length) return '';
  const held = {};
  let closed = null;
  for (const id of inEpic(e.id)) { held[id] = closed; if (gate(id) && !V.opened[id]) closed = id; }
  const alarm = V.alarm || V.urgent || V.waiting.length > 0, first = e.id === 'security' && alarm;
  const moves = e.id && !first ? `<span class="mv"><button type="button" data-epic-up="${e.id}" aria-label="Move the domain ${E(e.name)} up" ${i && !(all[i - 1].id === 'security' && alarm) ? '' : 'disabled'}>↑</button><button type="button" data-epic-down="${e.id}" aria-label="Move the domain ${E(e.name)} down" ${all[i + 1]?.id ? '' : 'disabled'}>↓</button></span>` : '';
  const problem = e.id !== 'security' ? '' : V.alarm ? '<button class="btn" type="button" data-problem="0">The problem is fixed</button>' : alarm ? '' : '<button class="link" type="button" data-problem="1">There’s a security problem: put this first</button>';
  return `<section class="epic${first ? ' first' : ''}"><div class="epichead"><h2>${E(e.name)}</h2>${moves}</div>
    ${first ? `<p class="warn">${V.waiting.length ? `A security fix is waiting for ${E(V.waiting.join(', '))}, so this comes first. It goes back to its place once the fix is installed.` : 'There is a security problem, so this comes first.'}</p>` : ''}${e.what ? `<p class="soft">${E(e.what)}</p>` : ''}${problem}
    <ol aria-label="${E(e.name)}, in order">${L.map((id, n) => row(id, n, L, held[id])).join('')}</ol>
    ${inEpic(e.id).length ? '' : `<p class="soft">Nothing in it yet.${e.own ? ` <button class="link" type="button" data-unepic="${e.id}">Remove this domain</button>` : ''}</p>`}</section>`;
}

// --- comments on the learning area (B328) ----------------------------------------------------------

function commentText(c, a) {
  const named = (a?.related || []).map(i => V.feedback.ideas[i]).filter(Boolean);
  return [`Please change the learning page "${V.feedback.pages[c.page] || c.page}".`, `My comment: ${c.words}`,
    ...(a && a.verdict === 'comment' ? [`The Mac’s model suggests: ${a.why}`] : []),
    ...(named.length ? [`Ideas it links to this: ${named.join(', ')}.`] : []),
    ...(a?.missed?.length ? [`Ideas it thinks are missing: ${a.missed.join(', ')}.`] : [])].join('\n');
}

function commentHtml([key, c]) {
  const a = V.analyse.answers[key], named = (a?.related || []).map(i => V.feedback.ideas[i]).filter(Boolean);
  const model = V.analyse.waiting[key] ? '<p class="soft">The Mac’s model is reading this.</p>'
    : !a ? '' : `<p class="words">${E(a.why)}</p>${named.length ? `<p class="soft">Already on the list: ${E(named.join(', '))}.</p>` : ''}${a.missed?.length ? `<p class="soft">Possibly missing: ${E(a.missed.join(', '))}.</p>` : ''}${a.verdict === 'comment' ? '<p class="soft">From a small model, so check it. Nothing has changed.</p>' : ''}`;
  return `<div class="note"><p><b>${E(V.feedback.pages[c.page] || c.page)}</b> <span class="soft">${day(c.at)}</span></p><p class="words">${E(c.words)}</p>${model}
    <div class="row"><button class="btn" type="button" data-copy-comment="${E(key)}">Copy for the project chat</button><button class="link" type="button" data-uncomment="${E(key)}">Remove</button></div></div>`;
}

async function copyComment(key) {
  const words = commentText(V.feedback.comments[key], V.analyse.answers[key]);
  try { await navigator.clipboard.writeText(words); say('Copied. Paste it into the project chat.', false); }
  catch { say('Safari wouldn’t copy it.', false); }
}

// "Comment on this page" lands here, and the section is well down the page.
let arriving = new URLSearchParams(location.hash.slice(1)).has('comment');

function drawComments() {
  const chosen = $('comment-page').value || new URLSearchParams(location.hash.slice(1)).get('comment') || 'map';
  $('comment-page').innerHTML = Object.entries(V.feedback.pages).map(([id, name]) => `<option value="${E(id)}">${E(name)}</option>`).join('');
  if (chosen in V.feedback.pages) $('comment-page').value = chosen;
  if (arriving && $('learning').offsetParent) { $('learning').scrollIntoView(); arriving = false; }
  $('comments').innerHTML = Object.entries(V.feedback.comments).reverse().map(commentHtml).join('') || '<p class="soft">None yet.</p>';
}

// --- explaining a topic from memory ---------------------------------------------------------------

const MARKS = {covered: 'Covered', missed: 'Missed', unsure: 'Not sure'};
const topicOf = key => V.explain.find(t => t.tries.some(x => x.id === key));
const reading = p => `${$('explain').dataset.learning}#${encodeURIComponent(p.page)}`;

const WHO = {you: 'by you', claude: 'by Claude', local: 'by the Mac’s model'};

function claudeText(key) {
  const t = topicOf(key), x = t.tries.find(y => y.id === key);
  return [`Please talk me through my explanation of "${t.name}". I wrote it from memory.`,
    'Say whether anything I wrote is wrong, whether the reasoning holds, and what to read next.',
    '', 'My explanation:', x.words, '', 'The points, and how each is marked so far:',
    ...t.points.map(p => `- ${p.says} (${x.marks[p.id].mark ? `${MARKS[x.marks[p.id].mark].toLowerCase()}, marked ${x.marks[p.id].by === 'you' ? 'by me' : WHO[x.marks[p.id].by]}` : 'not marked'})`)].join('\n');
}

function pointHtml(x, p) {
  const m = x.marks[p.id], other = m.mark === 'covered' ? [['missed', 'I missed this']] : m.mark === 'missed' ? [['covered', 'I did cover this']] : [['covered', 'I covered this'], ['missed', 'I missed this']];
  if (m.mark === 'covered' && !m.counts) other.unshift(['covered', 'I agree']);
  return `<li class="note"><p><b>${E(p.name)}</b> <span class="verdict${m.mark === 'missed' ? ' v-change' : m.mark === 'covered' ? ' v-happy' : ''}">${MARKS[m.mark] || 'Not marked'}</span>${m.mark ? ` <span class="soft">${WHO[m.by]}</span>` : ''}</p>
    <p>${E(p.says)}</p>${m.quote ? `<p class="soft">You wrote: “${E(m.quote)}”</p>` : ''}${m.why ? `<p>${E(m.why)}</p>` : ''}${m.by !== 'local' && m.local && (m.local === 'covered') !== (m.mark === 'covered') ? `<p class="soft">The Mac’s model said “${MARKS[m.local].toLowerCase()}”, so it learns from this one.</p>` : ''}${m.mark === 'covered' ? '' : `<p class="soft">Read <a href="${E(reading(p))}">${E(V.feedback.pages[p.page] || p.page)}</a>, the part called “${E(p.at)}”.</p>`}
    <div class="row">${other.map(([mark, words]) => `<button class="link" type="button" data-mark="${mark}" data-try="${E(x.id)}" data-point="${E(p.id)}">${words}</button>`).join('')}</div></li>`;
}

function tryHtml(t, x, first) {
  const waiting = V.analyse.waiting[x.id], a = V.analyse.answers[x.id];
  return `<details class="note" ${first ? 'open' : ''}><summary>${day(x.at)}: ${waiting ? 'being marked' : `${x.covered} of ${t.total} points covered`}</summary>
    ${waiting ? '<p class="soft">This is being marked, one point at a time. It usually takes a few minutes.</p>' : a?.why ? `<p class="words">${E(a.why)}</p>` : ''}<h3>What you wrote</h3><p class="words">${E(x.words)}</p>
    ${waiting ? '' : `<ul class="points">${t.points.map(p => pointHtml(x, p)).join('')}</ul>`}
    <div class="row">${!waiting && !x.checked ? `<button class="btn" type="button" data-check="${E(x.id)}">Check with Claude</button>` : ''}<button class="link" type="button" data-claude="${E(x.id)}">Copy to talk it through with Claude</button><button class="link" type="button" data-untry="${E(x.id)}">Remove</button></div></details>`;
}

// How the Mac's model is doing against the marks that stood (B421).
function standing() {
  const s = V.standing;
  if (!s.points) return 'Claude checks every explanation for now, and the Mac’s model learns from its marks.';
  const did = `The Mac’s model was right on ${s.right} of the last ${s.points} points, and ticked ${s.false_ticks} that ${s.false_ticks === 1 ? 'wasn’t' : 'weren’t'} there.`;
  return s.alone ? `${did} It now marks by itself, and Claude checks one explanation in five.`
    : `${did} It marks by itself once it is right on ${s.bar} of ${s.needs}, with at most ${s.most_false} ticked wrongly. Until then Claude checks every one.`;
}

let topicFrom = new URLSearchParams(location.hash.slice(1)).get('explain'), topicDrawn = '';

function drawExplain() {
  $('explain').hidden = !V.explain.length;
  if (!V.explain.length) return;
  const chosen = topicFrom || $('topic').value;
  $('topic').innerHTML = V.explain.map(t => `<option value="${E(t.id)}">${E(t.name)}</option>`).join('');
  if (V.explain.some(t => t.id === chosen)) $('topic').value = chosen;
  const t = V.explain.find(x => x.id === $('topic').value), ticked = Object.keys(t.ticked).length;
  $('topic-ask').textContent = t.ask;
  $('standing').textContent = standing();
  const now = JSON.stringify([t, V.analyse.waiting, V.analyse.answers]);
  if (now !== topicDrawn) { // left alone when nothing changed, so an older try stays open
    topicDrawn = now;
    $('tries').innerHTML = `<p><b>${t.done ? 'Finished: every point is ticked off' : `${ticked} of ${t.total} points ticked off`}</b></p>
      ${t.tries.map((x, i) => tryHtml(t, x, !i)).join('') || '<p class="soft">Nothing yet. You see the points a good answer includes after your first try.</p>'}`;
  }
  if (topicFrom && $('explain').offsetParent) { $('explain').scrollIntoView(); topicFrom = null; }
}

async function toClaude(key) {
  try { await navigator.clipboard.writeText(claudeText(key)); say('Copied. Paste it into the project chat.', false); }
  catch { say('Safari wouldn’t copy it.', false); }
}

function aside(where, names, why, empty, back = true) {
  $(where).innerHTML = names.map(id => `<div class="pick"><b>${E(item(id).name)}</b><p class="soft">${E(why(id))}</p>${back ? `<button class="btn" type="button" data-back="${E(id)}">Bring back</button>` : ''}</div>`).join('') || `<p class="soft">${empty}</p>`;
}

function draw() {
  const focus = document.activeElement, spot = focus?.id ? '#' + CSS.escape(focus.id) : Object.entries(focus?.dataset || {}).slice(0, 1).map(([k, v]) => `[data-${k}="${CSS.escape(v)}"]`)[0];
  const caret = focus?.selectionStart;
  const count = {new: 0, improve: 0, safe: 0};
  V.order.forEach(id => { if (!gate(id)) count[item(id).kind]++; });
  $('balance').innerHTML = Object.keys(count).map(k => `<button class="c-${k}" type="button" data-only="${k}" aria-pressed="${!only || only === k}">${KINDS[k]} ${count[k]}</button>`).join('');
  [...$('balance').children].forEach(b => { b.style.flex = `${count[b.dataset.only] || .4} 1 0`; });
  const next = V.order.filter(id => !gate(id)).slice(0, 5), upkeep = next.filter(id => item(id).kind !== 'new').length;
  $('balnote').innerHTML = only ? `Showing only “${KINDS[only]}”. <button class="link" type="button" data-only="${only}">Show everything</button>`
    : `Of your next ${next.length}, ${upkeep} improve${upkeep === 1 ? 's' : ''} or protect${upkeep === 1 ? 's' : ''} what we have and ${next.length - upkeep} ${next.length - upkeep === 1 ? 'is' : 'are'} new. Press a colour to see one kind.`;
  $('list').innerHTML = V.epics.map(section).join('');
  const kept = $('where').value;
  $('where').innerHTML = V.epics.filter(e => e.id).map(e => `<option value="${e.id}">${E(e.name)}</option>`).join('');
  if (V.epics.some(e => e.id === kept)) $('where').value = kept;
  $('thoughts').innerHTML = notes(null).map(noteHtml).join('');
  drawComments();
  drawExplain();
  aside('parked', Object.keys(V.parked), id => V.parked[id] || 'No reason given', 'Nothing is parked.');
  aside('dropped', Object.keys(V.dropped), id => V.dropped[id] || 'No reason given', 'Nothing has been dropped.');
  aside('done', V.done, id => day(item(id).done), 'Nothing yet.', false);
  $('hist').innerHTML = V.log.map(l => `<li>${E(l.said)} <span class="soft">${day(l.at)}</span></li>`).join('') || '<li class="soft">Nothing yet. Every change can be undone.</li>';
  $('undo').disabled = !V.undo;
  if (spot) {
    const again = document.querySelector(spot);
    if (again && again !== document.activeElement && !again.disabled) {
      again.focus({preventScroll: true});
      if (caret != null && again.tagName === 'TEXTAREA') again.setSelectionRange(caret, caret);
    }
  }
}

function reveal(id) {
  open = null; only = null; flash = id;
  draw();
  document.querySelector(`#list [data-id="${CSS.escape(id)}"]`)?.scrollIntoView({block: 'center'});
  setTimeout(() => { flash = null; document.querySelector('.flash')?.classList.remove('flash'); }, 1800);
}

// --- what the buttons do ------------------------------------------------------------------------

const after = id => { const L = inEpic(V.epic_of[id]); return L[L.indexOf(id) + 1] ?? null; };
const clean = () => { mode = {}; for (const k of ['words', 'verdict', 'new-name', 'note-text']) delete drafts[k]; };

function step(id, by) {
  const L = shown().filter(n => V.epic_of[n] === V.epic_of[id]), other = L[L.indexOf(id) + by];
  if (other) void change({do: 'move', id, before: by < 0 ? other : after(other)});
}

async function copy(id) {
  const words = $('plan');
  try { await navigator.clipboard.writeText(words.value); }
  catch { words.focus(); words.select(); return say('Safari wouldn’t copy it. The words are selected, so press Command and C.', false); }
  if (await change({do: 'asked', id}, clean)) say('Copied. Paste it into the project chat.');
}

function keep(id) {
  const words = drafts.words || '';
  switch (mode.what) {
    case 'plan': return copy(id);
    case 'review': return drafts.verdict ? change({do: 'note', on: id, kind: 'review', verdict: drafts.verdict, text: words}, clean) : say('Choose one of the three first.', false);
    case 'thought': return change({do: 'note', on: id, kind: 'thought', verdict: null, text: words}, clean);
    case 'edit': return change({do: 'edit', id, name: drafts['new-name'] || '', what: words}, clean);
    case 'park': case 'drop': return change({do: mode.what, id, why: words}, () => { clean(); open = null; });
  }
}

document.addEventListener('click', e => {
  const b = e.target.closest('button');
  if (!b || !V) return;
  const d = b.dataset;
  if (b.id === 'undo' || b.id === 'tundo') return change({do: 'undo'});
  if (d.only) { only = only === d.only ? null : d.only; return draw(); }
  if (d.open) { open = open === d.open ? null : d.open; clean(); return draw(); }
  if (d.up) return step(d.up, -1);
  if (d.down) return step(d.down, 1);
  if (d.fix) return change({do: 'move', id: d.fix, before: after(needs(d.fix).reduce((a, n) => V.order.indexOf(n) > V.order.indexOf(a) ? n : a))});
  if (d.epicUp) return change({do: 'move-epic', epic: d.epicUp, by: -1});
  if (d.epicDown) return change({do: 'move-epic', epic: d.epicDown, by: 1});
  if (d.problem) return change({do: 'problem', open: d.problem === '1'});
  if (d.unepic) return change({do: 'remove-epic', epic: d.unepic});
  if (d.gate) return change({do: 'gate', id: d.gate, open: !V.opened[d.gate]});
  if (d.analyse) return change({do: 'analyse', id: d.analyse});
  if (d.back) return change({do: 'back', id: d.back}, () => setTimeout(() => reveal(d.back)));
  if (d.mode) {
    clean();
    mode = {what: d.mode};
    if (d.mode === 'edit') { drafts['new-name'] = item(open).name; drafts.words = item(open).what; }
    draw();
    return document.querySelector('.body textarea, .body input')?.focus();
  }
  if (d.shut) { clean(); return draw(); }
  if (d.do) return keep(d.do);
  if (d.change) { clean(); mode = {note: d.change}; drafts['note-text'] = V.notes[d.change].text; draw(); return $('note-text').focus(); }
  if (d.keep) return change({do: 'edit-note', id: d.keep, text: drafts['note-text']}, clean);
  if (d.remove) return change({do: 'remove-note', id: d.remove}, clean);
  if (d.mark) return change({do: 'mark', id: d.try, point: d.point, mark: d.mark});
  if (d.claude) return toClaude(d.claude);
  if (d.check) return change({do: 'check', id: d.check});
  if (d.untry) return change({do: 'remove-try', id: d.untry});
  if (d.copyComment) return copyComment(d.copyComment);
  if (d.uncomment) return change({do: 'remove-comment', id: d.uncomment});
});

document.addEventListener('input', e => {
  if (e.target.name === 'verdict') drafts.verdict = e.target.value;
  else if (e.target.id && e.target.closest('.body, .note')) drafts[e.target.id] = e.target.value;
});

$('add').onsubmit = async e => {
  e.preventDefault();
  const before = new Set(V.order);
  if (await change({do: 'add', name: $('idea').value, what: $('about').value, kind: $('kind').value, before: null, epic: $('where').value})) {
    $('idea').value = $('about').value = '';
    const made = V.order.find(id => !before.has(id));
    if (made) reveal(made);
  }
};

$('group').onsubmit = async e => {
  e.preventDefault();
  if (await change({do: 'add-epic', name: $('epic-name').value})) $('epic-name').value = '';
};

document.addEventListener('change', e => {
  if (V && e.target.dataset.regroup) void change({do: 'regroup', id: e.target.dataset.regroup, epic: e.target.value});
});

$('topic').onchange = drawExplain;
$('explaining').onsubmit = async e => {
  e.preventDefault();
  await change({do: 'explain', topic: $('topic').value, words: $('explanation').value}, () => { $('explanation').value = ''; });
};
$('say').onsubmit = async e => {
  e.preventDefault();
  if (await change({do: 'comment', page: $('comment-page').value, words: $('comment').value}, () => { $('comment').value = ''; })) lookAgain();
};
$('think').onsubmit = async e => {
  e.preventDefault();
  if (await change({do: 'note', on: null, kind: 'thought', verdict: null, text: $('thought').value})) $('thought').value = '';
};

document.addEventListener('keydown', e => {
  if (V && (e.metaKey || e.ctrlKey) && !e.shiftKey && e.key === 'z' && !/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) && V.undo) {
    e.preventDefault();
    void change({do: 'undo'});
  }
});

document.addEventListener('pointerdown', e => {
  const grip = e.target.closest('[data-grip]');
  if (!grip || e.button || busy) return;
  e.preventDefault();
  const id = grip.dataset.grip, li = grip.closest('li'), ol = li.parentElement, start = li.nextElementSibling;
  li.classList.add('drag');
  const move = v => {
    if (v.clientY < 70) scrollBy(0, -14);
    if (v.clientY > innerHeight - 70) scrollBy(0, 14);
    for (const other of ol.children) {
      if (other === li) continue;
      const r = other.getBoundingClientRect();
      if (v.clientY >= r.top && v.clientY <= r.bottom) { ol.insertBefore(li, v.clientY < r.top + r.height / 2 ? other : other.nextSibling); break; }
    }
  };
  const stop = async v => {
    removeEventListener('pointermove', move); removeEventListener('pointerup', stop); removeEventListener('pointercancel', stop);
    li.classList.remove('drag');
    if (li.nextElementSibling === start) return;
    if (v.type === 'pointercancel') return draw();
    const below = li.nextElementSibling;
    if (!await change({do: 'move', id, before: below ? below.dataset.id : null}) && V) draw();
  };
  addEventListener('pointermove', move); addEventListener('pointerup', stop); addEventListener('pointercancel', stop);
});

void load();
