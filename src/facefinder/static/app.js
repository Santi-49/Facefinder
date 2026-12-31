// Handles clicks on a grid of photos or faces. Hundreds of tiles share this one
// listener, which tells Python either what to open or what is selected.
function tileClick(event, emit) {
  const tile = event.target.closest('[data-id]');
  if (!tile) return;
  const root = tile.closest('.tiles');
  if (event.shiftKey) root.querySelectorAll('[data-cells]').forEach(draw);
  const tiles = [...root.querySelectorAll('[data-id]')];
  const selecting = root.dataset.select === 'always' || root.querySelector('.on')
    || event.ctrlKey || event.metaKey;
  if (event.target.closest('[data-open]') || !(selecting || event.target.closest('[data-check]'))) {
    emit({ open: Number(tile.dataset.id) });
    return;
  }
  const on = !tile.classList.contains('on');
  const last = tiles.indexOf(root.lastTile);
  const here = tiles.indexOf(tile);
  const range = event.shiftKey && last >= 0
    ? tiles.slice(Math.min(last, here), Math.max(last, here) + 1) : [tile];
  range.forEach((t) => { t.classList.toggle('on', on); t.setAttribute('aria-pressed', on); });
  root.lastTile = tile;
  root.classList.toggle('selecting', Boolean(root.querySelector('.on')));
  emit({ selected: tiles.filter((t) => t.classList.contains('on')).map((t) => Number(t.dataset.id)) });
}

function clearTiles() {
  document.querySelectorAll('.tiles .on').forEach((t) => {
    t.classList.remove('on');
    t.setAttribute('aria-pressed', false);
  });
  document.querySelectorAll('.tiles').forEach((t) => t.classList.remove('selecting'));
}

// Take out the photos that are not of this page any more
function dropTiles(ids) {
  document.querySelectorAll('.photos [data-cells]').forEach(draw);
  ids.forEach((id) => document.querySelectorAll(`.photos [data-id="${id}"]`).forEach((tile) => {
    const section = tile.closest('section');
    tile.remove();
    const left = section.querySelectorAll('[data-id]').length;
    if (left) section.style.setProperty('--count', left);
    else section.remove();
  }));
}

// A key does something with the photos chosen or, without any, with the one pointed at: see tiles
document.addEventListener('keydown', (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
  if (event.target.closest?.('input, textarea') || document.querySelector('.q-dialog')) return;
  const root = document.querySelector('.tiles.photos');
  const chosen = root ? [...root.querySelectorAll('.tile.on')] : [];
  const tiles = chosen.length ? chosen : [root?.querySelector('.tile:hover, .tile:focus-visible')];
  if (!tiles[0]) return;
  const detail = tiles.map((tile) => Number(tile.dataset.id));
  root.dispatchEvent(new CustomEvent(`key-${event.key.toLowerCase()}`, { detail }));
});

// Choosing years: press on one, or drag across several
let firstYear = null;
const yearOf = (event) => {
  const bar = document.elementFromPoint(event.clientX, event.clientY)?.closest('[data-year]');
  return bar ? Number(bar.dataset.year) : null;
};
const paintYears = (a, b) => document.querySelectorAll('[data-year]').forEach((bar) => {
  const year = Number(bar.dataset.year);
  bar.classList.toggle('in', year >= Math.min(a, b) && year <= Math.max(a, b));
});
const sendYears = (a, b) => document.querySelector('.years')?.dispatchEvent(
  new CustomEvent('years', { detail: [Math.min(a, b), Math.max(a, b)], bubbles: true }));

document.addEventListener('pointerdown', (event) => {
  if (!event.target.closest('.years')) return;
  firstYear = yearOf(event);
  if (firstYear !== null) paintYears(firstYear, firstYear);
});
document.addEventListener('pointermove', (event) => {
  const year = firstYear === null ? null : yearOf(event);
  if (year !== null) paintYears(firstYear, year);
});
document.addEventListener('pointerup', (event) => {
  if (firstYear !== null) sendYears(firstYear, yearOf(event) ?? firstYear);
  firstYear = null;
});
document.addEventListener('keydown', (event) => {
  const bar = event.target.closest?.('[data-year]');
  if (bar && (event.key === 'Enter' || event.key === ' ')) {
    event.preventDefault();
    sendYears(Number(bar.dataset.year), Number(bar.dataset.year));
  }
});

