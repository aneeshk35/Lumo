/* Draws question text that has pictures in it: equations, graphs, tables and underlined words.

   A question that needs this carries `rich`: {passage, question, choices, explanation}, each a list
   of blocks. The plain text fields (passage, question, choices, explanation) stay as the fallback
   and for search. Nothing here uses innerHTML, so question data can never run code.

   Blocks: {t: 'p' | 'center' | 'eq' | 'list' | 'quote' | 'fig' | 'table', c: ...}
   Inline pictures: [file name, width in em, height in em, baseline offset in em].
   \u0001 and \u0002 inside text start and end an underline. */
(function () {
  'use strict';
  const U0 = '\u0001', U1 = '\u0002';
  const IMAGES = 'qimg/';
  const EQ_SCALE = 0.88;   // equations are set larger than body text in the source
  const FIG_SCALE = 0.7;   // graphs and tables at source size would dwarf the text
  const MAX_RETRIES = 3;

  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };

  // a request can be dropped when many arrive at once: try again instead of leaving a hole
  function load(img, name) {
    let tries = 0;
    img.addEventListener('error', () => {
      if (tries >= MAX_RETRIES) return;
      tries += 1;
      setTimeout(() => { img.src = `${IMAGES}${name}.png?retry=${tries}`; }, 250 * tries);
    });
    img.src = `${IMAGES}${name}.png`;
  }

  function equation([name, w, h, v]) {
    const img = el('img', 'eq');
    load(img, name);
    img.alt = 'equation';
    img.decoding = 'async';
    img.draggable = false;
    img.style.width = `${(w * EQ_SCALE).toFixed(3)}em`;
    img.style.aspectRatio = `${w} / ${h}`;
    img.style.verticalAlign = `${(v * EQ_SCALE).toFixed(3)}em`;
    return img;
  }

  function figure([name, w, h]) {
    const img = el('img', 'figimg');
    load(img, name);
    img.alt = 'figure from the question';
    img.decoding = 'async';
    img.draggable = false;
    img.style.width = `min(${(w * FIG_SCALE).toFixed(3)}em, 100%)`;
    img.style.aspectRatio = `${w} / ${h}`;
    return img;
  }

  function segments(host, segs) {
    let target = host; // an open <u> may span several segments
    segs.forEach((seg) => {
      if (typeof seg !== 'string') { target.append(equation(seg)); return; }
      seg.split(/([\u0001\u0002])/).forEach((part) => {
        if (part === U0) { target = el('u'); host.append(target); }
        else if (part === U1) target = host;
        else if (part) target.append(part);
      });
    });
    return host;
  }

  function table(b) {
    const t = el('table', 'rtab');
    if (b.caption) t.append(el('caption', null, b.caption));
    if (b.header) {
      const row = el('tr');
      b.header.forEach((h) => row.append(el('th', null, h)));
      const head = el('thead');
      head.append(row);
      t.append(head);
    }
    const body = el('tbody');
    (b.rows || []).forEach((r) => {
      const row = el('tr');
      r.forEach((cell) => row.append(el('td', null, cell)));
      body.append(row);
    });
    t.append(body);
    return t;
  }

  function block(b) {
    if (b.t === 'fig') {
      const f = el('figure');
      f.append(figure(b.c));
      return f;
    }
    if (b.t === 'table') return table(b);
    if (b.t === 'list') {
      const ul = el('ul');
      b.c.forEach((item) => ul.append(segments(el('li'), item)));
      return ul;
    }
    if (b.t === 'quote') {
      const q = el('div', 'quote');
      b.c.forEach((line) => q.append(segments(el('span', 'qline'), line)));
      return q;
    }
    const cls = b.t === 'center' ? 'center' : b.t === 'eq' ? 'center display' : null;
    return segments(el('p', cls), b.c);
  }

  function render(host, blocks) {
    host.replaceChildren(...blocks.map(block));
    host.classList.add('rich');
    return host;
  }

  /* Review lists and saved mistakes are built as HTML strings. Their text goes in with a plain
     fallback and a slot like <span data-rich="choice:2" data-qid="..">; this fills the slots. */
  function hydrate(root, lookup) {
    root.querySelectorAll('[data-rich]').forEach((slot) => {
      const rich = lookup(slot.dataset.qid);
      if (!rich) return;
      const [part, n] = slot.dataset.rich.split(':');
      const blocks = part === 'choice' ? (rich.choices || [])[Number(n)] : rich[part];
      if (blocks) render(slot, blocks);
    });
  }

  window.Rich = { render, hydrate };
})();
