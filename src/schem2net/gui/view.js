// Run by the desktop application in its own script world over the page `schem2net
// report` writes. It relies on that page's markup only: net entries `aside
// li[data-net]`, review entries `li[data-mark]`, both within `#entries`, and one `main
// section` holding an svg per page read, whose `.read` holds what was read. Selection
// itself is left to the page's own click handler.
"use strict";

const css = document.createElement("style");
css.textContent = `
  body { display: block; height: auto; }
  aside { display: none; }
  main { overflow: visible; padding: 8px 12px; }
  section { margin-bottom: 12px; }
  h2 { margin: 0 0 6px; font-size: 12px; }
  main svg { display: block; margin: 0 auto; }
  main { user-select: none; }
  main [data-net] { cursor: pointer; }
  .s2n-drag * { cursor: grabbing !important; }
  /* As thick on the screen at any zoom, so that rings do not grow over what they mark */
  .low, .unnumbered, .guess, .s2n-part { vector-effect: non-scaling-stroke; stroke-width: 2px; }
  .guess { stroke-dasharray: 3px 2px; }
  .mark.on { stroke-width: 4px; }
  .s2n-part { fill: none; stroke: var(--fg); }
  /* The sheet alone, as printed, on white in the dark too */
  .s2n-plain .read { display: none; }
  .s2n-plain .printed { opacity: 1; filter: none; }
  .s2n-plain main svg { background: #fff; }
  .s2n-plain .s2n-part { stroke: #1d2127; }
  /* The net selected is seen on a whole page too, where its wires may be short stubs */
  main line.on { vector-effect: non-scaling-stroke; stroke-width: 5px; }
  main circle[fill].on {
    r: 0.9px;
    stroke: var(--fg);
    stroke-width: 2px;
    vector-effect: non-scaling-stroke;
  }
`;
document.head.append(css);