// Pointing at a face in the photo lights up its portrait, and the other way round
document.addEventListener('pointerover', (event) => {
  const face = event.target.closest?.('[data-face]')?.dataset.face;
  document.querySelectorAll('[data-face]').forEach(
    (item) => item.classList.toggle('lit', item.dataset.face === face));
});

// The mark of a folder changes at once, as with many photos it takes a while to count them again
function turnTick(tick) {
  const used = tick.getAttribute('aria-checked') !== 'true';
  tick.setAttribute('aria-checked', used);
  tick.closest('.branch').classList.toggle('out', !used);
  return used;
}

// The file picker only opens from a click handled here
function pickFile(id) {
  getElement(id).$refs.qRef.pickFiles();
}

// A picture that a slow disk has not given yet is asked for again, without stopping the page
document.addEventListener("error", ({ target }) => {
  if (target.tagName !== "IMG" || !target.src.includes("/media/")) return;
  const tries = Number(target.dataset.tries || 0) + 1;
  target.dataset.tries = tries;
  if (target.closest('.far')) { target.classList.add('lost'); return; }  // it comes when that computer is on
  target.classList.add(tries > 6 ? "lost" : "waiting");
  if (tries > 6) return;
  const source = target.src.split("?")[0];
  setTimeout(() => { if (target.isConnected) target.src = `${source}?${tries}`; }, 1500 * tries);
}, true);
document.addEventListener("load", ({ target }) => target.classList?.remove("waiting"), true);

// The sets of places without any that is connected: see reach.py
const closed = new Set();
const cloudOf = (places) => (closed.has(places)
  ? ['cloud-off', 'No está en este ordenador, y ahora no se puede abrir'] : ['cloud', 'No está en este ordenador, pero se puede abrir']);

window.closePlaces = (some) => {
  closed.clear();
  some.forEach((one) => closed.add(String(one)));
  document.querySelectorAll('.tile[data-places]').forEach((tile) => {
    const [image, text] = cloudOf(tile.dataset.places);
    tile.classList.toggle('far', image === 'cloud-off');
    tile.querySelector('.cloud title').textContent = text;
    tile.querySelector('.cloud').setAttribute('aria-label', text);
    tile.querySelector('.cloud use').setAttribute('href', `/static/icons.svg#${image}`);
    const lost = tile.querySelector('img.lost');
    if (lost && image === 'cloud') { lost.classList.remove('lost'); lost.src = `${lost.src.split('?')[0]}?${Date.now()}`; }
  });
};

// A photo or a video, from the little that is sent of each one: see photo_tile
function tile(text) {
  const [, off, places, id, copies, length] = text.match(/^(-?)(?:c(\d+)_)?(\d+)(?:x(\d+))?(?:v(.+))?$/);
  const cloud = places && cloudOf(places);
  return `<button class="tile${copies ? ' pile' : ''}${off ? ' off' : ''}${cloud && cloud[0] === 'cloud-off' ? ' far' : ''}" data-id="${id}"${places ? ` data-places="${places}"` : ''} aria-label="${length ? 'Vídeo' : 'Foto'}">
    <img src="/media/thumb/${id}" loading="lazy" alt="">${cloud ? `<svg class="icon cloud" role="img" aria-label="${cloud[1]}"><title>${cloud[1]}</title><use href="/static/icons.svg#${cloud[0]}"></use></svg>` : ''}${length ? `<span class="length">${length}</span>` : ''}
    ${copies ? `<span class="copies" title="${copies} casi iguales">${copies}</span>` : ''}<span class="check" data-check></span></button>`;
}

