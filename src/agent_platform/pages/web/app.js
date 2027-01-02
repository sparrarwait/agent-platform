// The one app (B380). It reads and shows, and sends no orders. Every word from the Mac is put on the
// page as text, never as markup.
//
// It asks only when you open it, come back to it or press Refresh. Asking on a timer would count as
// use, and the sign-in would then never end after 15 minutes unused.
"use strict";

const OLD_AFTER = 300; // seconds, as on the Mac
const PAGES = ["today", "areas", "learn"]; // the others are pages of their own
const $ = (id) => document.getElementById(id);
let goesOld;

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function card(held) {
  const element = make(held.go ? "a" : "div", undefined, `card ${held.tone}`);
  if (held.go) element.href = held.go;
  element.append(make("span", held.title), make("strong", held.value), make("span", held.note));
  return element;
}

// Figures left on the screen grow old. Rather than go on looking fine, they are taken away.
function old(why) {
  clearTimeout(goesOld);
  $("asof").textContent = why;
  $("cards").replaceChildren(card({ title: "Kill switch", value: "Unknown", note: "No fresh reading from the Mac. Treat it as on.", tone: "warn" }));
  $("events").replaceChildren();
  $("events").hidden = true;
  $("digest").hidden = true;
}

function draw(view) {
  $("cards").replaceChildren(...view.cards.map(card));
  const lines = view.events.map((event) => {
    const line = make("li");
    line.append(make("time", event.time), make("span", event.words));
    return line;
  });
  if (!lines.length) lines.push(make("li", view.events_known ? "Nothing yet today." : "Couldn’t read today’s events."));
  $("events").replaceChildren(...lines);
  $("events").hidden = false;
  $("digest").hidden = !view.digest;
  $("digest-written").textContent = view.digest ? `Written at ${view.digest.written}.` : "";
  $("digest-text").textContent = view.digest?.text ?? "";
  $("count").textContent = view.waiting;
  $("count").hidden = !view.waiting;
  clearTimeout(goesOld);
  if (view.fresh) {
    $("asof").textContent = `${view.day}, as of ${view.as_of}.`;
    goesOld = setTimeout(() => old(`These figures are from ${view.as_of}. Press Refresh.`), Math.max(0, OLD_AFTER - view.age) * 1000);
  } else {
    $("asof").textContent = view.as_of ? `${view.day}. The Mac last wrote at ${view.as_of}, which is too old to show.` : `${view.day}. The Mac has written nothing to show.`;
  }
}

async function read() {
  try {
    const answer = await fetch("/api/today", { headers: { Accept: "application/json" }, redirect: "error", cache: "no-store" });
    if (!answer.ok) throw new Error(answer.status);
    draw(await answer.json());
  } catch {
    old("Can’t read from the Mac. If you’ve been signed out, reload the page to sign in.");
  }
}

function show() {
  const asked = location.hash.slice(1);
  const one = asked.startsWith("area-"); // one area's own page, which areas.js fills
  const page = one ? "areas" : PAGES.includes(asked) ? asked : "today";
  for (const name of PAGES) $(name).hidden = one || name !== page;
  $("area").hidden = !one;
  for (const link of document.querySelectorAll(".app-nav > a")) {
    if (link.dataset.place === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  window.scrollTo(0, 0);
}

window.addEventListener("hashchange", show);
document.addEventListener("visibilitychange", () => { if (!document.hidden) void read(); });
$("refresh").addEventListener("click", read);
show();
void read();
