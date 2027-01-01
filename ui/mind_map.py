"""
ui/mind_map.py — the page a mind map is shown on: a tree that opens and closes, zooms and is searched.

A map is kept as the page it was first drawn on (`paths.MINDMAP_DIR`), with its tree inside it:
`redrawn` takes the tree out and draws it in the colours in use, whichever version of the app made
the page. A node is {"name", "description", "page", "children"}. The first branches have a colour
each, which what hangs on them keeps, and a name with a figure in it ("7000 cycles", "80°C")
stands out. What is asked for in the card of a node is told over the console, as "mm:ask:<node>"
and "mm:page:<number, from 1>" (`pdf_preview.MindMapPage` hears it).
"""
from __future__ import annotations

import json
import re

from ui import themes

_TINTS = ("#1e6fd0", "#0d8a86", "#6d52cf", "#2d8c47", "#bb3f7c", "#566a80", "#8b5f8f")     # of the branches


def page(tree: dict) -> str:
    c = themes.now()
    inks = {name: getattr(c, name) for name in ("card", "ink", "ink2", "ink3", "line", "accent", "soft", "on_accent", "amber", "amber_bg")}
    for mark, value in (("INKS", "".join(f"--{name}:{colour};" for name, colour in inks.items())),
                        ("TINTS", json.dumps([themes.colour(tint) for tint in _TINTS])),
                        ("TREE", json.dumps(tree, ensure_ascii=False).replace("</", "<\\/"))):
        inks[mark] = value
    return re.sub(r"__(INKS|TINTS|TREE)__", lambda m: inks[m[1]], _PAGE)


def redrawn(kept: str) -> str:
    """The page of a map that was drawn before, in today's colours."""
    tree = re.search(r"^const RAW=(.*);$", kept, re.M)
    return page(json.loads(tree[1])) if tree else kept


_PAGE = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
:root { __INKS__ }
* { box-sizing: border-box; font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; }
html, body { margin: 0; height: 100%; overflow: hidden; background: var(--card); color: var(--ink); font-size: 13px; }
svg { width: 100%; height: 100%; display: block; cursor: grab; }
svg.held { cursor: grabbing; }
path { fill: none; stroke: var(--t); stroke-width: 1.6; opacity: .45; }
g.node { cursor: pointer; }
g.node text { dominant-baseline: central; fill: var(--ink); font-size: 13px; }
g.node rect { fill: var(--card); stroke: color-mix(in srgb, var(--t) 45%, var(--card)); stroke-width: 1.2; }
g.node:hover rect { stroke: var(--t); stroke-width: 2; }
g.first rect { fill: color-mix(in srgb, var(--t) 13%, var(--card)); }
g.first text { font-weight: 600; }
g.figure rect { fill: var(--amber_bg); stroke: color-mix(in srgb, var(--amber) 45%, var(--card)); }
g.root rect { fill: var(--accent); stroke: none; }
g.root text { fill: var(--on_accent); font-size: 15px; font-weight: 600; }
g.hit rect { stroke: var(--accent); stroke-width: 3; }
g.node circle { fill: var(--t); }
g.node .more { fill: var(--card); font-size: 10.5px; font-weight: 600; text-anchor: middle; }
#bar { position: fixed; top: 10px; left: 50%; transform: translateX(-50%); display: flex; align-items: center; gap: 6px;
  padding: 6px; border-radius: 12px; border: 1px solid var(--line); background: var(--card); white-space: nowrap; }
input, button { height: 28px; border-radius: 8px; border: 1px solid var(--line); background: var(--card); color: var(--ink); font-size: 12.5px; }
input { width: 150px; padding: 0 10px; outline: none; }
input:focus { border-color: var(--accent); }
input::placeholder { color: var(--ink3); }
button { padding: 0 10px; cursor: pointer; }
button:hover { background: var(--soft); }
#found { color: var(--ink3); font-size: 12px; }
#found:empty { display: none; }
#card { position: fixed; display: none; width: 300px; padding: 12px 14px; border-radius: 12px; border: 1px solid var(--line);
  background: var(--card); box-shadow: 0 6px 24px rgba(20, 30, 70, .18); line-height: 1.5; }