// The photos that are not shown on the television have a small mark
function markOff(ids, off) {
  document.querySelectorAll('.photos [data-cells]').forEach(draw);
  ids.forEach((id) => document.querySelectorAll(`.photos [data-id="${id}"]`)
    .forEach((tile) => tile.classList.toggle('off', off)));
}

// Someone can be in thousands of photos: each year is drawn when it is about to be seen
function draw(grid) {
  nearby.unobserve(grid);
  const cells = grid.dataset.cells;
  grid.innerHTML = cells.startsWith('<') ? cells : cells.split(' ').map(tile).join('');
  grid.removeAttribute('data-cells');
}

const nearby = new IntersectionObserver((entries) => {
  entries.filter((entry) => entry.isIntersecting).forEach((entry) => draw(entry.target));
}, { rootMargin: '1200px' });

new MutationObserver(() => {
  document.querySelectorAll('[data-cells]').forEach((grid) => nearby.observe(grid));
}).observe(document, { childList: true, subtree: true });

// While a name is being written, only who has it is left, whatever the capitals or accents
const plain = (text) => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();

document.addEventListener('input', ({ target }) => {
  if (!target.matches('.finder input, [data-filter]')) return;
  const text = plain(target.value);
  const faces = [...document.querySelectorAll('.strip .who, .known button')];
  const found = faces.filter((face) => plain(face.querySelector('b').textContent).includes(text));
  // With no one, it is about something else: 'nieve'
  faces.forEach((face) => { face.hidden = found.length > 0 && !found.includes(face); });
  document.querySelectorAll('.folds').forEach((folds) => {
    const looking = Boolean(text) && found.length > 0;
    folds.classList.toggle('looking', looking);  // the groups open to show who has been found
    folds.classList.toggle('nobody', !found.length && target.matches('[data-filter]'));
    folds.querySelectorAll('section').forEach((section) => {
      section.hidden = looking && !section.querySelector('.who:not([hidden]), .known button:not([hidden])');
    });
  });
});

// Going back leaves the page before at the height where it was
const kept = (name) => JSON.parse(sessionStorage.getItem(name) || 'null');
const keep = (name, value) => sessionStorage.setItem(name, JSON.stringify(value));
const address = () => location.pathname + location.search;

function arrive() {
  const left = kept('left');
  const how = kept('how') || performance.getEntriesByType('navigation')[0]?.type;
  let trail = kept('trail') || [];
  let height = 0;
  keep('how', null);
  if (how === 'tab') trail = [];
  else if (how === 'back' || how === 'back_forward') {
    const at = trail.findLastIndex((page) => page.url === address());
    if (at >= 0) {
      height = trail[at].height;
      trail = trail.slice(0, at);
    }
  } else if (left && left.url === address()) height = left.height;
  // A person who was joined to another leaves nothing to go back to
  else if (left && !(left.url.startsWith('/persona/') && location.pathname.startsWith('/persona/'))) trail.push(left);
  keep('trail', trail);
  document.documentElement.classList.toggle('can-go-back', trail.length > 0);
  if (height) scrollBackTo(height);
}

// The page grows while it is drawn, so it is tried until it fits or the user moves
function scrollBackTo(height) {
  history.scrollRestoration = 'manual';
  const until = Date.now() + 5000;
  let moved = false;
  ['wheel', 'pointerdown', 'keydown'].forEach((name) => addEventListener(name, () => { moved = true; }, { once: true }));
  const timer = setInterval(() => {
    if (moved || Date.now() > until) return clearInterval(timer);
    if (Math.abs(scrollY - height) > 2) scrollTo(0, height);
  }, 60);
}

