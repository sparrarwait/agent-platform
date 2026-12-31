"use strict";
// Everything from a draft is put on the page as text, never as HTML.

const $ = (id) => document.getElementById(id);

function make(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

// In the one app the sign-in is the app's, and sending asks for the password again (B381).
const framed = () => document.body.classList.contains("framed");
const OUT = "You’ve been signed out. Reload this page to sign in.";

async function call(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  if (framed() && (response.redirected || response.status === 401)) return { status: 401, data: { error: OUT } };
  const data = await response.json().catch(() => ({}));
  return { status: response.status, data };
}

function show(signedIn) {
  $("sign-in").hidden = signedIn;
  $("signed-in").hidden = !signedIn;
}

function card(draft, view) {
  const type = view.types[draft.type] || { name: draft.type, from: "not known" };
  const box = make("section");
  box.append(make("h3", draft.subject));
  box.append(make("p", "Type: " + type.name));
  box.append(make("p", "From: " + type.from));
  box.append(make("p", "To: " + (draft.to === "owner" ? "you" : draft.to)));
  if (type.unasked) box.append(make("p", "This kind goes by itself, without your Send. Reject stops it if it is still here."));
  const text = make("pre", draft.body);
  text.style.whiteSpace = "pre-wrap";
  box.append(text);
  if (draft.problem) box.append(make("p", draft.problem));
  if (draft.fields) {
    box.append(make("h4", "Attached: " + draft.attachment + ", filled in like this"));
    const table = make("table");
    for (const [name, value] of draft.fields) {
      const row = make("tr");
      const cell = make("td", value || "(left blank)");
      cell.style.whiteSpace = "pre-wrap";
      row.append(make("th", name), cell);
      table.append(row);
    }
    box.append(table);
  }
  if (draft.approved) {
    box.append(make("p", "You've decided. The Mac is acting on it."));
    return box;
  }
  const password = make("input");
  if (view.asks_password) {
    const label = make("label", "Your password, to send");
    password.type = "password";
    password.autocomplete = "current-password";
    label.append(password);
    box.append(label);
  }
  for (const [say, label] of [["send", "Send"], ["reject", "Reject"]]) {
    const button = make("button", label);
    button.type = "button";
    button.disabled = say === "send" && (!view.ready || Boolean(draft.problem));
    button.addEventListener("click", async () => {
      button.disabled = true;
      const asked = { id: draft.id, sha256: draft.sha256, say };
      if (say === "send" && view.asks_password) asked.password = password.value;
      const answer = await call("/api/decide", asked);
      if (answer.status === 403) { // a wrong password: keep the draft on the screen and try again
        $("message").textContent = answer.data.error;
        password.value = "";
        button.disabled = false;
        return;
      }
      if (answer.status === 200) {
        $("message").textContent = say === "send" ? "Approved. Look again in a minute." : "Rejected.";
        draw(answer.data);
      } else {
        $("message").textContent = answer.data.error || "That didn't work.";
        await load();
      }
    });
    box.append(button);
  }
  return box;
}

function draw(view) {
  $("off").hidden = view.ready;
  const drafts = view.drafts.map((draft) => card(draft, view));
  $("drafts").replaceChildren(...(drafts.length ? drafts : [make("p", "Nothing is waiting.")]));
  $("done").replaceChildren(...view.done.map((d) =>
    make("li", `${d.when.slice(0, 16).replace("T", " ")} UTC, ${d.state}: ${d.subject}${d.note ? ". " + d.note : ""}`)));
}

async function load() {
  const answer = await call("/api/mail");
  if (answer.status === 200) {
    show(true);
    draw(answer.data);
    return;
  }
  if (framed()) {
    $("message").textContent = answer.data.error || "That didn’t work. Reload this page.";
    return;
  }
  show(false);
  if (answer.data.ready === false) $("message").textContent = "Set a password first: scripts/roadmap-password.sh";
}

$("sign-in").addEventListener("submit", async (event) => {
  event.preventDefault();
  const answer = await call("/api/sign-in", { password: $("password").value });
  $("password").value = "";
  $("message").textContent = answer.status === 200 ? "" : answer.data.error || "That didn't work.";
  if (answer.status === 200) await load();
});
$("refresh").addEventListener("click", () => void load());
$("sign-out").addEventListener("click", async () => {
  await call("/api/sign-out", {});
  $("drafts").replaceChildren();
  $("done").replaceChildren();
  show(false);
});
void load();
