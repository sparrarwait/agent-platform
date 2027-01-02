// The reports (B382). The Mac has already worked out every word, so this only lays them out, as text.
"use strict";

{
const $ = (id) => document.getElementById(id);
let held = [];
let picked = "overview";

const make = (tag, text) => {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  return element;
};

function line(cells, tag) {
  const row = make("tr");
  row.append(...cells.map((words) => make(tag, words)));
  return row;
}

// A wide table is hard to read on a small screen, so each row becomes a card with its columns named.
function cards(one) {
  const list = make("ul");
  list.className = "list";
  list.append(...one.rows.map((row) => {
    const item = make("li");
    item.className = "stack";
    item.append(make("strong", row[0]), ...row.slice(1).flatMap((words, i) => {
      if (!words) return [];
      const part = make("span", `${one.columns[i + 1]}: ${words}`);
      part.className = "soft";
      return [part];
    }));
    return item;
  }));
  return list;
}

function block(one) {
  const part = make("section");
  part.className = "report";
  part.append(make("h2", one.title));
  if (one.note) part.append(make("p", one.note));
  if (one.rows.length && one.columns.length > (window.innerWidth < 600 ? 3 : 5)) {
    part.append(cards(one));
  } else if (one.rows.length) {
    const table = make("table");
    table.append(line(one.columns, "th"), ...one.rows.map((row) => line(row, "td")));
    part.append(table);
  } else if (one.columns.length) {
    part.append(make("p", "Nothing yet."));
  }
  return part;
}

function draw() {
  $("which").replaceChildren(...held.map((report) => {
    const button = make("button", report.name);
    button.type = "button";
    button.setAttribute("aria-pressed", String(report.id === picked));
    button.addEventListener("click", () => { picked = report.id; history.replaceState(null, "", `#${picked}`); draw(); });
    return button;
  }));
  $("report").replaceChildren(...(held.find((report) => report.id === picked)?.blocks ?? []).map(block));
}

async function look() {
  try {
    const answer = await fetch("/api/reports", { headers: { Accept: "application/json" }, redirect: "error", cache: "no-store" });
    if (!answer.ok) throw new Error(answer.status);
    const found = await answer.json();
    held = found.reports;
    $("asof").textContent = !held.length ? "The Mac hasn’t made the reports yet. It does once an hour."
      : `Made at ${found.made}.${found.complete ? "" : " What comes from the repository is missing, so some tables are empty."}`;
    draw();
  } catch {
    $("asof").textContent = "Can’t read from the Mac. If you’ve been signed out, reload the page to sign in.";
  }
}

picked = location.hash.slice(1) || picked;
$("refresh").addEventListener("click", () => void look());
void look();
}
