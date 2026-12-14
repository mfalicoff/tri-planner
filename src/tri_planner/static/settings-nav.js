// Settings as an index and pages (docs/design/screens/navigation.html).
// On the index, an anchor of the old one-page Settings (/settings#training) goes to its page now; the server can't
// see anchors, so the index carries the map (settings_view.ANCHORS) in data-anchors. On a page, an anchor naming a
// row that opens (/settings/routine#commute) opens it.
(() => {
  const index = document.querySelector("[data-anchors]");
  const hash = decodeURIComponent(location.hash.slice(1));
  if (index && hash) {
    const anchors = JSON.parse(index.dataset.anchors);
    if (anchors[hash]) {
      location.replace(anchors[hash]);
      return;
    }
  }
  const open = () => {
    const id = decodeURIComponent(location.hash.slice(1));
    const target = id && document.getElementById(id);
    if (!target) return;
    const row = target.closest("details") || (target.tagName === "DETAILS" ? target : null);
    if (row && !row.open) {
      row.open = true;
      target.scrollIntoView({ block: "start" });
    }
  };
  open();
  addEventListener("hashchange", open);
})();
