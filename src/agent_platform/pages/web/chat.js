// The chat on every page (B436). Every word from the Mac or the model goes on the page as text.
// It asks the Mac only when opened, after you send, and while an answer is on its way.
"use strict";

{
const TYPES = [["question", "Question"], ["comment", "Comment"], ["feature", "New feature"]];
const TRIES = 60; // at four seconds each, then it stops, so the sign-in can still end
const el = (tag, text, className) => {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
};

const open = el("button", "Ask about this page", "chat-open");
const panel = el("aside", undefined, "chat");
const close = el("button", "Close");
const log = el("div", undefined, "chat-log");
const note = el("p", undefined, "chat-note");
const types = el("div", undefined, "chat-types");
const words = el("textarea");
const send = el("button", "Send", "chat-send");
const save = el("button");
let type = "question";
let timer;
let tries = 0;

open.type = close.type = send.type = save.type = "button";
panel.hidden = true;
panel.setAttribute("aria-label", "Chat about this page");
words.rows = 3;
words.maxLength = 1000;
words.setAttribute("aria-label", "Your message");
note.setAttribute("role", "status");
const head = el("header");
head.append(el("strong", "About this page"), close);
types.append(...TYPES.map(([id, label]) => {
  const button = el("button", label);
  button.type = "button";
  button.setAttribute("aria-pressed", String(id === type));
  button.addEventListener("click", () => {
    type = id;
    for (const other of types.children) other.setAttribute("aria-pressed", String(other === button));
  });
  return button;
}));
panel.append(head, log, note, types, words, send, save);
document.body.append(open, panel);

function page() {
  const path = location.pathname.slice(1);
  if (path) return path;
  const asked = location.hash.slice(1);
  if (asked.startsWith("area-")) return `area/${asked.slice(5)}`;
  return asked === "areas" || asked === "learn" ? asked : "today";
}

// The words on the screen, which is what you are asking about. An email's words are left out.
function seen() {
  if (page() === "mail") return "";
  const main = document.querySelector("main, #page");
  const shown = main ? main.innerText : [...document.body.children].filter((e) => e !== panel && e !== open && !e.matches("nav, script")).map((e) => e.innerText).join("\n");
  return shown.replace(/\n{3,}/g, "\n\n").slice(0, 6000);
}

function draw(view) {
  const here = view.entries.filter((entry) => entry.page === page());
  log.replaceChildren(...here.flatMap((entry) => {
    const you = el("p", entry.text, "chat-you");
    const reply = entry.reply === null ? "The Mac’s model is thinking…" : entry.reply || "No answer. It is kept for Claude.";
    return [you, el("p", reply, "chat-model")];
  }));
  log.scrollTop = log.scrollHeight;
  note.textContent = view.ready ? "The Mac’s model. It can be wrong." : "The Mac’s model isn’t answering. What you write is still kept.";
  save.textContent = `Save for Claude (${view.unsaved} new)`;
  save.disabled = !view.unsaved;
  clearTimeout(timer);
  if (view.waiting && !panel.hidden && tries++ < TRIES) timer = setTimeout(look, 4000);
}

async function call(path, data) {
  const answer = await fetch(path, { method: data ? "POST" : "GET", redirect: "error", cache: "no-store",
    headers: data ? { "Content-Type": "application/json" } : { Accept: "application/json" }, body: data && JSON.stringify(data) });
  const got = await answer.json();
  if (!answer.ok) throw new Error(got.error || answer.status);
  return got;
}

const failed = (error) => {
  note.textContent = error instanceof TypeError ? "Can’t reach the Mac. If you’ve been signed out, reload the page." : error.message;
};

async function look() {
  try { draw(await call("/api/chat")); } catch (error) { failed(error); }
}

open.addEventListener("click", () => { panel.hidden = false; open.hidden = true; tries = 0; void look(); });
close.addEventListener("click", () => { panel.hidden = true; open.hidden = false; clearTimeout(timer); });
send.addEventListener("click", async () => {
  send.disabled = true;
  try {
    await call("/api/chat", { page: page(), type, text: words.value, seen: seen() });
    words.value = "";
    tries = 0;
    await look();
  } catch (error) { failed(error); }
  send.disabled = false;
});
save.addEventListener("click", async () => {
  save.disabled = send.disabled = true; // the chat is held while the file is made
  try {
    const done = await call("/api/chat-file", {});
    await look();
    note.textContent = `${done.said}. It’s in Platform comments on the Mac.`;
  } catch (error) { failed(error); }
  send.disabled = false;
});
window.addEventListener("hashchange", () => { if (!panel.hidden) void look(); });
}
