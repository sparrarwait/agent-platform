// The loops page of the one app (B422). It reads and shows, and sends no orders. Every word from the
// Mac is put on the page as text, never as markup. It asks only when opened or when Refresh is pressed.
"use strict";

const $ = (id) => document.getElementById(id);
const days = (n) => (n === 0 ? "today" : n === 1 ? "1 day" : `${n} days`);

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function line(words, note, className) {
  const item = make("li", undefined, className);
  item.append(make("span", words));
  if (note) item.append(make("span", note, "soft"));
  return item;
}

function fill(id, lines, none) {
  $(id).replaceChildren(...(lines.length ? lines : [make("li", none)]));
}

function card(title, value, tone) {
  const element = make("div", undefined, `card ${tone}`);
  element.append(make("span", title), make("strong", String(value)));
  return element;
}

function draw(view) {
  if (!view.fresh) {
    $("found").hidden = true;
    $("asof").textContent = "The Mac’s daily check of the loops has written nothing in the last three days, so nothing is shown.";
    return;
  }
  $("asof").textContent = `As checked on ${view.as_of}.`;
  $("counts").replaceChildren(card("Closed", view.counts.Closed, "ok"), card("Half", view.counts.Half, "plain"),
    card("Open", view.counts.Open, view.counts.Open ? "warn" : "plain"));
  fill("below", view.below.map((m) => line(m.what, m.late ? `${days(m.days)}, not acted on` : days(m.days))), "Nothing is below its bar.");
  fill("missing", view.missing.map((m) => line(m.what, days(m.days))), "Every figure is arriving.");
  $("period").textContent = `Put right in the last ${view.period} days`;
  fill("recovered", view.recovered.map((m) => line(m.what, `${m.on}, after ${days(m.days)}`)), "Nothing has needed putting right.");
  fill("yours", view.yours.map((what) => line(what)), "Nothing.");
  fill("measures", view.measures.map((m) => line(`${m.what}. ${m.bar}`, `${m.state} · ${m.protects} · ${m.runs}`, "stack")), "None.");
  $("found").hidden = false;
}

async function read() {
  try {
    const answer = await fetch("/api/loops", { headers: { Accept: "application/json" }, redirect: "error", cache: "no-store" });
    if (!answer.ok) throw new Error(answer.status);
    draw(await answer.json());
  } catch {
    $("found").hidden = true;
    $("asof").textContent = "Can’t read from the Mac. If you’ve been signed out, reload the page to sign in.";
  }
}

$("refresh").addEventListener("click", read);
void read(); // it catches its own failures and says so on the page