// Each page until it comes: what is always the same is already written, and what is not known, like
// the photos and the numbers, is only a shape in its place
const bone = (width, height, round = 10) => `<i style="width:${typeof width === 'number' ? `${width}px` : width};height:${height}px;border-radius:${round}px"></i>`;
const times = (many, what) => Array(many).fill(what).join('');
const bones = (...parts) => `<div class="bone-row">${parts.join('')}</div>`;
const heading = (text, size = 1) => `<h${size}>${text}</h${size}>`;
const push = (text, kind = '') => `<button class="btn ${kind}"><span class="label">${text}</span></button>`;
const either = (...texts) => `<div class="switch">${texts.map((text, i) => `<button aria-pressed="${!i}">${text}</button>`).join('')}</div>`;
const finder = (text) => `<div class="finder"><svg class="icon" aria-hidden="true"><use href="/static/icons.svg#search"></use></svg><input class="field" placeholder="${text}"></div>`;
const END = '<u></u>', ROUND = bone(48, 48, 24);
const GROUPS = bones(bone(190, 56, 28), bone(170, 56, 28), bone(184, 56, 28));
const PHOTOS = `<div class="bone-grid">${times(18, bone('100%', 184, 6))}</div>`;
const line = (...end) => `<div class="bone-line"><span>${bone(230, 18)}${bone(120, 14)}</span>${END}${end.join('')}</div>`;
const OUTLINES = {
  '/': () => finder('Busca: nieve, Nochebuena 2023, un nombre…') + bones(heading('¿A quién buscas?')) + GROUPS
    + bones(either('Con personas', 'Todas'), END, bone(205, 42, 21), ROUND) + PHOTOS,
  '/personas': () => finder('Busca a alguien') + bones(heading('Personas'), END, ROUND) + GROUPS + bones(bone(240, 22))
    + `<div class="bone-cards">${times(9, `<span>${bones(times(4, bone(66, 66, 33)))}${bone('100%', 40)}${bone(90, 14)}</span>`)}</div>`,
  '/viajes': () => finder('Busca: nieve, Roma, 2019, un nombre…') + bones(heading('Viajes'), either('Por años', 'Los más importantes'), END, push('Crear un viaje'))
    + bones(push('Quién fue'), bone(72, 40, 20), bone(68, 40, 20))
    + `<div class="bone-cards trips">${times(8, `<span>${bone('100%', 200, 16)}${bone('80%', 18)}${bone('55%', 14)}</span>`)}</div>`,
  '/mapa': () => `${finder('Ir a un lugar')}<div class="atlas"><div class="map"></div><section>${heading('Mapa')}${bones(heading('En esta zona', 2), bone(60, 16))}${PHOTOS}</section></div>`,
  '/salvapantallas': () => `<div class="bone-saver"><span>${bone('100%', 440, 20)}${bones(bone(220, 22), END, bone(150, 48))}</span>
    <span>${heading('A continuación', 2)}${times(6, bones(bone(104, 58), bone(120, 16)))}</span></div>
    ${bones(bone('100%', 80, 20))}${heading('Ajustes')}<div class="work">${times(4, line(bone(110, 40)))}</div>`,
  '/dispositivos': () => `<div class="work">${heading('Dispositivos')}<p class="mute lead">Los ordenadores, discos y teles de casa. Tus fotos pueden estar en varios.</p>${
    [['Este ordenador', 'Añadir carpeta'], ['Otros ordenadores', 'Añadir ordenador'], ['Discos', 'Añadir disco'], ['Teles', 'Añadir tele']].map(([name, add]) =>
      `<section class="devices"><div class="top-row">${heading(name, 2)}${push(add)}</div><div class="card"><div class="place">${line(ROUND)}</div></div></section>`).join('')}</div>`,
  '/ajustes': () => `<div class="work">${heading('Ajustes')}<h2 class="gap">Nombre de este ordenador</h2><p class="mute">Así lo ven los otros ordenadores de casa.</p>
    ${bones(bone(340, 41))}${times(2, bones(bone(180, 22)) + bones(bone(340, 41)))}</div>`,
};

const clear = () => document.querySelectorAll('.bones').forEach((one) => one.remove());