#card b { display: block; margin-bottom: 4px; }
#card p { margin: 0 0 8px; color: var(--ink2); max-height: 40vh; overflow: auto; }
#card a { color: var(--accent); cursor: pointer; margin-right: 14px; }
</style></head><body>
<svg><g id="map"></g></svg>
<div id="bar"><input id="words" placeholder="Find in the map"><span id="found"></span>
<button id="fit">Fit</button><button id="all">Open all</button><button id="two">Two levels</button><button id="one">Close all</button></div>
<div id="card"></div>
<script>
const RAW=__TREE__;
const TINTS = __TINTS__, GAP = 9, STEP = 46, WIDE = 260, LINE = 18;
const FIGURE = /\d[\d,.]* *(°[CF]?|%|bar|psi|[kM]?Pa|rpm|kg|t\/h|m3\/h|m\/s|mm|[kM]?(W|Wh|V|VA|A|J)|Hz|p\.u\.|cycles?|m?s|min|h|hrs?|hours?|minutes?|giờ|phút|giây)(?![\p{L}\d])/iu;
const at = id => document.getElementById(id), svg = document.querySelector('svg'), map = at('map'), card = at('card');
const pen = document.createElement('canvas').getContext('2d');
const nodes = [];
let view = {x: 0, y: 0, size: 1}, moved = false;