const s2n = {
  zoom: 1,

  svgs: () => [...document.querySelectorAll("main section svg")],

  // Page numbers of the pages shown, in order.
  pages() {
    return s2n.svgs().map((svg) => +svg.getAttribute("aria-label").split(" ")[1]);
  },

  // What the window leaves for a page beside its scroll bars and margins.
  room() {
    const { clientWidth, clientHeight } = document.documentElement;
    return [clientWidth - 24, clientHeight - 40];
  },

  // Size each page to fit the window, times the zoom.
  layout() {
    const [across, down] = s2n.room();
    for (const svg of s2n.svgs()) {
      const [, , w, h] = svg.getAttribute("viewBox").split(" ").map(Number);
      const fit = Math.min(across / w, down / h) * s2n.zoom;
      svg.style.width = `${w * fit}px`;
      svg.style.height = `${h * fit}px`;
    }
    settle();
  },

  // Zoom by a factor, keeping the point at (x, y) in the window where it is.
  zoomBy(factor, x = innerWidth / 2, y = innerHeight / 2) {
    const before = s2n.zoom;
    s2n.zoom = Math.min(32, Math.max(0.25, before * factor));
    const k = s2n.zoom / before;
    const left = scrollX + x;
    const top = scrollY + y;
    s2n.layout();
    tell();
    scrollTo(left * k - x, top * k - y);
  },

  // Whole pages at the window's size.
  fit() {
    const page = s2n.current();
    s2n.zoom = 1;
    s2n.layout();
    tell();
    s2n.page(page);
  },

  page(index) {
    const svgs = s2n.svgs();
    if (svgs.length) svgs[Math.max(0, Math.min(index, svgs.length - 1))].parentElement.scrollIntoView();
  },

  // Index of the page filling the middle of the window.
  current() {
    let index = 0;
    s2n.svgs().forEach((svg, k) => {
      if (svg.parentElement.getBoundingClientRect().top < innerHeight / 2) index = k;
    });
    return index;
  },

  // Zoom to a box on a page, at least w by h millimetres of it, with the box in the middle.
  frame(svg, x0, y0, x1, y1, w, h) {
    const [, , across, down] = svg.getAttribute("viewBox").split(" ").map(Number);
    const fit = Math.min(s2n.room()[0] / across, s2n.room()[1] / down);
    const scale = Math.min(
      innerWidth / Math.max(w, 1.6 * (x1 - x0)),
      innerHeight / Math.max(h, 1.6 * (y1 - y0)),
    );
    s2n.zoom = Math.min(32, Math.max(1, scale / fit));
    s2n.layout();
    tell();
    const at = svg.getBoundingClientRect();
    const k = at.width / across;
    scrollTo({
      left: scrollX + at.left + ((x0 + x1) / 2) * k - innerWidth / 2,
      top: scrollY + at.top + ((y0 + y1) / 2) * k - innerHeight / 2,
      behavior: "instant",
    });
  },

  // Back to no selection; the page's own handler clears a net.
  clear() {
    document.querySelector("aside li[data-net].on")?.click();
    document.querySelectorAll(".mark.on").forEach((e) => e.classList.remove("on"));
    document.querySelectorAll(".s2n-part").forEach((e) => e.remove());
  },

  // A net, zoomed to where it is on the page asked for, else the one in view, else the
  // first that shows it.
  net(id, stay = false, page = null) {
    s2n.clear();
    const [left, top] = [scrollX, scrollY];
    const seen = s2n.pages()[s2n.current()];
    document.querySelector(`aside li[data-net="${CSS.escape(id)}"]`)?.click();
    if (stay) scrollTo({ left, top, behavior: "instant" });
    const on = (n) => [...document.querySelectorAll(`main svg[aria-label="Page ${n}"] [data-net].on`)];
    const shown = [page, seen, ...s2n.pages()].map(on).find((marks) => marks.length);
    if (stay || !shown) return;
    const boxes = shown.map((e) => e.getBBox());
    s2n.frame(
      shown[0].ownerSVGElement,
      Math.min(...boxes.map((b) => b.x)),
      Math.min(...boxes.map((b) => b.y)),
      Math.max(...boxes.map((b) => b.x + b.width)),
      Math.max(...boxes.map((b) => b.y + b.height)),
      120,
      82,
    );
  },

  // What a correction changed: the entries beside the drawing, and by page what is drawn
  // over it. The view stays where it is.
  redraw(entries, pages) {
    s2n.clear(); // a sheet not sent keeps its drawing, which must not stay marked
    document.body.classList.remove("focus");
    document.getElementById("entries").innerHTML = entries;
    for (const [page, marks] of Object.entries(pages)) {
      document.querySelector(`main svg[aria-label="Page ${page}"] .read`).innerHTML = marks;
    }
  },

  // A review entry, zoomed to its spot.
  mark(id, stay = false) {
    s2n.clear();
    const mark = document.getElementById(id);
    mark?.classList.add("on");
    if (stay || !mark) return;
    const [x, y] = [+mark.getAttribute("cx"), +mark.getAttribute("cy")];
    s2n.frame(mark.ownerSVGElement, x, y, x, y, 80, 55);
  },

  // A part's outline, zoomed to.
  part(page, x0, y0, x1, y1, stay = false) {
    s2n.clear();
    const svg = document.querySelector(`main svg[aria-label="Page ${page}"]`);
    if (!svg) return;
    const box = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    box.setAttribute("class", "s2n-part");
    box.setAttribute("x", x0 - 1);
    box.setAttribute("y", y0 - 1);
    box.setAttribute("width", x1 - x0 + 2);
    box.setAttribute("height", y1 - y0 + 2);
    svg.append(box);
    if (!stay) s2n.frame(svg, x0, y0, x1, y1, 80, 55);
  },

  // A ring about a pin such as R1.2, zoomed to, where it is drawn on a net.
  pin(name, stay = false) {
    const titles = [...document.querySelectorAll("main svg circle[data-net] title")];
    const pin = titles.find((title) => title.textContent === name)?.parentElement;
    if (!pin) return;
    const [x, y] = [+pin.getAttribute("cx"), +pin.getAttribute("cy")];
    const ring = pin.cloneNode();
    ring.setAttribute("class", "s2n-part");
    ring.setAttribute("r", 1.8);
    ring.removeAttribute("fill");
    ring.removeAttribute("data-net");
    pin.ownerSVGElement.append(ring);
    if (!stay) s2n.frame(pin.ownerSVGElement, x, y, x, y, 80, 55);
  },

  // Part of a page drawn as finely as it is shown, over the page's coarser picture, which
  // is cut away there. The box is in shares of the page.
  async sharp(page, x0, y0, x1, y1, uri) {
    const svg = document.querySelector(`main svg[aria-label="Page ${page}"]`);
    const coarse = svg?.querySelector("image.printed");
    if (!coarse) return;
    const picture = new Image();
    picture.src = uri;
    await picture.decode(); // before the coarse one goes, so that nothing flickers
    const [, , w, h] = svg.getAttribute("viewBox").split(" ").map(Number);
    const fine = svg.querySelector(".s2n-fine") || coarse.cloneNode();
    fine.classList.add("s2n-fine");
    fine.removeAttribute("style");
    fine.setAttribute("href", uri);
    fine.setAttribute("x", x0 * w);
    fine.setAttribute("y", y0 * h);
    fine.setAttribute("width", (x1 - x0) * w);
    fine.setAttribute("height", (y1 - y0) * h);
    coarse.after(fine);
    const hole = `M${x0 * w} ${y0 * h}H${x1 * w}V${y1 * h}H${x0 * w}Z`;
    coarse.style.clipPath = `path(evenodd, "M0 0H${w}V${h}H0Z${hole}")`;
  },
};