function outline(where) {
  const page = document.querySelector('.page'), shape = OUTLINES[where];
  clear();  // that of another page that has not come yet
  if (!page) return;
  page.classList.toggle('going', Boolean(shape));
  if (shape) page.insertAdjacentHTML('beforeend', `<div class="bones" role="status" aria-label="Cargando" inert>${shape()}</div>`);
}

addEventListener('pagehide', () => keep('left', { url: address(), height: scrollY }));
document.addEventListener('click', (event) => {
  const { target } = event;
  const tab = target.closest?.('.rail nav a');
  if (tab) keep('how', 'tab');
  if (tab && !event.ctrlKey && !event.shiftKey && !event.metaKey) {  // it answers at once, whatever the page takes
    document.querySelectorAll('.rail .here').forEach((one) => one.classList.remove('here'));
    tab.classList.add('here');
    outline(new URL(tab.href).pathname);
    scrollTo(0, 0);
  }
  if (target.closest?.('.top .back')) {
    keep('how', 'back');
    location.href = kept('trail').at(-1).url;
  }
});
arrive();
if (!sessionStorage.getItem('drawn')) requestAnimationFrame(() => { sessionStorage.setItem('drawn', 1); fetch('/drawn', { method: 'POST' }).catch(() => {}); });
document.querySelectorAll('.q-loading-bar').forEach((bar) => bar.setAttribute('aria-label', 'Cargando'));
addEventListener('pageshow', () => { document.querySelector('.page')?.classList.remove('going'); clear(); });

// So that it only updates by itself while nobody is using it
let toldAt = 0;
['pointerdown', 'pointermove', 'keydown', 'wheel'].forEach((kind) => document.addEventListener(kind, () => {
  if (Date.now() - toldAt < 30000) return;
  toldAt = Date.now();
  fetch('/used', { method: 'POST' }).catch(() => {});
}, { passive: true }));

// What only the page knows, for the log
let troubles = 0;
const trouble = (text) => { if (troubles++ < 5) fetch('/trouble', { method: 'POST', body: `${location.pathname}: ${text}` }).catch(() => {}); };
addEventListener('error', (event) => { if (event.message) trouble(`${event.message} (${event.filename}:${event.lineno})\n${event.error?.stack || ''}`); });
addEventListener('unhandledrejection', (event) => trouble(event.reason?.stack || event.reason));

