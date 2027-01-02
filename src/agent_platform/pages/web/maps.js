// Which map is shown. The map itself runs shut off from this page.
"use strict";

for (const button of document.querySelectorAll("#which button")) {
  button.addEventListener("click", () => {
    for (const other of button.parentElement.children) other.setAttribute("aria-pressed", String(other === button));
    const frame = document.getElementById("map");
    frame.title = `${button.textContent} map`;
    frame.src = `/${button.dataset.map}-map.html`;
  });
}
