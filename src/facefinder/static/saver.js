// The controls of the screensaver: the same in the program and in the phones.
(() => {
  const root = document.getElementById('saver');
  const VERSION = Date.now();
  if (!root) return;
  const home = root.hasAttribute('data-home');  // in the computer that has the photos
  const media = home ? '/media' : 'media';
  const api = home ? '/saver' : 'saver';
  const DURATIONS = [[0, 'Auto'], [15, '15 s'], [30, '30 s'], [60, '1 min'], [120, '2 min'], [300, '5 min']];
  const EVERY = [[-1, 'No'], [10, '10 min'], [30, '30 min'], [60, '1 h'], [120, '2 h']];
  const MEMORY = [[1, '1 día'], [7, '1 semana'], [30, '1 mes'], [365, '1 año'], [0, 'Siempre']];
  const VOLUMES = [[-1, 'No'], [0, 'Sin sonido'], [20, 'Bajo'], [50, 'Medio'], [100, 'Alto']];
  const ORDER = [[true, 'Poco a poco'], [false, 'Mezclado']];
  const WHAT = [['people', 'Solo personas'], ['places', 'Con paisajes'], ['all', 'Todo']];
  const WHAT_GUESTS = WHAT.slice(0, 2);
  const TAKE = [[false, 'Solo las guardadas'], [true, 'Todas las suyas']];
  const SCREENS = [[false, 'Solo ver'], [true, 'Ver y controlar']];
  const WORDS = [['place', 'Lugar'], ['date', 'Fecha'], ['clock', 'Hora']];
  const MORE = { pairs: 'pairs_every', birthdays: 'birthdays_every', videos: 'volume' };
  const FEW = 9;  // faces at first
  const CHOSEN = 8;  // those seen without opening their group
  const ARROW = '<svg viewBox="0 0 20 20" width="16" height="16" aria-hidden="true"><path d="M5 8l5 5 5-5" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  const icon = (name) => `<svg class="icon" aria-hidden="true"><use href="${home ? '/static' : 'static'}/icons.svg#${name}"></use></svg>`;
  const round = (action, name, text, more = '', kind = '') => `<button class="btn only ${kind}" data-do="${action}" title="${text}" aria-label="${text}" ${more}>${icon(name)}</button>`;
  const CROSS = '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true"><path d="M4 4l12 12M16 4L4 16" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>';
  let state = null, emptied = [],  drawn = {}, undo, said = '', tv = null, pinned = '', unfolded = '', open = '', wanted = '', usual = '', unwelcome = '', sought = '', tag = '', plan = null, screens = '', copied = false, coded = false, unrolled = [], casting = '', journeys = null;
  // The television, before there is any photo to show
  const DRAWN = `<svg class="saver-drawn" viewBox="0 0 480 300" aria-hidden="true"><rect x="4" y="4" width="472" height="266" rx="12" fill="#101412"/><rect x="14" y="14" width="452" height="246" fill="#bfe0ea"/>
    <circle cx="360" cy="78" r="24" fill="#f7e3a1"/><path d="M14 180l110-86 74 58 92-72 176 116v64H14z" fill="#5e8f7b"/><path d="M14 214q120-44 226-8t226-14v68H14z" fill="#e6cf9c"/>
    <circle cx="196" cy="180" r="15" fill="#f1c9a5"/><path d="M170 260v-34a26 26 0 0 1 52 0v34z" fill="#c2513d"/><circle cx="252" cy="188" r="13" fill="#d9a27c"/><path d="M230 260v-30a22 22 0 0 1 44 0v30z" fill="#1f66c1"/><path d="M170 292h140" stroke="#7c8a82" stroke-width="6" stroke-linecap="round"/></svg>`;
  const START = [[5, '5 min'], [10, '10 min'], [15, '15 min'], [30, '30 min']];
  const OFF = [[60, '1 h'], [120, '2 h'], [240, '4 h'], [480, '8 h'], [0, 'Nunca']];

  const safe = (text) => String(text).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
  const $ = (name) => root.querySelector(`[data-part="${name}"]`);

  // What is changed here goes before what the computer says until it has it: it takes a while to
  // answer, and it would take out what was chosen meanwhile
  let changes = {}, sending = {}, settled = 0;
  function take(answer, began) {
    if (began < settled) return;  // it was told before the last change
    state = { ...answer, ...sending, ...changes };
  }

  // All that is changed while the computer answers goes together afterwards
  async function change(values) {
    Object.assign(changes, values);
    Object.assign(state, values);
    draw();
    if (Object.keys(sending).length) return;
    while (Object.keys(changes).length) {
      [sending, changes] = [changes, {}];
      const { family, ...others } = sending;
      if (Object.keys(others).length) await call('change', others, !family);
      if (family) await call('family', family, true);
    }
  }

  async function call(action, value, last) {
    const began = performance.now();
    try {
      const answer = await fetch(`${api}/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value }),
      });
      const told = answer.ok && await answer.json();
      if (last) sending = {};
      if (told) { take(told, began); settled = performance.now(); draw(); } else if (answer.status === 403) location.reload();
      else if (action === 'take') put('note', `<div class="bar note" role="status"><span>${safe((await answer.json()).detail)}.</span></div>`);
    } catch {
      if (last) sending = {};
      silent();
    }
  }

  let failed = 0;  // times in a row that the computer has not answered
  function silent() {
    failed = 3;
    put('note', '<div class="bar note" role="status"><span>El ordenador no está conectado. Enciéndelo y abre Facefinder.</span></div>');
  }

  // Only what has changed is drawn again, so that nothing blinks under the finger
  function put(name, content) {
    if (drawn[name] === content || (document.activeElement.matches('input') && $(name).contains(document.activeElement))) return;
    drawn[name] = content;
    // Who uses the keyboard goes on from the same button
    const { do: action, value } = $(name).contains(document.activeElement) ? document.activeElement.dataset : {};
    $(name).innerHTML = content;
    if (!action) return;
    const same = [...$(name).querySelectorAll(`[data-do="${action}"]`)];
    const again = same.find((one) => one.dataset.value === value) || (same.length === 1 && same[0]);
    if (again) again.focus({ preventScroll: true });
  }

  const caption = (photo) => [photo.trip, photo.place, photo.date].filter(Boolean).join(', ');
  // What someone asked for is taken out of the queue; the rest, for ever
  const picture = (photo, kind, asked) => {
    const [action, text] = asked && kind === 'thumb' ? ['unask', 'Quitar de la cola'] : ['reject', 'No sacar en la tele'];
    return `<div class="shot${photo.video ? ' clip' : ''}"><img src="${media}/${photo.video ? 'thumb' : kind}/${photo.id}" alt="${safe(caption(photo))}">
      <button class="away" data-do="${action}" data-value="${photo.id}" title="${text}" aria-label="${text}">${CROSS}</button></div>`;
  };
  // What comes next, in a list. A pair of photos keeps a cross in each one
  const queued = (item) => {
    const [one, other] = item.photos;
    const [action, text] = item.asked ? ['unask', 'Quitar de la cola'] : ['reject', 'No sacar en la tele'];
    const all = (read) => [...new Set(item.photos.map(read).filter(Boolean))].map(safe).join(' y ');
    const about = all((photo) => photo.trip || photo.place), date = all((photo) => photo.date);
    return `<div class="coming-up">${other ? slide(item, 'thumb') : `<div class="scene ${item.asked ? 'asked' : ''}"><div class="shot${one.video ? ' clip' : ''}"><img src="${media}/thumb/${one.id}" alt=""></div></div>`}
      <div><b>${about || date || 'Sin fecha'}</b><small>${item.asked ? 'En la cola' : about ? date : ''}</small></div>${
  other ? '' : `<button class="away" data-do="${action}" data-value="${one.id}" title="${text}" aria-label="${text}">${CROSS}</button>`}</div>`;
  };
  const slide = (item, kind) => `<div class="scene ${item.asked && kind === 'thumb' ? 'asked' : ''}">${item.photos.map((p) => picture(p, kind, item.asked)).join('')}</div>`;
  // How long each photo stays if it is automatic, once it is known
  const automatic = (pace) => DURATIONS.map(([value, text]) => [value, value || !pace ? text : `${text} <small>(${Math.round(pace)} s)</small>`]);
  const choices = (action, options, current) => `<div class="switch">${options.map(([value, text]) =>
    `<button data-do="${action}" data-value="${value}" aria-pressed="${value === current}">${text}</button>`).join('')}</div>`;

  function names(ids) {
    const all = ids.map((id) => (state.people.find((p) => p.id === id) || {}).name).filter(Boolean)
      .map((name) => safe(name.split(' ')[0]));
    return all.length > 1 ? `${all.slice(0, -1).join(', ')} y ${all[all.length - 1]}` : all[0] || 'nadie';
  }

  const pad = (moment) => `${String(moment.getHours()).padStart(2, '0')}:${String(moment.getMinutes()).padStart(2, '0')}`;
  const hour = (seconds) => pad(new Date(seconds * 1000));
  const isToday = (seconds) => new Date(seconds * 1000).toDateString() === new Date().toDateString();
  // '', ' de mañana' or ' del domingo'
  function day(seconds) {
    if (isToday(seconds)) return '';
    const tomorrow = new Date();
    tomorrow.setDate(tomorrow.getDate() + 1);
    const moment = new Date(seconds * 1000);
    if (moment.toDateString() === tomorrow.toDateString()) return ' de mañana';
    return ` del ${moment.toLocaleDateString('es-ES', { weekday: 'long' })}`;
  }
  const at = (seconds) => `las ${hour(seconds)}${day(seconds)}`;

  // The next time that the clock says so, in seconds
  function next(time, after = Date.now() / 1000) {
    const [hours, minutes] = time.split(':').map(Number);
    const moment = new Date(after * 1000);
    moment.setHours(hours, minutes, 0, 0);
    if (moment / 1000 <= after) moment.setDate(moment.getDate() + 1);
    return moment / 1000;
  }

  function left() {
    const minutes = Math.max(1, Math.round((state.until - Date.now() / 1000) / 60));
    const hours = Math.floor(minutes / 60);
    return [hours && `${hours} h`, minutes % 60 && `${minutes % 60} min`].filter(Boolean).join(' ');
  }

  // How many photos have been seen, and how many are left, with the people and settings of now
  function counters() {
    const { photos = 0, new: fresh = 0 } = state.count || {};
    if (!photos) return '';
    const many = (number) => number.toLocaleString('es-ES', { useGrouping: 'always' });
    return `<p><b>${many(photos - fresh)}</b> ${photos - fresh === 1 ? 'foto vista' : 'fotos vistas'}</p>
      <progress max="${photos}" value="${photos - fresh}" aria-label="Fotos ya vistas"></progress><p><b>${many(fresh)}</b> por ver</p>`;
  }

  let renewing = '';  // the photos of the guests: 'ask' before they come again, and 'done'
  function who() {
    if (!state.visitors) renewing = '';
    const some = state.trips.length;
    if (state.expected) {
      return `<p>A ${at(state.since)} empiezan las fotos de ${fewNames(state.guests)}, hasta ${at(state.until)}.</p>
        <button class="btn" data-do="arrived">Ya están aquí</button><button class="btn" data-do="plan">Cambiar</button><button class="btn plain" data-do="back">Cancelar</button>`;
    }
    if (renewing === 'ask') {
      return `<p>Las fotos de los invitados que ya han salido podrán salir otra vez. Las demás siguen como vistas.</p>
        <button class="btn" data-do="renew-ask">No</button><button class="btn main" data-do="renew">Volver a empezar</button>`;
    }
    if (state.visitors) {
      return `<p>Con ${fewNames(state.guests)} hasta ${at(state.until)}. Quedan ${left()}.${renewing ? ' <span role="status">Sus fotos empiezan otra vez.</span>' : ''}</p>
        <button class="btn" data-do="plan">Cambiar</button><button class="btn" data-do="renew-ask">Volver a empezar</button><button class="btn" data-do="back">Ya se han ido</button>`;
    }
    return `<p>${some ? `Solo salen fotos de ${some > 1 ? `${some} viajes` : safe(state.trips[0].split('|')[2])}.` : state.everything ? 'Salen todas las fotos.' : state.family.length ? `Salen fotos de ${fewNames(state.family)}.` : 'Salen fotos de todo el mundo.'}</p>
      ${some ? '<button class="btn" data-do="trip" data-value="">Que salgan todas</button>' : ''}<button class="btn main" data-do="plan">Invitados</button>`;
  }

  // 'Ana, Ben, Eva y 12 más'
  function fewNames(ids) {
    return ids.length > 4 ? `${ids.slice(0, 3).map((id) => names([id])).join(', ')} y ${ids.length - 3} más` : names(ids);
  }

  // Who lives here is asked once, as it hardly ever changes
  let homely = null;
  function askUsual() {
    const known = state.families.find((family) => family.home);
    homely = known ? known.people.slice() : [];
    $('first').innerHTML = `<dialog class="saver-plan" aria-label="Quiénes viven en casa"><h2>¿Quiénes vivís en casa?</h2>
      <p>Sin invitados, en la tele salen fotos vuestras. Se puede cambiar luego.</p>
      <div class="strip saver-people" data-part="homely"></div>
      <div class="row end saver-apply"><button class="btn" data-do="usual-all">Que salga todo el mundo</button><button class="btn main" data-do="usual-done">Guardar</button></div></dialog>`;
    const dialog = $('first').firstChild;
    dialog.addEventListener('close', () => { homely = null; $('first').innerHTML = ''; delete drawn.homely; });
    drawHomely();
    dialog.showModal();
    document.activeElement.blur();
  }
  const drawHomely = () => put('homely', state.people.map((p) => face(p, 'homely', homely)).join(''));
  function answerUsual(people) {
    change({ usual_asked: true, ...(people.length && { family: people }) });
    $('first').firstChild.close();
  }

  // The window to choose who comes, and when. Nothing changes until it is applied
  function openPlan() {
    const again = state.expected || state.visitors;
    const soon = new Date(Math.ceil((Date.now() + 60000) / 1800000) * 1800000);  // the next half hour
    plan = {
      people: again ? state.guests.slice() : [],
      from: state.expected ? hour(state.since) : pad(soon),
      here: !state.expected,  // they have already come
      to: again ? hour(state.until) : pad(new Date(+soon + 5 * 3600000)),
      later: again ? { ...state.later } : {},
      problem: '',
    };
    wanted = unfolded = '';
    root.querySelectorAll('[data-find]').forEach((field) => { field.value = ''; });
    $('plan').innerHTML = `<dialog class="saver-plan" aria-label="Invitados"><h2>Invitados</h2>
      <h3>Quién viene</h3><div data-part="plan-find"></div><div class="folds" data-part="plan-people"></div>
      <h3>Cuándo</h3><div data-part="plan-here"></div>
      <div class="row times"><label data-part="plan-from">Llegan a las <input class="field" type="time" data-plan="from" value="${plan.from}"></label>
      <label>Se van a las <input class="field" type="time" data-plan="to" value="${plan.to}"></label></div>
      <p class="mute" data-part="plan-when" role="status"></p>
      <h3>Mientras estén</h3><div data-part="plan-set"></div>
      <div class="row end saver-apply"><button class="btn plain steps-link" data-do="guide" data-value="visits">Ver los pasos</button><span class="push mute" data-part="plan-said" role="status"></span>
      <button class="btn" data-do="plan-close">Cancelar</button><button class="btn main" data-do="plan-apply">Guardar</button></div></dialog>`;
    const dialog = $('plan').firstChild;
    dialog.addEventListener('close', () => { plan = null; wanted = ''; $('plan').innerHTML = ''; draw(); });
    ['plan-find', 'plan-people', 'plan-here', 'plan-set', 'plan-said', 'plan-when'].forEach((name) => { delete drawn[name]; });
    countPhotos();
    dialog.showModal();
    document.activeElement.blur();  // so that a phone does not open the keyboard
  }

  // When they come and when they leave, in seconds
  function stay() {
    const since = plan.here ? Date.now() / 1000 + 1 : next(plan.from);
    return [since, next(plan.to, since)];
  }

  function drawPlan() {
    const { later, people } = plan;
    // What is chosen now stays, unless something else is chosen for the visit
    const seconds = 'seconds' in later ? later.seconds : state.seconds;
    const { videos, volume } = 'videos' in later ? later : state;
    const times = automatic(plan.count && plan.count.seconds);
    if (!named(DURATIONS, seconds)) times.push([seconds, `${seconds} s`]);
    put('plan-find', finder('person', ''));
    put('plan-people', plain(wanted) ? found(people) : groups(people));
    const { count } = plan;
    const [since, until] = stay();
    put('plan-here', choices('plan-here', [[true, 'Ya están aquí'], [false, 'Vienen más tarde']], plan.here));
    $('plan-from').hidden = plan.here;
    put('plan-when', plan.here ? `Empieza ahora, hasta ${at(until)}.` : `Empieza a ${at(since)}, hasta ${at(until)}.`);
    const places = visit('guest_scenery' in later ? later : state);
    put('plan-set', `<div class="choice" title="${VISIT[places]}">Qué sale${choices('plan-what', WHAT_GUESTS, places)}</div>
      <div class="choice">Vídeos${choices('plan-videos', VOLUMES, videos ? volume : -1)}</div>
      <div class="choice">Cada foto${choices('plan-seconds', times, seconds)}</div>
      <p class="mute" role="status">${!people.length ? 'Elige a los invitados para ver cuántas fotos hay.' : !count ? 'Contando las fotos…'
    : enough(count, seconds || count.seconds, !seconds, since, until)}</p>`);
    const many = people.length ? `${people.length} ${people.length > 1 ? 'personas' : 'persona'}` : '';
    put('plan-said', plan.problem || many);
  }

  // Whether there are photos for everyone's stay: '640 fotos distintas, 590 sin ver. En Auto…'
  function enough({ photos, new: fresh }, seconds, auto, since, until) {
    if (!photos) return 'No hay fotos de ellos con estos ajustes.';
    const fit = Math.round((until - since) / seconds);
    const how = `${photos === 1 ? '1 foto' : `${photos} fotos distintas`}${fresh < photos ? `, ${fresh} sin ver` : ''}. ${auto ? 'En Auto, cada una' : 'Cada una'} ${named(DURATIONS, seconds) || `${seconds} s`}: `;
    if (fit <= fresh) return `${how}salen unas ${fit}, sin repetir ninguna.`;
    return `${how}${fresh ? `a ${at(since + fresh * seconds)} se habrán visto todas y empezarán a repetirse` : 'ya se han visto todas, así que se repetirán'}.`;
  }

  // The computer looks at all their photos, so it is asked once the user has stopped
  let counting;
  function countPhotos() {
    plan.count = null;
    clearTimeout(counting);
    drawPlan();
    if (!plan.people.length) return;
    const mine = counting = setTimeout(async () => {
      if (!plan) return;
      const [since, until] = stay();
      const answer = await fetch(`${api}/estimate`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ value: { people: plan.people, since, until } }),
      }).catch(() => ({}));
      const count = answer.ok ? await answer.json() : null;
      if (plan && mine === counting && count) { plan.count = count; drawPlan(); }
    }, 500);
  }

  async function applyPlan() {
    if (!plan.people.length) { plan.problem = 'Elige a alguien.'; drawPlan(); return; }
    const [since, until] = stay();
    const began = performance.now();
    const answer = await fetch(`${api}/expect`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value: { people: plan.people, since: plan.here ? 0 : since, until, later: plan.later } }),  // the clock of a phone may be other
    }).catch(() => ({}));
    if (!answer.ok) { plan.problem = 'No se ha podido. Revisa las horas.'; drawPlan(); return; }
    take(await answer.json(), began);
    settled = performance.now();
    $('plan').firstChild.close();
  }

  const frequent = () => state.people.filter((p) => !state.away.includes(p.id)).sort((a, b) => b.photos - a.photos).slice(0, FEW).map((p) => p.id);

  const face = (p, action, on) => `<button class="who ${state.avoid.includes(p.id) ? 'never' : on.includes(p.id) ? 'on' : state.away.includes(p.id) ? 'none' : ''}" data-do="${action}"
    data-value="${p.id}" aria-pressed="${on.includes(p.id)}"><img src="${media}/face/${p.face}" alt="" loading="lazy"><b>${safe(p.name)}</b></button>`;

  // The start of any of their names is enough, whatever the capitals or accents
  const plain = (text) => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
  const called = (p, text) => plain(text).split(/\s+/).every((word) => plain(p.name).split(/[\s-]+/).some((name) => name.startsWith(word)));
  const finder = (name, value) => (state.people.length < FEW + 3 ? '' : `<input class="field saver-find" type="search" data-find="${name}" value="${safe(value)}"
    placeholder="Busca a alguien" aria-label="Busca a alguien" autocomplete="off" autocorrect="off" spellcheck="false" enterkeyhint="search">`);
  const NOBODY = '<p class="mute">Nadie se llama así.</p>';

  function usualFaces() {
    const often = frequent();
    const some = state.people.filter((p) => (plain(usual) ? called(p, usual) : often.includes(p.id) || state.family.includes(p.id)));
    return some.map((p) => face(p, 'usual', state.family)).join('') || NOBODY;
  }

  // Who must not appear at all, whoever else is in the photo
  function avoidFaces() {
    const often = frequent();
    const some = state.people.filter((p) => (plain(unwelcome) ? called(p, unwelcome) : often.includes(p.id) || state.avoid.includes(p.id)));
    return some.map((p) => face(p, 'avoid', state.avoid)).join('') || NOBODY;
  }

  const strip = (people, on, more = '', last = '') => `<div class="strip saver-people ${more}">${people.map((p) => face(p, 'person', on)).join('')}${last}</div>`;

  function parts() {
    const some = state.families.map((family) => ({ ...family, here: state.people.filter((p) => family.everyone.includes(p.id)) }));
    const others = state.people.filter((p) => !state.families.some((family) => family.everyone.includes(p.id)));
    return others.length ? [...some, { name: 'Los demás', people: others.map((p) => p.id), here: others, loose: true }] : some;
  }

  function found(on) {
    return parts().map((part) => ({ ...part, here: part.here.filter((p) => called(p, wanted)) })).filter((part) => part.here.length)
      .map((part) => `<section class="named-like"><h3>${safe(part.name)}</h3>${strip(part.here, on)}</section>`).join('') || NOBODY;
  }

  // Each group is a button, and only one is open
  function groups(on) {
    if (!state.families.length) return strip(state.people, on);
    const all = parts();
    const opened = all.find((part) => part.name === unfolded);
    const chosen = state.people.filter((p) => on.includes(p.id));
    const pills = all.map((part) => {
      const some = part.people.filter((id) => on.includes(id)).length;
      const whole = some > 0 && some === part.people.length;
      return `<button class="btn fold ${whole ? 'main' : some ? 'some' : ''}" data-do="fold" data-value="${safe(part.name)}" aria-expanded="${part === opened}"
        data-amount="${some && !whole ? `${some} de ` : ''}${part.people.length}"><span class="few">${part.here.slice(0, 3).map((p) => `<img src="${media}/face/${p.face}" alt="">`).join('')}</span>${safe(part.name)}</button>`;
    }).join('');
    const inside = opened ? `${opened.loose || !opened.people.length ? '' : `<button class="btn" data-do="family" data-value="${all.indexOf(opened)}">${
      opened.people.every((id) => on.includes(id)) ? 'Quitar a todos' : 'Elegir a todos'}</button>`}${strip(opened.here, on)}`
      : chosen.length && chosen.length <= CHOSEN ? strip(chosen, on, '', `<button class="who" data-do="fold" data-value="${safe(all[0].name)}"><span class="whole">${icon('plus')}</span><b>Añadir</b></button>`) : '';
    return `${pills}<div class="inside">${inside}</div>`;
  }

  // Another computer of the house has the television
  const other = () => `<p role="status">${safe(state.elsewhere)} está poniendo las fotos en la tele.</p>`;
  // and this one is a second screen: what is seen there, with its photos to look at and download
  const mirror = () => (home && state.elsewhere && state.elsewhere_id ? `<iframe class="mirror" src="/pantalla/${state.elsewhere_id}/" allow="fullscreen; autoplay" title="Lo que sale en la tele"></iframe>` : '');

  function draw() {
    if (!state.on) {
      const off = `<div class="saver-off"><div class="stack"><h1>Salvapantallas</h1>
        ${state.elsewhere ? `${other()}${mirror()}<div class="row"><button class="btn main" data-do="take">Tomar el control</button></div>`
    : `<p class="mute">Tus fotos en la tele cuando nadie la usa. Tú eliges quién sale.${state.tv_ip ? '' : ' La primera vez te decimos, paso a paso, cómo preparar la tele.'}</p>
        <div class="row"><button class="btn main" data-do="begin">Poner mis fotos en la tele</button><button class="btn plain" data-do="on" data-value="true">Solo para los móviles</button></div>`}</div>${state.elsewhere ? '' : DRAWN}</div>`;
      if (drawn.off !== off) root.innerHTML = off;  // else the screen of the other computer would begin again
      drawn = { off };
      wanted = '';
      plan = null;  // it may have been turned off somewhere else
      return;
    }
    if (!$('now')) {
      root.innerHTML = `<div class="head"><h1>Salvapantallas</h1><div class="row push" data-part="off"></div></div>
        <div class="saver"><div class="saver-live"><div><div data-part="now"></div><div data-part="bar"></div></div>
        <section class="saver-queue"><h2>A continuación</h2><div class="saver-next" data-part="next"></div></section></div>
        <section class="saver-who"><h2>Quién sale</h2><div data-part="who"></div></section>
        <section class="saver-how"><h2>Ajustes</h2><div data-part="set"></div><div data-part="phone"></div></section></div>
        <div data-part="note"></div><div data-part="plan"></div><div data-part="first"></div>`;
      drawn = {};
    }
    if (plan) { drawPlan(); return; }
    if (homely) return;
    if (home && !state.usual_asked && !state.family.length && state.people.length > 1 && !document.querySelector('dialog[open]')) { askUsual(); return; }
    const current = state.current;
    put('now', mirror() || (current ? slide(current, 'preview') : '<div class="scene empty"><p>Las fotos aparecerán aquí al abrir el salvapantallas en la tele.</p></div>'));
    const text = current ? current.photos.map(caption).filter(Boolean).map(safe).join(' y ') : '';
    const where = state.coming ? 'Cambiando la tele a este ordenador…' : state.alone ? (state.watching ? 'Dejando la tele con su disco…' : 'La tele va sola, con las fotos de su disco') : state.elsewhere ? `${safe(state.elsewhere)} está poniendo sus fotos en la tele` : !state.watching && resting().length ? 'La tele solo muestra el reloj' : !state.watching ? state.tv_ip || !home ? 'Ahora la tele no las está mostrando' : 'Falta preparar la tele, solo la primera vez' : state.live ? `En directo: ${safe(state.live)}` : state.preparing ? 'Preparando la foto de la cola, sale enseguida' : state.paused ? 'En pausa' : state.playing ? `${onTele()}, ${state.playing.at} de ${state.playing.of}` : onTele();
    const saved = Boolean(current) && current.photos.every((p) => state.kept.includes(p.id));
    // The main button is what is missing: to put it on the television, or to go on
    const away = home && !state.watching && !state.coming;
    put('bar', `<div class="caption"><b>${current && !mirror() ? text || 'Sin fecha' : ''}</b><small class="${state.watching ? 'live' : ''}">${where}</small></div>
      ${state.elsewhere ? '<button class="btn main push" data-do="take">Tomar el control</button>' : state.alone ? '<button class="btn main push" data-do="now">Tomar el control</button>' : away && !current ? (state.tv_ip ? '<button class="btn main push" data-do="now">Poner en la tele</button>' : '<button class="btn main push" data-do="guide" data-value="television">Preparar la tele</button>')
    : `<div class="player push">${round('keep', saved ? 'saved' : 'save', saved ? 'Quitar de las guardadas' : 'Guardar para llevar', `aria-pressed="${saved}" ${current ? '' : 'disabled'}`)}
      ${round('previous', 'previous', 'Anterior')}${round('pause', state.paused ? 'play' : 'pause', state.paused ? 'Seguir' : 'Pausar', `data-value="${!state.paused}"`, away && current ? 'large' : 'main large')}
      ${round('next', 'next', 'Siguiente')}</div>`}
      ${away && current && !state.elsewhere && !state.alone ? `<button class="btn main saver-stop" ${state.tv_ip ? `data-do="now">Poner en la tele` : 'data-do="guide" data-value="television">Preparar la tele'}</button>` : ''}
      ${state.playing ? '<button class="btn saver-stop" data-do="stop">Vaciar la cola</button>' : ''}`);
    // Those of the phones cannot turn it on, but they can put the photos back
    const quiet = !home && !state.watching && !state.elsewhere && resting().length > 0;
    put('off', `${quiet ? '<button class="btn main" data-do="unrest">Poner fotos</button>' : state.teles.length && !state.alone && (state.watching || state.elsewhere) ? `<button class="btn" data-do="rest" title="Quitar las fotos de la tele y dejar solo el reloj">${icon('clock')}Solo el reloj</button>` : ''}${
      home ? `<button class="btn" data-do="on" data-value="false" title="Apagar el salvapantallas">${icon('power')}Apagar</button>` : ''}`);
    put('next', mirror() ? `<p class="mute">Lo elige ${safe(state.elsewhere)}. Para elegirlo desde aquí, toma el control.</p>` : state.next.map(queued).join('') || `<p class="mute">${state.absent ? 'No se encuentran las fotos. ¿Está conectado su disco?' : state.nothing ? (state.starting ? 'Todavía se están mirando tus fotos. Irán saliendo aquí.' : 'No hay fotos con estos ajustes.') : 'Preparando las fotos…'}</p>`);
    put('who', who());
    put('set', settings());
    if (home) {
      const look = peeking ? 'Ocultar el PIN' : 'Ver el PIN';
      put('phone', `<section class="card saver-phone"><img src="${api}/qr.svg" alt="Código para abrir los controles en el móvil">
        <div><h2>Desde el móvil</h2><p>Escanea el código con el wifi de casa.</p>${state.pin && number ? `<p class="phone-pin">PIN: ${
  peeking ? `<b>${safe(number)}</b>` : '<b role="img" aria-label="oculto">••••</b>'}<button class="btn only plain" data-do="peek" title="${look}" aria-label="${look}">${icon(peeking ? 'eye-off' : 'eye')}</button></p>` : ''}</div></section>
        ${screens ? `<section class="card saver-phone"><img src="${api}/screens.svg" alt="Código para abrir la segunda pantalla">
        <div><h2>Segunda pantalla</h2><p>Para ver lo que sale en la tele en una tableta, otro móvil u otro ordenador.</p></div></section>` : ''}`);
    }
  }

  // Each setting is a line with its value, and only one is open
  const INFO = '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/><path d="M10 9.2v4.6M10 6.2v.1"/></svg>';
  const tip = (text) => (home ? `<i class="info" data-tip="${safe(text)}">${INFO}</i>` : `<p>${text}</p>`);
  function line(key, name, value, content, about = '') {
    const here = open === key;
    const mark = about && home ? tip(about) : '';  // in a phone there is no pointer: it is read inside
    return `<div class="line"><button data-do="open" data-value="${key}" aria-expanded="${here}"><b>${name}</b>${mark}<span>${value}</span>${ARROW}</button>
      ${here ? `<div class="more">${about && !home ? `<p>${about}</p>` : ''}${content()}</div>` : ''}</div>`;
  }

  // To forget what has been seen from a moment on, as this browser writes the hours
  const opened = Date.now() - 3600000;
  const local = (time) => new Date(time - new Date(time).getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  let forgotten = '';
  let sure = false;  // whether it has been asked before forgetting everything
  async function forget(hours) {
    const from = hours ? Date.now() - hours * 3600000 : new Date(root.querySelector('[data-forget]').value).getTime();
    if (!(from < Date.now())) { forgotten = 'Elige un momento que ya haya pasado.'; draw(); return; }
    const fresh = () => (state.count || {}).new || 0;
    const before = fresh();
    await call('forget', from / 1000);
    const some = fresh() - before;
    forgotten = some > 0 ? `Hecho. ${some} ${some > 1 ? 'fotos pueden' : 'foto puede'} volver a salir.` : 'Desde entonces no había ninguna.';
    draw();
  }

  const named = (options, value) => (options.find(([one]) => one === value) || [0, ''])[1];
  const what = () => (state.everything ? 'all' : state.scenery ? 'places' : 'people');
  const visit = (show) => (show.guest_scenery ? 'places' : 'people');
  const VISIT = { people: 'En todas sale alguno de ellos.', places: 'Sale alguno de ellos, y a veces un paisaje de sus viajes.' };
  const often = (key) => (state[key] ? state[`${key}_every`] : -1);
  const every = (key) => (state[key] ? `Cada ${named(EVERY, often(key))}`.replace('1 h', 'hora') : 'No');

  let number = '';  // the PIN, which only this computer is told
  let peeking = false;  // whether it is being shown, because somebody may be looking at the screen
  const askNumber = () => home && fetch(`${api}/pin`).then((answer) => answer.json()).then((now) => { if (now !== number) { number = now; draw(); } }).catch(() => {});

  function settings() {
    const years = state.years;
    const folders = state.folders.filter((f) => !state.hidden.includes(f.id));
    const year = (value, text, on) => `<button class="chip ${on ? 'on' : ''}" data-do="year" data-value="${value}" aria-pressed="${on}">${text}</button>`;
    const loud = state.videos ? state.volume : -1;
    const words = WORDS.filter(([key]) => state[key]).map(([, name]) => name);
    const pin = home ? line('pin', 'PIN para el móvil', state.pin ? 'Puesto' : 'No', () => `<div class="row"><input class="field" data-pin inputmode="numeric" autocomplete="off" maxlength="8" placeholder="${state.pin ? 'PIN nuevo' : 'De 4 a 8 números'}" aria-label="PIN">
        <button class="btn main" data-do="pin">Guardar</button>${state.pin ? '<button class="btn" data-do="pin" data-value="none">Quitar</button>' : ''}</div>
        <p role="status">${pinned}</p>`, 'Cada móvil lo escribe una vez, y ya lo recuerda. Sin él no se pueden cambiar los ajustes.') : '';
    const television = home ? line('tv', 'En qué tele', brief(), screensList)
      : state.teles.length ? line('tv', 'Las teles', resting().length ? `${resting().length === state.teles.length ? 'Solo' : `${resting().length} solo`} con el reloj` : 'Con fotos', phoneTeles) : '';
    const sets = [
      ['who', 'Quién y qué sale', [
        line('what', 'Qué sale', named(WHAT, what()), () => `${choices('what', WHAT, what())}
        <p>${{ people: 'En todas sale alguien.', places: 'Con personas y, en los viajes, alguna del sitio.', all: 'Todas, también los paisajes. Se saltan las borrosas y los papeles.' }[what()]}</p>`,
        'Cuando no hay invitados.'),
        state.everything ? '' : line('family', 'Los de casa', state.family.length ? names(state.family) : 'Sale todo el mundo', () => `${finder('usual', usual)}<div class="strip saver-people" data-usual>${usualFaces()}</div>
        ${state.family.length ? '<button class="btn" data-do="usual-none">Que salga todo el mundo</button>' : ''}`,
        'Quienes salen cuando no hay invitados. Es el mismo grupo que en Personas.'),
        line('avoid', 'Quién no sale nunca', state.avoid.length ? names(state.avoid) : 'Nadie', () => `${finder('avoid', unwelcome)}<div class="strip saver-people" data-avoid>${avoidFaces()}</div>`,
        'No sale ninguna foto donde aparezca, tampoco con invitados.'),
        line('years', 'Años', years.length > 4 ? `${years.length} elegidos` : years.join(', ') || 'Todos', () => `<div class="row">${
        year(0, 'Todos', !years.length)}${state.all_years.map((y) => year(y, y, years.includes(y))).join('')}</div>`),
        line('trips', 'Viajes', state.trips.length ? (state.trips.length > 1 ? `${state.trips.length} elegidos` : safe(state.trips[0].split('|')[2])) : 'Todas las fotos', journeyList),
      ], [
        home ? line('folders', 'Carpetas', folders.length === state.folders.length ? 'Todas' : folders.map((f) => safe(f.name)).join(', ') || 'Ninguna', () => `<div class="row">${
        state.folders.map((f) => `<button class="chip ${folders.includes(f) ? 'on' : ''}" data-do="folder" data-value="${f.id}" aria-pressed="${folders.includes(f)}">${safe(f.name)}</button>`).join('')}</div>`, 'Solo cambia lo que sale en la tele.') : '',
        state.unwanted.length ? line('unwanted', 'Fotos que quitaste', String(state.unwanted.length), () => `<p>No salen en la tele. Toca una para que pueda volver a salir.</p>
        <div class="saver-next">${state.unwanted.slice(0, 60).map((id) => `<button class="shot" data-do="accept" data-value="${id}" title="Que vuelva a salir" aria-label="Que vuelva a salir"><img src="${media}/thumb/${id}" alt="" loading="lazy"></button>`).join('')}</div>`) : '',
      ]],
      ['how', 'Cómo se ve', [
        line('seconds', 'Cada foto', state.seconds ? named(DURATIONS, state.seconds) || `${state.seconds} s` : `Auto, ${state.pace} s`, () => `${choices('seconds', automatic(!state.seconds && state.pace), state.seconds)}
        <label class="row">Otro tiempo <input class="field" type="number" data-seconds inputmode="numeric" min="3" max="3600" value="${named(DURATIONS, state.seconds) ? '' : state.seconds}" placeholder="8"> segundos</label>
        ${state.count && state.visitors ? `<p>${enough(state.count, state.pace, !state.seconds, Date.now() / 1000, state.until)}</p>` : ''}`,
        'En Auto, con invitados, sus fotos se reparten hasta que se vayan, sin repetir.'),
        line('calm', 'Orden', named(ORDER, state.calm), () => `${choices('calm', ORDER, state.calm)}`,
        'Poco a poco sigue un momento y luego otro cercano. Mezclado salta de un año a otro.'),
        line('videos', 'Vídeos', state.videos ? (loud ? `Volumen ${named(VOLUMES, loud).toLowerCase()}` : 'Sin sonido') : 'No', () => `${choices('videos', VOLUMES, loud)}
        ${state.films ? '' : '<p>Todavía no hay ninguno procesado.</p>'}`,
        'De vez en cuando salen 25 segundos de un vídeo vuestro. Sin sonido, se oye si subes el volumen con el mando.'),
        line('words', 'Texto en la foto', words.join(', ').toLowerCase().replace(/^./, (c) => c.toUpperCase()) || 'Nada', () => `<div class="row">${WORDS.map(([key, name]) =>
        `<button class="chip ${state[key] ? 'on' : ''}" data-do="option" data-value="${key}" aria-pressed="${state[key]}">${name}</button>`).join('')}</div>`, 'El lugar solo sale si la foto guarda dónde se hizo.'),
      ], [
        line('memory', 'Recordar las vistas', named(MEMORY, state.memory), () => `<div class="saver-count">${counters()}</div>${choices('memory', MEMORY, state.memory)}
        <div class="choice">Olvidar solo lo último<div class="row"><button class="btn" data-do="forget" data-value="1">Última hora</button><button class="btn" data-do="forget" data-value="24">Último día</button></div></div>
        <label class="row">Desde <input class="field" type="datetime-local" data-forget value="${local(opened)}"> hasta ahora <button class="btn" data-do="forget">Olvidar</button></label>
        <p role="status">${forgotten}</p>
        ${sure ? '<p>Se olvidan todas las que han salido, y pueden volver desde el principio. No se puede deshacer.</p><div class="row"><button class="btn" data-do="again-ask">No</button><button class="btn bad" data-do="again">Olvidarlas todas</button></div>'
    : '<button class="btn" data-do="again-ask">Empezar de cero</button>'}`,
        'Cuánto tiene que pasar para que una foto que ya ha salido pueda volver.'),
        line('pairs', 'Antes y ahora', every('pairs'), () => `${choices('pairs', EVERY, often('pairs'))}`,
        'Las mismas personas en dos fotos, con años de diferencia.'),
        line('birthdays', 'Cumpleaños', every('birthdays'), () => `${choices('birthdays', EVERY, often('birthdays'))}`,
        'El día de su cumpleaños, una foto suya de cada año.'),
      ]],
      ['guests', 'Cuando hay invitados', [
        line('with', 'Qué sale', named(WHAT_GUESTS, visit(state)), () => `${choices('what-guests', WHAT_GUESTS, visit(state))}<p>${VISIT[visit(state)]}</p>`),
        line('search', 'Qué pueden buscar en el móvil', named(TAKE, state.all_photos), () => `${choices('all_photos', TAKE, state.all_photos)}
        <p>${state.all_photos ? 'Todas en las que salga algún invitado.' : 'Solo las que guardes con OK en el mando.'}</p>`),
        state.kept.length ? line('kept', 'Fotos guardadas', String(state.kept.length), () => `<p>Las que guardas con OK en el mando, para los invitados.</p>
        <div class="saver-next">${state.kept.map((id) => `<div class="shot"><img src="${media}/thumb/${id}" alt="">
          <button class="away" data-do="unkeep" data-value="${id}" title="Quitar" aria-label="Quitar">${CROSS}</button></div>`).join('')}</div>
        <button class="btn" data-do="unkeep-all">Vaciar las guardadas</button>`) : '',
      ], []],
      ['screens', home || state.teles.length ? 'La tele y los móviles' : 'Los móviles', [
        television,
        line('screens', 'Móviles y otras pantallas', named(SCREENS, state.screens_control), () => `<div class="row"><button class="btn" data-do="code">${coded ? 'Ya está en la tele' : 'Mostrar el código en la tele'}</button>${
  home && screens ? `<a class="btn" href="${safe(screens)}" target="_blank" rel="noopener">Abrir la segunda pantalla</a>` : ''}${
  tip('Sale veinte segundos. Se escanea con el wifi de casa y sirve hasta las 6:00. También sale pulsando OK dos veces en el mando.')}</div>
        <div class="choice">Qué hacen en la tele${choices('screens_control', SCREENS, state.screens_control)}</div>
        ${home ? `<details class="tip"><summary>Usar una tableta u otro ordenador</summary><p>Este enlace no caduca:</p>
        <div class="saver-screens"><img src="${api}/screens.svg" alt="Código para abrirlo en otra pantalla"><div>
        <p><a href="${safe(screens)}" target="_blank" rel="noopener">${safe(screens)}</a></p>
        <div class="row">${navigator.clipboard ? `<button class="btn" data-do="copy">${copied ? 'Copiado' : 'Copiar el enlace'}</button>` : ''}</div></div></div></details>` : ''}`,
        'Ven lo que sale en la tele y se descargan fotos. Quien tenga el PIN puede buscar y cambiarlo todo.'),
        pin,
      ], [
        home && state.tv_ip ? line('cast', 'Google Cast', state.cast_id ? 'En pruebas' : 'No', cast, 'Para manejar la tele desde los móviles de casa sin abrir nada.') : '',
      ]],
    ];
    // What is seldom changed waits behind a button, in the card of what it is about
    return sets.map(([key, name, lines, more]) => {
      const rest = more.filter(Boolean);
      const here = unrolled.includes(key) || rest.some((one) => one.includes('aria-expanded="true"'));
      return `<section class="card set"><h2>${name}</h2>${lines.join('')}${here ? rest.join('') : ''}${
        rest.length ? `<button class="btn plain saver-advanced" data-do="advanced" data-value="${key}" aria-expanded="${here}">${here ? 'Menos opciones' : 'Más opciones'} ${ARROW}</button>` : ''}</section>`;
    }).join('');
  }

  // They are many, and only asked for when they are going to be seen
  function journeyList() {
    if (!journeys) return '<p>Buscando los viajes…</p>';
    if (!journeys.length) return '<p>Todavía no hay ninguno. Se encuentran solos, por la fecha y el lugar de las fotos.</p>';
    return `<p>${state.trips.length ? 'Solo salen fotos de lo elegido. Con invitados, solo las suyas. Cuando se hayan visto todas, vuelven a salir las de siempre.' : 'Elige uno o varios para que solo salgan sus fotos.'}</p>
      ${state.trips.length ? '<button class="btn" data-do="trip" data-value="">Volver a todas las fotos</button>' : ''}
      ${journeys.length > 8 ? `<input class="field saver-find" type="search" data-find="trip" value="${safe(sought)}" placeholder="Busca un sitio, un año…" aria-label="Busca un viaje" autocomplete="off" spellcheck="false" enterkeyhint="search">` : ''}
      <div class="row" data-tags>${journeyTags()}</div>
      <div class="journey-list" data-journeys>${journeyCards()}</div>`;
  }

  // The labels that more trips have. One at a time, and again to take it out
  function journeyTags() {
    const times = {};
    journeys.forEach((one) => one.labels.forEach((name) => { times[name] = (times[name] || 0) + 1; }));
    return Object.keys(times).sort((a, b) => times[b] - times[a]).slice(0, 10).map((name) =>
      `<button class="chip ${name === tag ? 'on' : ''}" data-do="tag" data-value="${safe(name)}" aria-pressed="${name === tag}">${safe(name)}</button>`).join('');
  }

  // As in the tab of the trips: by year, each one with its photo
  function journeyCards() {
    const words = plain(sought).split(/\s+/).filter(Boolean);
    const some = journeys.filter((one) => (!tag || one.labels.includes(tag)) && words.every((word) => plain(`${one.title} ${one.when} ${one.year} ${one.labels.join(' ')}`).includes(word)));
    const years = [...new Set(some.map((one) => one.year))];
    const cards = (all) => all.map((one) => `<button role="checkbox" aria-checked="${one.on}" data-do="trip" data-value="${safe(one.key)}">
      <img src="${media}/thumb/${one.cover}" alt="" loading="lazy"><i></i><b>${safe(one.title)}</b><small>${safe(one.when)}</small></button>`).join('');
    const theirs = some.filter((one) => one.guests);
    const group = (name, all) => `<section><h2>${name}</h2><div>${cards(all)}</div></section>`;
    return (theirs.length ? group('Donde salen los invitados', theirs) : '')
      + years.map((year) => group(year || 'Sin fecha', some.filter((one) => one.year === year))).join('') || '<p class="mute">No hay ningún viaje así.</p>';
  }

  async function askJourneys() {
    journeys = await fetch(`${api}/trips`).then((one) => one.json()).catch(() => []);
    draw();
  }

  function chooseTrip(key) {
    const all = journeys || [];  // they may not have been asked for yet
    all.forEach((one) => { one.on = Boolean(key) && one.on !== (one.key === key); });
    change({ trips: all.filter((one) => one.on).map((one) => one.key) });
  }

  function cast() {
    return `<p>Los móviles Android de casa muestran botones para pasar las fotos, como con Spotify. <b>No hace falta para nada más.</b> ${
  tip('Pide una cuenta de desarrollador de Google, que cuesta 5 $ una sola vez, y media hora. Los botones solo funcionan si en Móviles y otras pantallas dejas que cambien la tele.')}</p>
      ${state.cast_id ? `<p>Código de la aplicación: <b>${safe(state.cast_id)}</b></p>
      <div class="row"><button class="btn" data-do="cast-check">Comprobar</button><button class="btn" data-do="cast-try">Probar en la tele</button><button class="btn" data-do="guide" data-value="cast">Ver los pasos</button><button class="btn" data-do="cast-off">Quitar</button></div>`
    : '<button class="btn" data-do="guide" data-value="cast">Configurarlo paso a paso</button>'}
      <p class="saver-said" role="status">${safe(casting)}</p>`;
  }

  async function askCast(path, value, busy) {
    casting = busy;
    draw();
    const answer = await fetch(`${api}/cast${path}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value }),
    }).then((one) => one.json()).catch(() => ({ problem: 'No se ha podido. Vuelve a intentarlo.' }));
    casting = answer.problem || (path ? answer.text : !value ? ''
      : answer.ready ? 'La tele ya la reconoce.' : 'La tele todavía no la reconoce. Tarda unos 15 minutos y después hay que reiniciarla.');
    if (!path && !value) state.cast_id = '';
    draw();
  }

  // The televisions of the house. Each one is asked for its times only when it is opened
  let teles = null, tele = '', starting = '', around = null, lookedAt = 0;
  const lit = () => state.teles.filter((one) => one.showing);
  const resting = () => state.teles.filter((one) => one.rests);
  // Only the time in a television, until the photos are put there again
  const rest = (ip, on) => call('rest', { ip, on }).then(() => { if (home) askTeles(); });
  const nameOf = (one) => safe(one.name || `Tele ${one.ip}`);
  const here = () => (teles || []).filter((one) => one.here);

  const onTele = () => {
    const on = (teles || []).filter((one) => one.showing);
    return on.length > 1 ? `En ${on.length} teles` : teles && teles.length > 1 && on.length ? `En ${nameOf(on[0])}` : 'En la tele';
  };

  function brief() {
    if (!state.tv_ip) return 'Ninguna';
    if (!teles) return 'Preguntando…';
    const on = teles.filter((one) => one.showing);
    return on.length === 1 ? `Fotos en ${nameOf(on[0])}` : on.length ? `Fotos en ${on.length}` : teles.length === 1 ? nameOf(teles[0]) : `${teles.length} teles`;
  }

  const whereIs = (one) => (one.rests ? 'Solo con el reloj' : one.showing ? 'Mostrando las fotos' : one.here ? 'En este wifi' : one.network ? `No está conectada. Es del wifi ${safe(one.network)}` : 'No está conectada');

  function screensList() {
    const ready = here();
    const rests = (one) => resting().some(({ ip }) => ip === one.ip);
    return `${(teles || []).map((one) => ({ ...one, rests: rests(one) })).map((one) => `<div class="place"><div><b>${nameOf(one)}</b><small class="${one.showing && !one.rests ? 'live' : ''}">${whereIs(one)}</small></div>
      ${one.rests ? '' : `<button class="btn plain" data-do="rest" data-value="${safe(one.ip)}">Solo el reloj</button>`}
      ${one.here && (!one.showing || one.rests) ? `<button class="btn" data-do="tele-start" data-value="${safe(one.ip)}" ${starting ? 'disabled' : ''}>${starting === one.ip ? 'Encendiendo…' : 'Poner fotos'}</button>` : ''}</div>`).join('')}
      <div class="row">${ready.length > 1 && ready.some((one) => !one.showing) ? `<button class="btn" data-do="tele-all" ${starting ? 'disabled' : ''}>Poner en todas</button>` : ''}
      ${home && state.watching && !state.alone && state.disk && state.disk.used && state.disk.version >= 20 ? '<button class="btn" data-do="alone">Dejar la tele sola</button><i class="info" data-tip="Sigue con las fotos de su disco aunque haya ordenadores encendidos, hasta que alguien pulse «Tomar el control».">' + INFO + '</i>' : ''}
      ${state.tv_ip ? '<a class="btn" href="/dispositivos#teles">Gestionar las teles</a>' : '<button class="btn main" data-do="guide" data-value="television">Añadir una tele</button>'}</div>
      <p class="saver-said" role="status">${safe(said) || (ready.length > 1 ? 'En todas salen las mismas fotos a la vez.' : '')}</p>`;
  }

  // In the phones, what the computer knows of them without asking each one
  const phoneTeles = () => state.teles.map((one) => `<div class="place"><div><b>${nameOf(one)}</b><small class="${one.showing ? 'live' : ''}">${one.rests ? 'Solo con el reloj' : one.showing ? 'Mostrando las fotos' : 'Ahora no muestra las fotos'}</small></div>
      <button class="btn" data-do="${one.rests ? 'unrest' : 'rest'}" data-value="${safe(one.ip)}">${one.rests ? 'Poner fotos' : 'Solo el reloj'}</button></div>`).join('');

  function restOne() {
    const some = lit().length ? lit() : state.teles;
    if (some.length === 1) { rest(some[0].ip, true); return; }
    open = 'tv';
    draw();
    if (home) askTeles();
    root.querySelector('[data-value="tv"]').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  async function askTeles() {
    const answer = await fetch(`${api}/tv/list`).catch(() => null);
    if (answer && answer.ok) { teles = await answer.json(); draw(); }
    if (open !== 'tv' || Date.now() - lookedAt < 30000) return;
    lookedAt = Date.now();
    around = await fetch(`${api}/tv/find`, { method: 'POST' }).then((one) => one.json()).catch(() => around || []);
    draw();
  }

  // If it already lets the computer in, there is nothing else to do. If not, the guide says what is missing
  async function addTele(ip) {
    starting = ip;
    said = 'Conectando. Mira la tele, que puede preguntar.';
    draw();
    const told = await fetch(`${api}/tv`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value: ip }),
    }).then((answer) => answer.json()).catch(() => ({ problem: 'No se ha podido. Vuelve a intentarlo.' }));
    starting = '';
    said = told.problem ? '' : 'Añadida. Las fotos tienen que aparecer ahora en la tele.';
    if (told.allow) { shut = [ip]; sayTele(told.problem, ALLOW); } else if (told.problem) guide('television', { ip, pair: Boolean(told.pair), from: 2, old: Boolean(((around || []).find((one) => one.ip === ip) || {}).old) });
    askTeles();
    draw();
  }

  // Turn it on and, if there is no television yet, show how to prepare it
  async function begin() {
    await call('on', true);
    if (!state.on) return;
    if (state.tv_ip) { await askTeles(); chooseTele(); } else guide('television');
  }

  // With several here, which one is chosen in their list
  function chooseTele() {
    const ready = here();
    if (ready.length < 2) { startTeles([(ready[0] || { ip: state.tv_ip }).ip]); return; }
    open = 'tv';
    draw();
    askTeles();
    root.querySelector('[data-value="tv"]').scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  // What goes on with the televisions, also for who does not have their list open
  function sayTele(text, more = '') {
    said = text;
    clearTimeout(undo);  // that of another message would take this one away
    put('note', text ? `<div class="bar note" role="status"><span>${safe(text)}</span>${more}</div>` : '');
    draw();
  }

  async function startTeles(ips) {
    starting = ips.length > 1 ? 'all' : ips[0];
    sayTele('Conectando. Mira la tele, que puede preguntar.');
    const told = await fetch(`${api}/tv/start`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value: ips }),
    }).then((answer) => answer.json()).catch(() => ({}));
    starting = '';
    const bad = Object.entries(told).filter(([, one]) => one.problem);
    const called = (ip) => ((teles || []).find((one) => one.ip === ip) || {}).name || ip;
    shut = bad.filter(([, one]) => one.allow).map(([ip]) => ip);
    sayTele(!Object.keys(told).length ? 'No se ha podido. Mira que la tele esté encendida y vuelve a probar.' : bad.map(([ip, one]) => `${called(ip)}: ${one.problem}`).join(' '), shut.length ? ALLOW : '');
    const pair = bad.find(([, one]) => one.pair);
    if (pair) guide('television', { ip: pair[0], pair: true });
    setTimeout(askTeles, 3000);
  }

  // Windows may keep the televisions out: it asks, and then they are tried again
  let shut = [];
  const ALLOW = '<button class="btn main" data-do="allow">Dar permiso</button>';
  async function allow() {
    if (starting) return;
    starting = 'all';
    sayTele('Windows va a preguntar. Pulsa «Sí».');
    const told = await fetch(`${api}/tv/allow`, { method: 'POST' }).then((answer) => answer.json()).catch(() => ({ problem: 'No se ha podido. Vuelve a intentarlo.' }));
    starting = '';
    if (told.problem) sayTele(told.problem, ALLOW);
    else startTeles(shut);
  }

  async function setPin(value) {
    const began = performance.now();
    const answer = await fetch(`${api}/pin`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value }),
    });
    pinned = !answer.ok ? 'Tienen que ser entre 4 y 8 números.' : value ? 'PIN guardado.' : 'Ya no se pide PIN.';
    if (answer.ok) { take(await answer.json(), began); settled = performance.now(); if (state.pin) askNumber(); }
    document.activeElement.blur();
    draw();
  }

  async function television(values) {
    try {
      const answer = await fetch(`${api}/tv/times`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...values, ip: tele }),
      });
      tv = await answer.json();
    } catch { tv = { problem: 'No se ha podido. Mira que la tele esté encendida y vuelve a probar.' }; }
    draw();
  }

  async function guide(name, more = {}) {
    const { openGuide } = await import(`./guide.js?${VERSION}`);
    openGuide(name, { api, cast: state.cast_id, ...more, onDone: (installed) => { if (installed) { open = 'tv'; said = ''; askTeles(); } } });
  }

  // Add some people or, if all of them were already chosen, take them out
  function pick(ids) {
    const others = plan.people.filter((id) => !ids.includes(id));
    plan.people = ids.every((id) => plan.people.includes(id)) ? others : [...others, ...ids];
    plan.problem = '';
    countPhotos();
  }

  function tell(photo) {
    put('note', `<div class="bar note" role="status"><span>Esta foto no volverá a salir. No se ha borrado.</span><button class="btn" data-do="accept" data-value="${photo}">Deshacer</button></div>`);
    clearTimeout(undo);
    undo = setTimeout(() => put('note', ''), 8000);
  }

  root.addEventListener('click', (event) => {
    const button = event.target.closest('[data-do]');
    if (!button) return;
    const { do: action, value } = button.dataset;
    if (action === 'person') {
      if (!state.avoid.includes(Number(value))) pick([Number(value)]);
    } else if (action === 'family') pick(state.families[value].people);
    else if (action === 'copy') {
      navigator.clipboard.writeText(screens).then(() => { copied = true; draw(); setTimeout(() => { copied = false; draw(); }, 2500); });
    }
    else if (action === 'peek') { peeking = !peeking; draw(); }
    else if (action === 'code') { coded = true; call('code', true); setTimeout(() => { coded = false; draw(); }, 20000); }
    else if (action === 'arrived') {
      const until = next(hour(state.until));  // the same hour, but tonight if they were coming tomorrow
      call('people', state.guests).then(() => call('until', until));
    }
    else if (action === 'guide') guide(value);
    else if (action === 'plan') openPlan();
    else if (action === 'plan-here') { plan.here = value === 'true'; countPhotos(); }
    else if (action === 'plan-close') $('plan').firstChild.close();
    else if (action === 'plan-apply') applyPlan();
    else if (action === 'plan-seconds') {
      plan.later.seconds = Number(value);
      drawPlan();
    } else if (action === 'plan-what') {
      plan.later.guest_scenery = value === 'places';
      drawPlan();
    } else if (action === 'plan-videos') {
      delete plan.later.videos;
      delete plan.later.volume;
      if (value === '-1') plan.later.videos = false;
      else Object.assign(plan.later, { videos: true, volume: Number(value) });
      drawPlan();
    }
    else if (action === 'tele-start') startTeles([value]);
    else if (action === 'rest') { if (value) rest(value, true); else restOne(); }
    else if (action === 'unrest') (value ? [value] : resting().map((one) => one.ip)).forEach((ip) => rest(ip, false));
    else if (action === 'tele-add') addTele(value);
    else if (action === 'tele-all') startTeles(here().filter((one) => !one.showing).map((one) => one.ip));
    else if (action === 'homely') {
      const id = Number(value);
      homely = homely.includes(id) ? homely.filter((other) => other !== id) : [...homely, id];
      drawHomely();
    }
    else if (action === 'usual-all') answerUsual([]);
    else if (action === 'usual-none') change({ family: [] });
    else if (action === 'begin') begin();
    else if (action === 'unkeep-all') {
      emptied = state.kept.slice();
      call('keep', emptied);
      put('note', '<div class="bar note" role="status"><span>Ya no hay fotos guardadas.</span><button class="btn" data-do="rekeep">Deshacer</button></div>');
      clearTimeout(undo);
      undo = setTimeout(() => put('note', ''), 8000);
    }
    else if (action === 'rekeep') { call('keep', emptied); put('note', ''); }
    else if (action === 'usual-done') answerUsual(homely);
    else if (action === 'usual') {
      const id = Number(value);
      change({ family: state.family.includes(id) ? state.family.filter((other) => other !== id) : [...state.family, id] });
      root.querySelector('[data-usual]').innerHTML = usualFaces();  // draw leaves it alone while writing
    }
    else if (action === 'now') chooseTele();
    else if (action === 'allow') allow();
    else if (action === 'start' || action === 'off') { tv[action] = Number(value); draw(); television({ [action]: Number(value) }); }
    else if (action === 'keep') call('keep', state.current.photos.map((p) => p.id));
    else if (action === 'unkeep') call('keep', [Number(value)]);
    else if (action === 'back') call('people', []);
    else if (action === 'year') {
      const picked = Number(value);
      change({ years: !picked ? [] : state.years.includes(picked) ? state.years.filter((y) => y !== picked) : [...state.years, picked] });
    } else if (action === 'option') change({ [value]: !state[value] });
    else if (action === 'folder') {
      const id = Number(value);
      change({ hidden: state.hidden.includes(id) ? state.hidden.filter((other) => other !== id) : [...state.hidden, id] });
    } else if (action === 'open') { open = open === value ? '' : value; draw(); if (open === 'trips') askJourneys(); if (open === 'tv') askTeles(); }
    else if (action === 'tag') { tag = tag === value ? '' : value; draw(); }
    else if (action === 'trip') chooseTrip(value);
    else if (action === 'advanced') { unrolled = unrolled.includes(value) ? unrolled.filter((one) => one !== value) : [...unrolled, value]; open = ''; draw(); }
    else if (action === 'cast-check') askCast('', state.cast_id, 'Preguntando a la tele…');
    else if (action === 'cast-try') askCast('/try', '', 'Abriéndola en la tele…');
    else if (action === 'cast-off') askCast('', '', '');
    else if (action === 'fold') { unfolded = unfolded === value ? '' : value; draw(); }
    else if (action === 'what') change({ everything: value === 'all', scenery: value !== 'people' });
    else if (action === 'what-guests') change({ guest_scenery: value === 'places' });
    else if (action === 'calm' || action === 'all_photos' || action === 'screens_control') change({ [action]: value === 'true' });
    else if (action === 'pin') setPin(value === 'none' ? '' : root.querySelector('[data-pin]').value);
    else if (action === 'seconds' || action === 'memory') change({ [action]: Number(value) });
    else if (MORE[action]) change({ [action]: value !== '-1', ...(value !== '-1' && { [MORE[action]]: Number(value) }) });
    else if (action === 'reject') { call('reject', Number(value)); tell(value); }
    else if (action === 'stop') call('stop');
    else if (action === 'forget') forget(Number(value));
    else if (action === 'again-ask') { sure = !sure; draw(); }
    else if (action === 'again') { sure = false; forgotten = 'Hecho. Pueden volver a salir todas.'; call('again'); }
    else if (action === 'renew-ask') { renewing = renewing === 'ask' ? '' : 'ask'; draw(); }
    else if (action === 'renew') {
      renewing = 'done';
      call('again-guests');
      setTimeout(() => { if (renewing === 'done') { renewing = ''; draw(); } }, 10000);
    } else if (action === 'avoid') avoid(Number(value));
    else if (action === 'unask') call('unask', Number(value));
    else if (action === 'accept') { call('accept', Number(value)); put('note', ''); }
    else if (action === 'take') call('take');
    else if (action === 'on' || action === 'pause') call(action, value === 'true');
    else call(action);
  });

  root.addEventListener('input', ({ target }) => {
    if (target.dataset.find === 'person') { wanted = target.value; draw(); }
    if (target.dataset.find === 'trip') {
      sought = target.value;
      root.querySelector('[data-journeys]').innerHTML = journeyCards();
    }
    if (target.dataset.find === 'avoid') {
      unwelcome = target.value;
      root.querySelector('[data-avoid]').innerHTML = avoidFaces();
    }
    if (target.dataset.find === 'usual') {
      usual = target.value;
      root.querySelector('[data-usual]').innerHTML = usualFaces();
    }
  });
  root.addEventListener('focusin', ({ target }) => {
    if (!target.dataset.find) return;
    target.select();  // to write another name straight away
    // The keyboard of a phone would cover the faces
    if (!home) setTimeout(() => target.scrollIntoView({ block: 'start', behavior: 'smooth' }), 300);
  });
  root.addEventListener('keydown', ({ target, key }) => {
    if (target.dataset.find && key === 'Enter') target.blur();  // puts the keyboard away
  });

  fetch(`${api}/screens`).then((answer) => (answer.ok ? answer.json() : '')).then((link) => { screens = link; draw(); }).catch(() => {});

  let asked = 0;  // when it was asked for the televisions
  root.addEventListener('change', (event) => {
    const { type, value, dataset } = event.target;
    if ('seconds' in dataset && value) {
      event.target.blur();
      change({ seconds: Math.min(3600, Math.max(3, Math.round(Number(value)) || 3)) });
      return;
    }
    if (type === 'time' && value && plan) { plan[dataset.plan] = value; countPhotos(); }
  });

  function avoid(id) {
    const never = !state.avoid.includes(id);
    change({ avoid: never ? [...state.avoid, id] : state.avoid.filter((other) => other !== id) });
    const name = safe((state.people.find((p) => p.id === id) || {}).name);
    put('note', `<div class="bar note" role="status"><span>${never ? `No saldrá ninguna foto con ${name}.` : `${name} puede volver a salir.`}</span><button class="btn" data-do="avoid" data-value="${id}">Deshacer</button></div>`);
    clearTimeout(undo);
    undo = setTimeout(() => put('note', ''), 6000);
  }
  async function refresh() {
    try {
      if (!document.hidden) {
        const began = performance.now();
        const answer = await fetch(`${api}/state`).catch(() => null);
        if (answer && answer.status === 403) { location.reload(); return; }  // now there is a PIN to write
        if (!answer) failed += 1;
        if (failed === 3) silent();
        if (!answer || !answer.ok) throw new Error('no answer');
        if (failed >= 3) put('note', '');
        failed = 0;
        take(await answer.json(), began);
        draw();
        const offered = new URLSearchParams(location.search).get('tele');  // from the notice that there is one
        if (home && offered) { history.replaceState(null, '', location.pathname); open = 'tv'; addTele(offered); }
        if (home && new URLSearchParams(location.search).get('guia')) { history.replaceState(null, '', location.pathname); open = 'tv'; draw(); guide('television'); }
        if (state.pin) askNumber();
        if (home && state.tv_ip && Date.now() - asked > (open === 'tv' ? 8000 : 60000)) { asked = Date.now(); askTeles(); }
      }
    } catch { /* the computer may be busy: it asks again */ }
    setTimeout(refresh, 2500);
  }
  refresh();
})();
