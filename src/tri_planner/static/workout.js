// The charts over a finished workout: the time, the distance and each line's value at the point under the mouse, under
// a finger drawn along the chart, or at the arrow keys. The values come with the page (`workout_stats._readings`), the
// means the lines are drawn from. A marker shows the same point on the route (`route.Picture.spots`), when there is one.
// Without this script the charts and the route are pictures with their labels.
(() => {
  const SVG = "http://www.w3.org/2000/svg";
  const clamp = (n, low, high) => Math.min(Math.max(n, low), high);

  function draw(name, className, parent) {
    const el = document.createElementNS(SVG, name);
    el.setAttribute("class", className);
    parent.append(el);
    return el;
  }

  function line(name, value) {
    const row = document.createElement("div");
    const label = document.createElement("span");
    const strong = document.createElement("strong");
    label.textContent = name;
    strong.textContent = value;
    row.append(label, strong);
    return row;
  }

  // Moves the route's marker to a point of the charts, or hides it: off the charts, or without a position there.
  function marker(box) {
    if (!box) return () => {};
    const here = box.querySelector(".here");
    const spots = JSON.parse(box.dataset.spots);
    return (at) => {
      const spot = at === null ? null : spots[at];
      here.style.display = spot ? "" : "none";
      if (spot) {
        here.setAttribute("cx", spot[0]);
        here.setAttribute("cy", spot[1]);
      }
    };
  }

  // One chart: the desktop's or the phone's. It keeps its own point; only one of the two is on screen.
  function live(box, points, mark) {
    const svg = box.querySelector("svg");
    const [width, left, right] = ["width", "left", "right"].map((k) => Number(box.dataset[k]));
    const ys = JSON.parse(box.dataset.ys);
    const last = points.at.length - 1;
    let at = null;

    const cursor = draw("g", "cursor", svg);
    const guide = draw("line", "guide", cursor);
    guide.setAttribute("y1", 18);
    guide.setAttribute("y2", svg.viewBox.baseVal.height - 18);
    const dots = points.rows.map((row) => draw("circle", row.css, cursor));
    dots.forEach((dot) => dot.setAttribute("r", 4));
    const readout = document.createElement("div");
    readout.className = "readout";
    readout.setAttribute("aria-hidden", "true");
    box.append(readout);

    function hide() {
      cursor.style.display = "none";
      readout.hidden = true;
      mark(null);
    }

    function show(index) {
      at = clamp(index, 0, last);
      const x = left + ((right - left) * (at + 0.5)) / (last + 1);
      guide.setAttribute("x1", x);
      guide.setAttribute("x2", x);
      dots.forEach((dot, i) => {
        const y = ys[i][at];
        dot.style.display = y === null ? "none" : "";
        if (y !== null) {
          dot.setAttribute("cx", x);
          dot.setAttribute("cy", y);
        }
      });
      const rows = points.rows.map((row) => [row.name, row.values[at]]);
      const head = [["Time", points.at[at]], ...(points.far[at] ? [["Distance", points.far[at]]] : [])];
      readout.replaceChildren(...[...head, ...rows].map(([name, value]) => line(name, value)));
      readout.hidden = false;
      // Beside the line, on the side with more room, and never past the chart's edges.
      const lineAt = (x / width) * box.clientWidth;
      const wide = readout.offsetWidth;
      const beside = x > width / 2 ? lineAt - wide - 12 : lineAt + 12;
      readout.style.left = `${Math.round(clamp(beside, 0, Math.max(0, box.clientWidth - wide)))}px`;
      cursor.style.display = "";
      mark(at);
      box.setAttribute("aria-valuenow", at);
      box.setAttribute("aria-valuetext", [...head, ...rows].map((pair) => pair.join(" ")).join(", "));
    }

    function follow(event) {
      const r = svg.getBoundingClientRect();
      const x = ((event.clientX - r.left) / r.width) * width;
      show(Math.floor(((x - left) / (right - left)) * (last + 1)));
    }

    box.addEventListener("pointermove", follow);
    box.addEventListener("pointerdown", follow);
    // A lifted finger leaves its values on screen, to read them; a tap elsewhere puts them away.
    box.addEventListener("pointerleave", (event) => {
      if (event.pointerType === "mouse" && !box.matches(":focus-visible")) hide();
    });
    document.addEventListener("pointerdown", (event) => {
      if (!box.contains(event.target)) hide();
    });

    // A slider for the keyboard and screen readers, which say its value.
    box.classList.add("live");
    box.tabIndex = 0;
    box.setAttribute("role", "slider");
    box.setAttribute("aria-label", svg.getAttribute("aria-label"));
    box.setAttribute("aria-valuemin", 0);
    box.setAttribute("aria-valuemax", last);
    box.setAttribute("aria-valuenow", 0);
    box.setAttribute("aria-valuetext", `Time ${points.at[0]}`);
    box.addEventListener("focus", () => {
      if (box.matches(":focus-visible")) show(at ?? 0);
    });
    box.addEventListener("blur", hide);
    box.addEventListener("keydown", (event) => {
      const by = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1, PageDown: -12, PageUp: 12 }[event.key];
      if (event.key === "Escape") return hide();
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (by) show((at ?? 0) + by);
      else if (event.key === "Home") show(0);
      else if (event.key === "End") show(last);
      else return;
      event.preventDefault();
    });
    hide();
  }

  document.querySelectorAll(".workout-over").forEach((over) => {
    const points = JSON.parse(over.dataset.points);
    const route = document.getElementById(over.dataset.route);
    // Each size of the charts moves the marker on the route of its own size.
    over.querySelectorAll(".chart-box").forEach((box) => {
      const size = box.classList.contains("phone-only") ? "phone-only" : "desktop-only";
      live(box, points, marker(route?.querySelector(`.route-box.${size}`)));
    });
  });
})();
