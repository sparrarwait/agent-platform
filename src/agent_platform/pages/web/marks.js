// Your marks on the learning area's questions, kept on the Mac (B180). Only the app adds this to the learning
// page, which asks nothing of any network by itself. It asks when opened or marked, and never on a timer.
"use strict";

window.sharedMarks = async (order) => {
  const sent = order
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(order), redirect: "error" }
    : { redirect: "error", cache: "no-store" };
  let answer, got;
  try {
    answer = await fetch("/api/marks", sent);
    got = await answer.json();
  } catch {
    throw new Error("If you’ve been signed out, reload the page to sign in");
  }
  if (!answer.ok) throw new Error(got.error);
  return got;
};