// The application reads which page is in view from the title, "s2n 2 of 1,2,5", or
// "s2n 0 of -" when no page is shown.
const tell = () => {
  // The empty page between reports must not be taken for one with no sheets
  if (!document.getElementById("entries")) return;
  document.title = `s2n ${s2n.current()} of ${s2n.pages().join(",") || "-"}`;
};

// Once the view rests, ask for what it shows of each page, and a little around it, drawn
// as finely as it is shown: "s2n-see 1 4200 2970 0 300 1800 1500", the page's width and
// height in pixels and the box wanted, and so on for the next page.
let resting, asked;
const settle = () => {
  clearTimeout(resting);
  resting = setTimeout(() => {
    const words = [];
    s2n.svgs().forEach((svg, k) => {
      const at = svg.getBoundingClientRect();
      const [w, h] = [at.width, at.height].map((v) => Math.round(v * devicePixelRatio));
      const part = (from, size, all) => {
        const reach = [-from - size / 4, -from + 1.25 * size].map((v) => v * devicePixelRatio);
        return reach.map((v) => Math.round(Math.min(all, Math.max(0, v))));
      };
      const [x0, x1] = part(at.left, innerWidth, w);
      const [y0, y1] = part(at.top, innerHeight, h);
      if (at.bottom > 0 && at.top < innerHeight && x1 > x0 && y1 > y0) {
        words.push(s2n.pages()[k], w, h, x0, y0, x1, y1);
        return;
      }
      svg.querySelector(".s2n-fine")?.remove();
      svg.querySelector("image.printed")?.removeAttribute("style");
    });
    if (words.join(" ") === asked) return;
    asked = words.join(" ");
    document.title = `s2n-see ${asked}`;
    setTimeout(tell, 50);
  }, 120);
};
addEventListener("scroll", () => (tell(), settle()), { passive: true });
addEventListener("resize", () => s2n.layout());
addEventListener(
  "wheel",
  (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    s2n.zoomBy(Math.exp(-e.deltaY / 400), e.clientX, e.clientY);
  },
  { passive: false },
);

// The drawing is moved by dragging it with the left or middle button.
let drag = null; // where the pointer was, and whether it has moved since the button went down
addEventListener("mousedown", (e) => {
  drag = e.button < 2 && e.target.closest?.("main") ? { x: e.clientX, y: e.clientY } : null;
  if (e.button === 1) e.preventDefault(); // else the browser scrolls by itself
});
addEventListener("mousemove", (e) => {
  if (!drag || !e.buttons) return;
  const [dx, dy] = [drag.x - e.clientX, drag.y - e.clientY];
  if (!drag.moved && Math.hypot(dx, dy) < 5) return;
  drag = { x: e.clientX, y: e.clientY, moved: true };
  document.documentElement.classList.add("s2n-drag");
  scrollBy({ left: dx, top: dy, behavior: "instant" });
});
addEventListener("mouseup", () => document.documentElement.classList.remove("s2n-drag"));

// A click on the drawing: the net within reach, or the place, for the application to
// select. "s2n-at 1 85.20 40.10 n12" in the title, then the page in view again; s2n-menu
// where it was the right button.
const REACH = 6; // pixels around the pointer
const point = (word, e) => {
  const svg = e.isTrusted && !drag?.moved && e.target.closest?.("main svg");
  if (!svg) return;
  let net = "";
  for (const r of [0, REACH / 2, REACH]) {
    for (let k = 0; k < 8 && !net; k++) {
      const x = e.clientX + r * Math.cos((k * Math.PI) / 4);
      const y = e.clientY + r * Math.sin((k * Math.PI) / 4);
      net = document.elementFromPoint(x, y)?.closest("main [data-net]")?.dataset.net || "";
    }
  }
  const at = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse());
  const page = svg.getAttribute("aria-label").split(" ")[1];
  document.title = `${word} ${page} ${at.x.toFixed(2)} ${at.y.toFixed(2)} ${encodeURIComponent(net)}`;
  setTimeout(tell, 50);
};
addEventListener("click", (e) => point("s2n-at", e));
addEventListener("contextmenu", (e) => (e.preventDefault(), point("s2n-menu", e)));
addEventListener("dblclick", (e) => point("s2n-edit", e));
s2n.layout();
tell();
