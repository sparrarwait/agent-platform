// The area pages (B380). Like the rest of the app it reads only when you look, never on a timer.
"use strict";

{
const TABS = [["now", "Now"], ["roadmap", "Roadmap"], ["scouts", "Scouts"], ["learn", "Learn"]];
let held = [];
let tab = "now";

const rows = (lines) => {
  const list = make("ul", undefined, "list");
  list.append(...lines);
  return list;
};

function row(title, ...under) {
  const line = make("li", undefined, "stack");
  line.append(make("strong", title), ...under.filter(Boolean).map((words) => make("span", words, "soft")));
  return line;
}

function link(words, to) {
  const element = make("a", words);
  element.href = to;
  return element;
}

const state = (on) => (on === null ? "" : on ? "Switched on" : "Switched off");

function part(one) {
  const line = row(one.name, [state(one.on), one.what].filter(Boolean).join(". "));
  const more = make("details");
  more.append(make("summary", "What it does"));
  for (const words of one.does) more.append(make("p", words));
  for (const words of one.does_not) more.append(make("p", `Not: ${words}`, "soft"));
  more.append(make("p", `If it fails: ${one.if_it_fails}`, "soft"));
  line.append(more);
  return line;
}

let said = "";

// Every word here came from a scout's reading of strangers' pages, so it goes on the page as text only,
// and an address is shown, never made into a link.
function suggestion(one) {
  const line = row(one.title, one.why, `${one.scout}, ${one.date}. From ${one.source}: ${one.url}`);
  const buttons = make("div", undefined, "tabs");
  for (const [say, label] of [["explore", "Explore"], ["not-now", "Not now"]]) {
    const button = make("button", label);
    button.type = "button";
    button.addEventListener("click", () => void choose(buttons, one.id, say));
    buttons.append(button);
  }
  line.append(buttons);
  return line;
}

function scoutRow(scout) {
  const line = row(scout.name, `${state(scout.on)}. ${scout.job}`, scout.found);
  if (scout.never.length) {
    const more = make("details");
    more.append(make("summary", "What it never does"), ...scout.never.map((words) => make("p", words)));
    line.append(more);
  }
  if (scout.go) line.append(link("Open it", scout.go));
  return line;
}

async function choose(buttons, id, say) {
  for (const button of buttons.children) button.disabled = true;
  try {
    const answer = await fetch("/api/suggestion", { method: "POST", headers: { "Content-Type": "application/json" },
      redirect: "error", body: JSON.stringify({ id, say }) });
    const done = await answer.json();
    said = done.said ?? done.error;
  } catch {
    said = "That didn’t reach the Mac. Reload the page and look again.";
  }
  await look();
}

const BODY = {
  now: (area) => [make("h2", "Its parts"), rows(area.parts.map(part)),
    ...(area.principles.length ? [make("h2", "What it holds to"), rows(area.principles.map((words) => make("li", words)))] : [])],
  roadmap: (area) => [make("h2", `Planned, in your order. ${area.done} done.`),
    rows(area.planned.length ? area.planned.map((item) => row(item.name, item.state, item.what)) : [row("Nothing planned")]),
    link("Open the roadmap to change it", "/roadmap")],
  scouts: (area) => [make("h2", "Suggestions"), make("p", said, "soft"),
    rows(area.suggestions.length ? area.suggestions.map(suggestion) : [row("Nothing waiting")]),
    make("h2", "Scouts"), rows(area.scouts.length ? area.scouts.map(scoutRow) : [row("No scout works in this area")])],
  learn: (area) => [make("h2", "Learn"), rows([row(`How ${area.name} works`, "The learning page built from this area’s context file")]),
    link("Open the learning page", `/learning#domain-${area.id}`)],
};

function draw() {
  $("areas-asof").textContent = held.length ? "" : "The area pages are made at an install, and there are none yet.";
  $("area-cards").replaceChildren(...held.map((area) => {
    const element = make("a", undefined, "card plain");
    element.href = `/#area-${area.id}`;
    const ideas = area.suggestions.length;
    element.append(make("strong", area.name), make("span", `${area.planned.length} on the roadmap, ${area.done} done`));
    if (ideas) element.append(make("span", `${ideas} suggestion${ideas === 1 ? "" : "s"} waiting`));
    return element;
  }));
  const area = held.find((one) => `#area-${one.id}` === location.hash);
  if (!area) return;
  $("area-name").textContent = area.name;
  $("area-purpose").textContent = area.purpose;
  $("area-tabs").replaceChildren(...TABS.map(([id, label]) => {
    const button = make("button", label);
    button.type = "button";
    button.setAttribute("aria-pressed", String(id === tab));
    button.addEventListener("click", () => { tab = id; said = ""; draw(); });
    return button;
  }));
  $("area-body").replaceChildren(...BODY[tab](area));
}

async function look() {
  if (!/^#area/.test(location.hash)) return;
  draw();
  try {
    const answer = await fetch("/api/areas", { headers: { Accept: "application/json" }, redirect: "error", cache: "no-store" });
    if (!answer.ok) throw new Error(answer.status);
    held = (await answer.json()).areas;
    draw();
  } catch {
    $("areas-asof").textContent = "Can’t read from the Mac. If you’ve been signed out, reload the page to sign in.";
  }
}

window.addEventListener("hashchange", () => { tab = "now"; said = ""; void look(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden) void look(); });
void look();
}