// What the television shows, in the bar at the left of any page, to go on or stop it from there
{
  const small = (action, name, text) => `<button class="btn only" data-tele="${action}" title="${text}" aria-label="${text}"><svg class="icon" aria-hidden="true"><use href="/static/icons.svg#${name}"></use></svg></button>`;
  let drawn = '', paused = false;
  const draw = (state) => {
    const box = document.querySelector('.playing');
    if (!box) return;
    const photo = state?.on && state.watching && state.current?.photos[0];
    box.hidden = !photo || location.pathname === '/salvapantallas';
    if (box.hidden) return;
    paused = state.paused;
    const name = document.createElement('i');
    name.textContent = photo.trip || photo.place || photo.date || 'Sin fecha';
    const now = `<a href="/salvapantallas" tabindex="-1" aria-hidden="true"><img src="/media/thumb/${photo.id}" alt=""></a>
      <div><a href="/salvapantallas"><small class="${paused ? 'still' : ''}">${paused ? 'En pausa' : 'En la tele'}</small><b>${name.innerHTML}</b></a>
      ${small('pause', paused ? 'play' : 'pause', paused ? 'Seguir' : 'Pausar')}${small('next', 'next', 'Siguiente')}</div>`;
    if (now !== drawn) box.innerHTML = drawn = now;
  };
  const ask = async () => {
    if (!document.hidden && document.querySelector('.playing')) {
      await fetch('/saver/state').then((answer) => (answer.ok ? answer.json() : null)).then(draw).catch(() => {});
    }
    setTimeout(ask, 4000);
  };
  addEventListener('DOMContentLoaded', () => setTimeout(ask, 300));
  document.addEventListener('click', ({ target }) => {
    const action = target.closest?.('[data-tele]')?.dataset.tele;
    if (!action) return;
    fetch(`/saver/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value: action === 'pause' ? !paused : null }) })
      .then((answer) => answer.json()).then(draw).catch(() => {});
  });
}

// The pictures that another computer of the house gives take longer. It is only said while they are
// awaited, as the next time they are already here
let awaited = 0;
setInterval(() => {
  if (!document.documentElement.dataset.house || document.hidden) return;
  const late = [...document.querySelectorAll('.page img[src*="/media/"]')].filter((one) => {
    if (one.complete || one.closest('.far')) return false;
    const at = one.getBoundingClientRect();
    if (!at.width || at.top > innerHeight || at.bottom < 0) return false;
    return one.src.includes('/media/face/') || one.closest('.tile')?.querySelector('.cloud');
  }).length;
  awaited = late > 2 ? awaited + 1 : 0;
  const said = document.querySelector('.slow-ones');
  if (awaited >= 3 && !said) {
    document.body.insertAdjacentHTML('beforeend', '<div class="slow-ones" role="status"><svg class="icon" aria-hidden="true"><use href="/static/icons.svg#cloud"></use></svg>Vienen de otro ordenador y tardan un poco más. La próxima vez salen antes.</div>');
  } else if (!late) said?.remove();
}, 700);

// When the first photos are there, which is when it is open for whoever waits
if (!sessionStorage.getItem('seen')) {
  const end = Date.now() + 120000;
  const look = setInterval(() => {
    const inside = [...document.querySelectorAll('.page img')].filter((one) => {
      const at = one.getBoundingClientRect();
      return at.width > 30 && at.top < innerHeight && at.bottom > 0;
    });
    if (Date.now() > end) clearInterval(look);
    if (!inside.length || document.querySelector('.bones') || !inside.every((one) => one.complete)) return;
    clearInterval(look);
    sessionStorage.setItem('seen', 1);
    fetch('/seen', { method: 'POST' }).catch(() => {});
  }, 100);
}

// The buttons of the bar of the window
document.addEventListener('click', (event) => {
  const button = event.target.closest?.('[data-window]');
  if (button) fetch('/window/' + button.dataset.window, { method: 'POST' });
});

// What the marks with an i explain: while they are pointed at, with the keyboard or when touched
{
  let tip = null;
  let shown = null;
  const hide = () => { tip?.remove(); tip = shown = null; };
  const show = (mark) => {
    if (mark === shown) return;
    hide();
    shown = mark;
    tip = document.createElement('div');
    tip.className = 'hint';
    tip.setAttribute('role', 'tooltip');
    tip.textContent = mark.dataset.tip;
    (mark.closest('dialog, .q-dialog') || document.body).append(tip);
    const [at, size, room] = [mark.getBoundingClientRect(), tip.getBoundingClientRect(), 12];
    const left = at.left + at.width / 2 - size.width / 2;
    tip.style.left = Math.max(room, Math.min(left, innerWidth - size.width - room)) + 'px';
    const under = at.bottom + 8;
    const above = under + size.height > innerHeight - room;
    tip.style.top = (above ? at.top - size.height - 8 : under) + 'px';
  };
  const mark = (event) => event.target.closest?.('.info, a[data-tip]');
  // What goes on in the corner is drawn again as it advances
  setInterval(() => {
    if (!shown || shown.isConnected) return;
    const same = document.querySelector(`a[data-tip][href="${shown.getAttribute('href')}"]`);
    if (same) show(same); else hide();
  }, 300);
  document.addEventListener('pointerover', (e) => { if (mark(e)) show(mark(e)); else if (e.pointerType === 'mouse') hide(); });
  document.addEventListener('focusin', (e) => { if (mark(e)) show(mark(e)); else hide(); });
  // Inside a line that unfolds, touching it unfolds it, and it is explained there
  document.addEventListener('click', (e) => { if (mark(e)?.matches('.info') && !e.target.closest('.line > button')) { e.preventDefault(); show(mark(e)); } else hide(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hide(); });
  addEventListener('scroll', hide, true);
}