const safe = text => String(text).replace(/[&<>"]/g, sign => `&#${sign.charCodeAt(0)};`);

/* The lines a name is written in, and how wide they are. */
function written(name, level) {
  pen.font = (level < 2 ? '600 ' : '') + (level ? 13 : 15) + 'px "Segoe UI"';
  const lines = [''];
  for (const word of name.split(/\s+/)) {
    const longer = (lines[lines.length - 1] + ' ' + word).trim();
    if (lines[lines.length - 1] && pen.measureText(longer).width > WIDE) lines.push(word); else lines[lines.length - 1] = longer;
  }
  if (lines.length > 4) lines.splice(3, lines.length, lines[3] + ' …');
  return [lines, Math.max(...lines.map(line => pen.measureText(line).width))];
}

function prepare(raw, parent, tint) {
  const node = {name: String(raw.name || ''), more: String(raw.description || raw.detail || raw.content || ''), page: Number(raw.page) || 0,
                parent, tint, level: parent ? parent.level + 1 : 0};
  nodes.push(node);
  const [lines, wide] = written(node.name, node.level);
  node.lines = lines; node.w = Math.max(56, wide + 28); node.h = lines.length * LINE + (node.level ? 12 : 20);
  node.children = (raw.children || []).map((child, i) => prepare(child, node, node.level ? tint : TINTS[i % TINTS.length]));
  return node;
}
const root = prepare(RAW, null, TINTS[0]);

/* Where everything stands: a node beside the middle of what hangs on it. */
const shown = node => node.closed ? [] : node.children;
const tall = node => Math.max(node.h + GAP, shown(node).reduce((sum, child) => sum + tall(child), 0));
function place(node, x, top) {
  const room = tall(node);
  node.x = x; node.y = top + room / 2;
  let y = top + (room - shown(node).reduce((sum, child) => sum + tall(child), 0)) / 2;
  for (const child of shown(node)) { place(child, x + node.w + STEP, y); y += tall(child); }
}
const seen = node => [node, ...shown(node).flatMap(seen)];

function draw() {
  place(root, 0, 0);
  const all = seen(root), words = at('words').value.trim().toLowerCase();
  map.innerHTML = all.filter(node => node.parent).map(node => {
    const from = node.parent.x + node.parent.w, half = (from + node.x) / 2;
    return `<path style="--t:${node.tint}" d="M${from},${node.parent.y} C${half},${node.parent.y} ${half},${node.y} ${node.x},${node.y}"/>`;
  }).join('') + all.map(node => {
    const kind = ['node', ['root', 'first'][node.level] || '', node.level && FIGURE.test(node.name) ? 'figure' : '', hit(node, words) ? 'hit' : ''].join(' ');
    const top = node.y - (node.lines.length - 1) * LINE / 2, right = node.x + node.w;
    return `<g class="${kind}" style="--t:${node.tint}" data-node="${nodes.indexOf(node)}">
      <rect x="${node.x}" y="${node.y - node.h / 2}" width="${node.w}" height="${node.h}" rx="${node.level ? 9 : 12}"/>`
      + node.lines.map((line, i) => `<text x="${node.x + 14}" y="${top + i * LINE}">${safe(line)}</text>`).join('')
      + (node.closed && node.children.length ? `<circle cx="${right}" cy="${node.y}" r="9"/><text class="more" x="${right}" y="${node.y}">${node.children.length}</text>` : '')
      + '</g>';
  }).join('');
}

/* Zooming and moving. */
function look() { map.setAttribute('transform', `translate(${view.x},${view.y}) scale(${view.size})`); }
function whole() {
  const all = seen(root), wide = Math.max(...all.map(node => node.x + node.w + 10)), high = tall(root), bar = 58;
  return {wide, high, bar, size: Math.min((svg.clientWidth - 40) / wide, (svg.clientHeight - bar - 20) / high, 1.4)};
}
function fit() {
  const {wide, high, bar, size} = whole();
  view = {size, x: (svg.clientWidth - wide * size) / 2, y: bar + (svg.clientHeight - bar - high * size) / 2};
  moved = false; look();
}
function open(levels) { for (const node of nodes) node.closed = node.level >= levels; draw(); fit(); }
svg.addEventListener('wheel', event => {
  event.preventDefault(); moved = true;
  const size = Math.min(5, Math.max(.08, view.size * (event.deltaY < 0 ? 1.12 : .89))), by = size / view.size;
  view = {size, x: event.clientX - (event.clientX - view.x) * by, y: event.clientY - (event.clientY - view.y) * by};
  look();
}, {passive: false});
let hand = null;
svg.addEventListener('mousedown', event => {
  card.style.display = 'none';
  if (!event.target.closest('g.node')) { hand = {x: event.clientX - view.x, y: event.clientY - view.y}; svg.classList.add('held'); }
});
addEventListener('mousemove', event => { if (hand) { view.x = event.clientX - hand.x; view.y = event.clientY - hand.y; moved = true; look(); } });
addEventListener('mouseup', () => { hand = null; svg.classList.remove('held'); });
addEventListener('resize', () => moved || fit());

/* A node: a click opens or closes what hangs on it, and tells more of it; so does the right button, without opening it. */
function tell(node, event) {
  card.innerHTML = `<b>${safe(node.name)}</b>` + (node.more ? `<p>${safe(node.more)}</p>` : '')
    + (node.page ? `<a data-say="page:${node.page}">Page ${node.page}</a>` : '') + `<a data-say="ask:${safe(node.name)}">Ask NotebookLM about it</a>`;
  card.style.display = 'block';
  const left = event.clientX + 16 + card.offsetWidth > innerWidth ? event.clientX - 16 - card.offsetWidth : event.clientX + 16;
  card.style.left = Math.max(8, left) + 'px';
  card.style.top = Math.max(8, Math.min(event.clientY - 16, innerHeight - card.offsetHeight - 8)) + 'px';
}
const clicked = event => { const group = event.target.closest('g.node'); return group && nodes[group.dataset.node]; };
svg.addEventListener('click', event => {
  const node = clicked(event);
  if (!node) return;
  tell(node, event);
  if (node.children.length) { node.closed = !node.closed; draw(); }
});
document.addEventListener('contextmenu', event => { event.preventDefault(); const node = clicked(event); if (node) tell(node, event); });
card.addEventListener('click', event => { if (event.target.dataset.say) console.log('mm:' + event.target.dataset.say); });

/* Finding. */
function hit(node, words) { return Boolean(words) && (node.name + '\n' + node.more).toLowerCase().includes(words); }
at('words').addEventListener('input', () => {
  const words = at('words').value.trim().toLowerCase(), hits = nodes.filter(node => hit(node, words));
  for (let node of hits) while (node = node.parent) node.closed = false;
  at('found').textContent = words ? hits.length + ' found' : '';
  draw(); moved || fit();
});
addEventListener('keydown', event => {
  if (event.key === 'Escape') { card.style.display = 'none'; at('words').value = ''; at('words').dispatchEvent(new Event('input')); }
});
at('fit').onclick = fit; at('all').onclick = () => open(99); at('two').onclick = () => open(2); at('one').onclick = () => open(1);

/* As many levels at first as can still be read. */
function begin() { let levels = 3; do open(levels); while (whole().size < .62 && --levels); }
begin();
</script></body></html>"""
