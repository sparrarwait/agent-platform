// The weekly digest page (B241). It shows the finished digest and saves one rating at a time.
// The words come from other people's sites, so everything goes through E() and can only appear as words.
'use strict';
const $ = id => document.getElementById(id);
const E = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const PARTS = {read: 'What to read', listen: 'To listen to, if you have time', aware: 'Worth knowing', world: 'In the world'};
const ANSWERS = {more: 'More like this', fine: 'Fine', less: 'Less like this'};
const KIND = {article: 'to read', paper: 'to read', podcast: 'to hear'};
const day = at => new Date(at).toLocaleDateString('en-GB', {day: 'numeric', month: 'long', year: 'numeric'});

let V = null, shown = null, busy = false, timer;

// In the one app the sign-in is the app's. A sign-in page coming back is not an answer.
const framed = () => document.body.classList.contains('framed');
const signedOut = a => framed() && (a.redirected || a.status === 401);
const OUT = 'You’ve been signed out. Copy anything you’ve typed, then reload to sign in.';

async function ask(path, data) {
  const answer = await fetch(path, data === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)});
  if (signedOut(answer)) return {ok: false, status: 0, got: {error: OUT}};
  const got = await answer.json().catch(() => ({error: 'The page didn’t answer properly. Try again.'}));
  return {ok: answer.ok, status: answer.status, got};
}

async function load() {
  try {
    const {ok, got} = await ask('/api/digest');
    if (!ok) return signIn(got);
    V = got;
    if (!V.editions.some(e => e.id === shown)) shown = V.editions[0]?.id ?? null;
    $('wait').hidden = $('enter').hidden = true;
    $('app').hidden = $('tools').hidden = false;
    $('which').innerHTML = V.editions.map(e => `<option value="${E(e.id)}">${day(e.at)}</option>`).join('');
    $('which').value = shown;
    draw();
  } catch { $('wait').hidden = false; $('wait').textContent = 'The digest isn’t answering. Reload this page in a minute.'; }
}

function signIn(got) {
  if (framed()) { $('wait').hidden = false; $('wait').textContent = got.error; return; }
  $('wait').hidden = $('app').hidden = $('tools').hidden = true;
  $('enter').hidden = false;
  $('how').textContent = got.ready === false
    ? 'No password has been set yet. In Terminal on this Mac, run ~/agent-platform/scripts/roadmap-password.sh and then come back.'
    : 'The same password as the roadmap.';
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
  } catch { $('wrong').textContent = 'The digest isn’t answering. Try again in a minute.'; }
};

$('leave').onclick = async () => { await ask('/api/sign-out', {}); location.reload(); };
$('which').onchange = () => { shown = $('which').value; draw(); scrollTo(0, 0); };

function say(message) {
  $('tmsg').textContent = message;
  $('toast').hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => { $('toast').hidden = true; }, 5000);
}

// --- drawing ------------------------------------------------------------------------------------

const link = ([url, name]) => /^https?:\/\//.test(url)
  ? `<a href="${E(url)}" target="_blank" rel="noopener noreferrer">${E(name)}</a>` : E(name);

function rating(s) {
  const mine = V.ratings[shown]?.[s.id];
  return `<div class="row rate" role="group" aria-label="Rate this story">${Object.entries(ANSWERS).map(([a, words]) =>
    `<button class="btn" type="button" data-story="${E(s.id)}" data-said="${a}" aria-pressed="${mine?.said === a}">${words}</button>`).join('')}</div>
    ${mine?.said === 'less' ? `<div class="row rate why" role="group" aria-label="Why?"><span class="soft">Why? Only if you want to say.</span>${V.reasons.map(w =>
      `<button class="btn" type="button" data-story="${E(s.id)}" data-why="${E(w)}" aria-pressed="${mine.why === w}">${E(w[0].toUpperCase() + w.slice(1))}</button>`).join('')}</div>` : ''}`;
}

function story(s) {
  const about = s.part === 'world' ? s.links.map(link).join(', ')
    : [E(s.source), s.kind === 'paper' ? '' : day(s.published), `about ${s.minutes} minutes ${KIND[s.kind] || ''}`].filter(Boolean).join(' · ');
  return `<article class="story">${s.part === 'world' ? '' : `<h3>${s.links.map(link).join('')}</h3>`}
    <p>${E(s.words)}</p><p class="soft">${about}</p>${rating(s)}</article>`;
}

function draw() {
  const e = V.editions.find(x => x.id === shown);
  if (!e) { $('app').innerHTML = '<p>There is no digest here yet. One is written every Sunday morning.</p>'; return; }
  if (!e.stories.length) {
    $('app').innerHTML = `<p class="soft">This one can’t be rated, because it was written before the rating buttons or its stories weren’t saved.</p><p class="words">${E(e.text)}</p>`;
    return;
  }
  const minutes = e.stories.filter(s => s.part === 'read').reduce((sum, s) => sum + s.minutes, 0);
  $('app').innerHTML = `${V.broken ? '<p class="warn">Your ratings file is damaged, so ratings can’t be saved. Ask Claude to look at it.</p>' : ''}
    ${e.week ? `<p class="lead">${E(e.week)}</p>` : ''}
    <section><h2>Share prices</h2>${e.prices.map(p => `<p>${E(p)}</p>`).join('')}</section>
    ${Object.entries(PARTS).map(([part, name]) => {
      const told = e.stories.filter(s => s.part === part);
      return told.length ? `<section><h2>${name}${part === 'read' ? `, about ${minutes} minutes` : ''}</h2>${part === 'world'
        ? '<p class="soft">Rating these says how well they were told. It doesn’t change which news you get.</p>' : ''}${told.map(story).join('')}</section>` : '';
    }).join('')}
    ${e.notes.length ? `<section><h2>About this digest</h2>${e.notes.map(n => `<p>${E(n)}</p>`).join('')}</section>` : ''}`;
}

document.addEventListener('click', async e => {
  const b = e.target.closest('button[data-story]');
  if (!b || busy) return;
  const {story: id, said, why} = b.dataset, mine = V.ratings[shown]?.[id];
  // Pressing the same button again takes it back.
  const next = why ? {said: 'less', why: mine?.why === why ? null : why} : {said: mine?.said === said ? null : said, why: null};
  busy = true;
  try {
    const {ok, status, got} = await ask('/api/rate', {edition: shown, story: id, ...next});
    if (status === 401) return signIn(got);
    if (!ok) return say(got.error);
    (V.ratings[shown] ??= {})[id] = got;
    draw();
    document.querySelector(`[data-story="${CSS.escape(id)}"][data-${why ? 'why' : 'said'}="${CSS.escape(why || said)}"]`)?.focus({preventScroll: true});
    say(next.said ? 'Saved.' : 'Taken back.');
  } catch { say('The digest isn’t answering, so nothing was saved. Try again in a minute.'); }
  finally { busy = false; }
});

void load();
