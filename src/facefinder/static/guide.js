// Guides step by step, each with a drawing of what is seen on the television and the key to press

const safe = (text) => String(text).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
const DONE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';

// Its drawings have their own file, asked for by whoever shows them
const looks = document.head.appendChild(document.createElement('link'));
looks.rel = 'stylesheet';
looks.href = new URL(`./drawings.css${new URL(import.meta.url).search}`, import.meta.url);
const dressed = new Promise((done) => { looks.onload = looks.onerror = done; });

// The screens of a television, drawn with what matters in them
const HOME = '<div class="g-apps"><i></i><i></i><i></i><i></i></div><div class="g-shows"><i></i><i></i><i></i></div>';
const list = (title, items, here, end = '') => `${HOME}<div class="g-menu"><b>${title}</b>${items.map((item, i) =>
  `<div class="${i === here ? 'here' : ''}">${item}${i === here ? end : ''}</div>`).join('')}</div>`;
const INFO = '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="8"/><path d="M10 9.2v4.6M10 6.2v.1"/></svg>';
const CHECK = `Misma red: en la tele, abre Ajustes, Red e Internet, y mira que el wifi se llame igual que el de este ordenador. No vale el de invitados.

Android TV: en Ajustes, Sistema o Preferencias del dispositivo, entra en Información. Tiene que poner Android TV o Google TV. Otra pista es que tenga la tienda Google Play.

Samsung y LG usan otro sistema. Con un aparato con Google TV en el HDMI también sirven: busca entonces en los Ajustes del aparato, no en los de la tele.`;
const scene = (kind, more = '') => `<div class="g-photo ${kind}"><i></i><i></i><i></i><i></i></div>${more}`;
const CAPTION = '<div class="g-text"><b>Playa de Pals</b>Agosto de 2016</div>';
const CODE = `<svg class="g-code" viewBox="0 0 9 9" aria-hidden="true"><path d="M0 0h3v3h-3zM6 0h3v3h-3zM0 6h3v3h-3zM4 0h1v2h-1zM4 3h2v1h-2zM0 4h2v1h-2zM3 5h2v1h-2zM6 4h1v2h-1zM8 4h1v1h-1zM4 7h1v2h-1zM6 7h2v1h-2zM8 8h1v1h-1z"/></svg>`;

const TELEVISION = [
  {
    title: 'Enciende la tele', key: '',
    screen: HOME,
    text: 'Sirve cualquiera con Android TV o Google TV, como muchas de Sony, Philips, Xiaomi o TCL. Las Samsung y las LG necesitan un aparato con Google TV en el HDMI. La tele y este ordenador tienen que estar en el mismo wifi, no en el de invitados.',
  },
  { title: 'Busca tu tele', key: '', find: true },
  {
    title: 'Abre los Ajustes', key: 'gear',
    screen: `${HOME}<div class="g-gear here">Ajustes</div>`,
    text: 'Pulsa el botón de Ajustes del mando. Si no tiene, ve a la rueda dentada que hay arriba a la derecha.',
  },
  {
    title: 'Entra en Sistema', key: 'ok',
    screen: list('Ajustes', ['Red e Internet', 'Cuentas', 'Aplicaciones', 'Sistema'], 3),
    text: 'Suele estar al final de la lista. En las teles con Android TV se llama Preferencias del dispositivo.',
  },
  {
    title: 'Entra en Información', key: 'ok',
    screen: list('Sistema', ['Información', 'Fecha y hora', 'Idioma', 'Sonido'], 0),
    text: 'En algunas teles se llama Acerca de.',
  },
  {
    title: 'Pulsa OK siete veces sobre Número de compilación', key: 'ok', often: true,
    screen: list('Información', ['Nombre del dispositivo', 'Versión', 'Número de compilación'], 2, '<em class="g-seven"></em>')
      + '<div class="g-toast">Ya eres desarrollador</div>',
    text: 'Está abajo del todo, y puede llamarse solo Compilación, o Compilación del SO de Android TV. No abre nada: tú sigue pulsando hasta que salga el aviso.',
  },
  {
    title: 'Vuelve atrás y entra en Opciones para desarrolladores', key: 'back',
    screen: list('Sistema', ['Información', 'Fecha y hora', 'Idioma', 'Opciones para desarrolladores'], 3),
    text: 'Pulsa Atrás una vez. Es una opción nueva, que antes no salía.',
  },
  {
    title: 'Activa la depuración', key: 'ok',
    screen: list('Opciones para desarrolladores', ['Permanecer activo', 'Depuración USB', 'Depuración inalámbrica'], 2, '<em class="g-on"></em>'),
    text: 'Activa Depuración USB y también Depuración inalámbrica. Si solo hay una, que puede llamarse Depuración ADB, basta con esa. Permite que este ordenador instale las fotos. Si la tele pide confirmarlo, acepta.',
  },
  {
    title: 'Instala y acepta en la tele', key: 'ok', install: true,
    screen: `${HOME}<div class="g-ask"><b>¿Permitir la depuración?</b><span class="g-box">${DONE}Permitir siempre desde este ordenador</span><span class="g-yes here">Aceptar</span></div>`,
    text: 'Pulsa Instalar aquí y mira la tele: puede preguntar si confía en este ordenador. Marca Permitir siempre y acepta con el mando. Las más nuevas piden un código, y entonces sale aquí dónde escribirlo.',
  },
  {
    title: 'Ya está', key: '',
    screen: scene('beach', CAPTION),
    text: 'Las fotos empiezan solas cuando nadie usa la tele. Para verlas ya, pulsa Poner en la tele, o abre Facefinder en la tele. Este ordenador tiene que estar encendido, con Facefinder abierto.',
  },
];

// The televisions with Android 14 or later let the computer in with a code
const PAIR = {
  title: 'Escribe el código de la tele', key: 'ok', pair: true,
  screen: `${HOME}<div class="g-ask"><b>Vincular con el dispositivo</b><span class="g-number">123456</span><span>192.168.1.20:37123</span></div>`,
  text: 'El código no sale solo: ábrelo en la tele. Ajustes, Sistema, Opciones para desarrolladores. Pulsa OK sobre el nombre de Depuración inalámbrica para entrar, y elige Vincular dispositivo con código. Deja esa pantalla abierta y escribe aquí las seis cifras. Solo se hace una vez.',
};

// The menus of those with Android 11 or less, by the title that the step has in the others
const OLD = {
  'Entra en Sistema': {
    title: 'Entra en Preferencias del dispositivo',
    screen: list('Ajustes', ['Red e Internet', 'Cuentas', 'Aplicaciones', 'Preferencias del dispositivo'], 3),
    text: 'Suele estar al final de la lista.',
  },
  'Entra en Información': { screen: list('Preferencias del dispositivo', ['Información', 'Fecha y hora', 'Idioma', 'Sonido'], 0) },
  'Pulsa OK siete veces sobre Número de compilación': {
    title: 'Pulsa OK siete veces sobre Compilación',
    screen: list('Información', ['Nombre del dispositivo', 'Versión', 'Compilación'], 2, '<em class="g-seven"></em>')
      + '<div class="g-toast">Ya eres desarrollador</div>',
  },
  'Vuelve atrás y entra en Opciones para desarrolladores': {
    screen: list('Preferencias del dispositivo', ['Información', 'Fecha y hora', 'Idioma', 'Opciones para desarrolladores'], 3),
  },
  'Activa la depuración': {
    screen: list('Opciones para desarrolladores', ['Permanecer activo', 'Depuración ADB'], 1, '<em class="g-on"></em>'),
    text: 'Se llama Depuración ADB o Depuración USB. Permite que este ordenador instale las fotos. Si la tele pide confirmarlo, acepta.',
  },
  'Instala y acepta en la tele': {
    text: 'Pulsa Instalar aquí y mira la tele: pregunta si confía en este ordenador. Marca Permitir siempre y acepta con el mando.',
  },
};

const VISITS = [
  {
    title: 'Antes de que lleguen', key: '',
    screen: `<div class="g-card"><b>Invitados</b><div class="g-faces"><i class="on">A</i><i class="on">M</i><i class="on">J</i><i>P</i></div><p><span>17:00</span> a <span>22:00</span></p></div>`,
    text: 'Pulsa Invitados y elige quién viene. Si ya han llegado, empieza al momento. Si vienen más tarde, di de qué hora a qué hora, y empieza solo.',
  },
  {
    title: 'Mientras están', key: '',
    screen: scene('beach', CAPTION),
    text: 'En todas las fotos sale alguno de ellos. No se repite ninguna mientras queden otras, y en Auto se reparten hasta la hora de irse.',
  },
  {
    title: 'Con el mando de la tele', key: 'arrows',
    screen: scene('snow', '<div class="g-text"><b>La Molina</b>Enero de 2012</div>'),
    text: 'Izquierda y derecha cambian de foto. Arriba abre los ajustes. Abajo hace que esa foto no vuelva a salir, y con OK lo puedes deshacer.',
  },
  {
    title: 'Si les gusta una foto', key: 'ok',
    screen: scene('garden', `<div class="g-take"><b>Guardada</b></div>`),
    text: 'Pulsa OK y se guarda para ellos. También la encuentran en su móvil, en Guardadas.',
  },
  {
    title: 'Para tenerlas en el móvil', key: 'ok', twice: true,
    screen: scene('beach', `<div class="g-take large">${CODE}<b>Ver y descargar las fotos</b></div>`),
    text: 'Pulsa OK dos veces seguidas y sale un código durante veinte segundos. Lo escanean con el wifi de casa y eligen cuáles descargar. En Móviles y otras pantallas decides si buscan entre todas las suyas o solo entre las guardadas.',
  },
  {
    title: 'Desde el móvil', key: '',
    screen: `<div class="g-phone">${scene('snow')}<span></span></div>`,
    text: 'Ven lo mismo que en la tele y vuelven a fotos anteriores sin cambiarla. Tienen a mano las guardadas y el buscador, y descargan las que quieran.',
  },
  {
    title: 'Cuando se van', key: '',
    screen: scene('garden', '<div class="g-text"><b>En casa</b>Mayo de 2019</div>'),
    text: 'A la hora que pusiste vuelven a salir los de casa. Si se van antes, pulsa Ya se han ido. En sus móviles solo quedan las guardadas, hasta la mañana siguiente.',
  },
];

// The website where Cast is registered, with the names it uses, which are in English
const web = (title, rows) => `<div class="g-web"><div class="g-bar">cast.google.com/publish</div><b>${title}</b>${rows.map(([kind, text, more = '']) =>
  `<div class="g-${kind}">${text}${more ? `<span>${more}</span>` : ''}</div>`).join('')}</div>`;
const CONSOLE = 'https://cast.google.com/publish/';
const CAST = [
  {
    title: 'Mira si te interesa', key: '',
    screen: '<div class="g-phone"><div class="g-notice"><b>Facefinder</b>Playa de Pals<p>&#9664;&#9664;&nbsp;&nbsp;&nbsp;&#10073;&#10073;&nbsp;&nbsp;&nbsp;&#9654;&#9654;</p></div></div>',
    text: 'Los móviles Android de casa muestran un aviso para pasar las fotos sin abrir nada. Todo lo demás ya funciona sin esto. Hacen falta una cuenta de Google, 5 $ que se pagan una sola vez y media hora. Google no devuelve ese dinero.',
    note: 'Está en pruebas: puede que en tu tele no funcione. Si solo quieres controlarla desde el móvil, abre los ajustes con el código que sale en la tele.',
  },
  {
    title: 'Crea la cuenta de desarrollador', key: '', link: true,
    screen: web('Google Cast SDK Developer Console', [['line', 'Cuenta de desarrollador'], ['line', 'Pago único', '5 $'], ['press', 'Continuar']]),
    text: 'Entra con tu cuenta de Google, acepta las condiciones y paga. Google puede tardar hasta dos días en activarla. Cuando lo haga, sigue aquí.',
  },
  {
    title: 'Crea la aplicación', key: '', link: true,
    screen: web('New Receiver Application', [['line', 'Custom Receiver'], ['press', 'Styled Media Receiver']]),
    text: 'Pulsa Add new application y después Styled Media Receiver, que es el que no necesita una web propia.',
  },
  {
    title: 'Rellena estos dos datos', key: '', copy: [['Name', 'Facefinder'], ['Package Name', 'es.facefinder.tv']],
    screen: web('New Styled Media Receiver', [['line', 'Name', 'Facefinder'], ['line', 'Guest Mode', 'sin marcar'], ['line', 'Package Name', 'es.facefinder.tv'], ['press', 'Save']]),
    text: 'Copia cada uno en su casilla. Desmarca Guest Mode, deja lo demás como está y pulsa Save.',
    note: 'No pulses Publish. No hace falta: así solo funciona en tus teles.',
  },
  {
    title: 'Copia el código de la aplicación', key: '', code: true,
    screen: web('Congratulations!', [['line', 'Application ID', '1A2B3C4D'], ['line', 'Status', 'Unpublished']]),
    text: 'Es el Application ID, de 8 letras y números. También sale en la página principal. No es una contraseña.',
  },
  {
    title: 'Registra tu tele', key: '', link: true, serial: true,
    screen: web('Add Cast Receiver Device', [['line', 'Serial Number', 'aBc12dEf34GhI56jKl78'], ['line', 'Description', 'Tele del salón'], ['press', 'OK']]),
    text: 'En la página principal, pulsa Add new device. Pega el número de serie de Cast, que no es el de la pegatina de la tele, ponle un nombre y pulsa OK.',
  },
  {
    title: 'Espera, reinicia la tele y comprueba', key: '', check: true,
    screen: list('Encendido', ['Apagar', 'Reiniciar'], 1),
    text: 'Pasados unos 15 minutos, mantén pulsado el botón de encendido del mando y elige Reiniciar. Cuando se encienda, pulsa Comprobar.',
  },
];

const REMOTE = `<div class="g-remote" aria-hidden="true"><i data-key="gear"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3.2"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.2 2.2M16.2 16.2l2.2 2.2M5.6 18.4l2.2-2.2M16.2 7.8l2.2-2.2"/></svg></i>
  <div><i data-key="arrows">&#9650;</i><i data-key="arrows">&#9664;</i><i data-key="ok">OK</i><i data-key="arrows">&#9654;</i><i data-key="arrows">&#9660;</i></div>
  <i data-key="back">Atrás</i></div>`;

export function openGuide(name, { api = '', ip = '', cast = '', pair = false, from = 0, old = false, onDone = () => {} } = {}) {
  const steps = { television: TELEVISION, cast: CAST }[name] || VISITS;
  const box = document.body.appendChild(document.createElement('dialog'));
  box.className = 'guide';
  let at = 0, address = ip, found = null, busy = false, said = '', installed = false, shut = false, serial = null, copied = '';
  let pairing = pair, code = '', port = '';
  if (pair) at = steps.findIndex((step) => step.install);
  else at = from;

  const post = (path, value, more = {}) => fetch(`${api}/${path}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value, ...more }),
  }).then((answer) => { if (!answer.ok) throw new Error(path); return answer.json(); });

  function finder() {
    const some = found && found.length;
    return `<div class="g-find">${busy ? '<p role="status">Buscando en el wifi de casa…</p>' : some
      ? `<p>${some > 1 ? 'Hay varias. Elige la tuya.' : `He encontrado ${found[0].name ? `«${safe(found[0].name)}»` : 'una tele'}.`}</p><div class="row">${found.map((one) =>
        `<button class="chip ${one.ip === address ? 'on' : ''}" data-tv="${safe(one.ip)}" aria-pressed="${one.ip === address}">${safe(one.name || `Tele ${one.ip}`)}${one.known ? ', ya añadida' : ''}</button>`).join('')}</div>`
      : found ? `<p role="status">No encuentro ninguna tele. Tiene que estar encendida, en la misma red que este ordenador y ser Android TV.<i class="info" tabindex="0" role="button" aria-label="Cómo comprobarlo" data-tip="${CHECK}">${INFO}</i></p>` : ''}
      ${busy ? '' : `<button class="btn ${some ? '' : 'main'}" data-go="find">${found ? 'Buscar otra vez' : 'Buscar la tele'}</button>`}
      <details ${found && !some ? 'open' : ''}><summary>Escribir su dirección a mano</summary>
        <div class="g-tv small"><div class="g-screen">${list('Red e Internet', ['Casa', 'Dirección IP'], 1, '<em>192.168.1.20</em>')}</div></div>
        <p>En la tele: Ajustes, Red e Internet, tu wifi. Copia el número que pone en Dirección IP.</p>
        <input class="field" value="${safe(address)}" placeholder="192.168.1.20" inputmode="decimal" aria-label="Dirección IP de la tele"></details></div>`;
  }

  const copy = (label, value) => `<div class="row g-copy"><span>${label}</span><b>${safe(value)}</b><button class="btn" data-copy="${safe(value)}">${copied === value ? 'Copiado' : 'Copiar'}</button></div>`;

  // What each step to set Cast up needs, besides reading
  function casting(step) {
    const parts = [];
    if (step.copy) parts.push(...step.copy.map(([label, value]) => copy(label, value)));
    if (step.link) parts.push(`<a class="btn" href="${CONSOLE}" target="_blank" rel="noopener">Abrir la web de Google Cast</a>`);
    if (step.code) parts.push(`<div class="row"><input class="field" data-code value="${safe(cast)}" maxlength="12" placeholder="1A2B3C4D" autocomplete="off" spellcheck="false" aria-label="Application ID"><button class="btn main" data-go="code">Guardar</button></div>`);
    if (step.serial) {
      parts.push(serial ? copy('Número de serie', serial) : `<button class="btn" data-go="serial" ${busy ? 'disabled' : ''}>Leer el número de mi tele</button>`);
      if (serial === '') parts.push('<p>No lo he podido leer solo. Si la tele ha abierto la pantalla de Google Cast, cópialo de allí. Si no, búscalo en Ajustes, Preferencias del dispositivo o Sistema, Google Cast, Número de serie. Distingue mayúsculas y minúsculas.</p>');
    }
    if (step.check) parts.push(cast ? `<button class="btn" data-go="check" ${busy ? 'disabled' : ''}>Comprobar</button>` : '<p>Falta guardar el código de la aplicación, dos pasos atrás.</p>');
    if (step.note) parts.push(`<p class="g-note">${step.note}</p>`);
    if (said) parts.push(`<p role="status">${safe(said)}</p>`);
    return parts.length ? `<div class="g-find g-cast">${parts.join('')}</div>` : '';
  }

  async function ask(path, value, busySaying) {
    busy = true;
    said = busySaying;
    draw();
    const answer = await post(path, value).catch(() => ({ problem: 'No se ha podido. Vuelve a intentarlo.' }));
    busy = false;
    said = answer.problem || '';
    return answer;
  }

  async function saveCode() {
    const code = box.querySelector('[data-code]').value.trim().toUpperCase();
    if (!/^[0-9A-F]{8}$/.test(code)) { cast = code; said = 'El código tiene 8 letras y números, como 1A2B3C4D.'; draw(); return; }
    cast = code;
    await ask('cast', code, 'Guardando…');
    said = 'Guardado.';  // the television does not know it yet, whatever it says
    if (box.isConnected) draw();
  }

  async function readSerial() {
    const answer = await ask('cast/serial', '', 'Leyéndolo. La tele abre sola la pantalla de Google Cast.');
    if (!answer.problem) serial = answer.serial;
    if (box.isConnected) draw();
  }

  async function check() {
    const answer = await ask('cast', cast, 'Preguntando a la tele…');
    if (!answer.problem) said = answer.ready ? 'La tele ya la reconoce. En los ajustes, La tele y los móviles, Más opciones, tienes Probar en la tele.' : 'La tele todavía no la reconoce. Espera un poco más y reiníciala. Si sigue igual, repasa el número de serie.';
    if (box.isConnected) draw();
  }

  const pairer = () => `<div class="g-find"><div class="row"><input class="field" data-pair value="${safe(code)}" placeholder="123456" maxlength="7" inputmode="numeric" autocomplete="off" aria-label="Código de la tele">
    <button class="btn main" data-go="pair" ${busy ? 'disabled' : ''}>Vincular</button></div><p role="status">${safe(said)}</p>
    <details ${port ? 'open' : ''}><summary>Si no funciona</summary><p>Debajo del código, la tele pone su dirección. Escribe aquí el número que va detrás de los dos puntos.</p>
    <input class="field" data-port value="${safe(port)}" placeholder="37123" maxlength="5" inputmode="numeric" autocomplete="off" aria-label="Puerto de la tele"></details></div>`;

  function draw() {
    const isOld = old || (found || []).some((one) => one.ip === address && one.old);
    const own = isOld && steps === TELEVISION ? { ...steps[at], ...OLD[steps[at].title] } : steps[at];
    const step = pairing && steps[at].install ? PAIR : own, last = at === steps.length - 1;
    const waits = (step.find && !address) || step.pair || (step.install && !installed);
    box.innerHTML = `<header><span>${at + 1} de ${steps.length}</span><span class="g-steps">${steps.map((_, i) => `<i class="${i <= at ? 'on' : ''}"></i>`).join('')}</span><button class="btn plain" data-go="close">Cerrar</button></header>
      <div class="g-body">${step.find ? '' : `<div class="g-scene"><div class="g-tv"><div class="g-screen">${step.screen}</div></div>${step.key ? REMOTE : ''}</div>`}
      <h2 tabindex="-1">${step.title}</h2>${step.text ? `<p>${step.text}</p>` : ''}${step.find ? finder() : ''}${step.pair ? pairer() : ''}${steps === CAST ? casting(step) : ''}
      ${step.install ? `<div class="row"><button class="btn ${installed || shut ? '' : 'main'}" data-go="install" ${busy ? 'disabled' : ''}>${installed ? 'Volver a instalar' : 'Instalar'}</button>${shut ? `<button class="btn main" data-go="allow" ${busy ? 'disabled' : ''}>Dar permiso</button>` : ''}<p role="status">${safe(said)}</p></div>` : ''}</div>
      <footer>${at ? '<button class="btn" data-go="back">Atrás</button>' : ''}
      ${waits ? '' : `<button class="btn main push" data-go="${last ? 'close' : 'next'}">${last ? 'Entendido' : 'Siguiente'}</button>`}</footer>`;
    box.querySelectorAll(`[data-key="${step.key}"]`).forEach((key) => key.classList.add('press', ...(step.often ? ['often'] : step.twice ? ['twice'] : [])));
  }

  function go(to) {
    at = to;
    said = '';
    draw();
    if (steps[at].find && !found && !busy) find();
    box.scrollTop = 0;
    box.querySelector('h2').focus();
  }

  async function find() {
    busy = true;
    draw();
    found = await post('tv/find').catch(() => []);
    busy = false;
    const fresh = found.filter((one) => !one.known);
    if (found.length === 1 || fresh.length === 1) address = (fresh[0] || found[0]).ip;
    else if (found.length && !found.some((one) => one.ip === address)) address = '';
    if (box.isConnected) draw();
  }

  async function install(more = {}) {
    busy = true;
    said = more.code ? 'Vinculando. Puede tardar un minuto. No cierres el código en la tele.' : 'Conectando. Mira la tele, que puede preguntar.';
    draw();
    const answer = await post('tv', address, more).catch(() => ({ problem: 'No se ha podido. Vuelve a intentarlo.' }));
    busy = false;
    installed = !answer.problem;
    shut = Boolean(answer.allow);
    said = answer.pair && !more.code ? '' : answer.problem || '';
    pairing = Boolean(answer.pair);
    if (!box.isConnected) return;
    if (installed) go(at + 1);
    else draw();
  }

  // Windows may keep the television out: it asks, and then it is tried again
  async function allow() {
    const answer = await ask('tv/allow', '', 'Windows va a preguntar. Pulsa «Sí».');
    if (!box.isConnected) return;
    if (answer.problem) draw();
    else install();
  }

  function enter() {
    code = box.querySelector('[data-pair]').value.replace(/\s/g, '');
    port = box.querySelector('[data-port]').value.trim();
    if (!/^\d{6}$/.test(code)) { said = 'El código son seis cifras.'; draw(); return; }
    install({ code, port: Number(port) || null });
  }

  box.addEventListener('click', (event) => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.dataset.copy) { navigator.clipboard.writeText(button.dataset.copy).then(() => { copied = button.dataset.copy; draw(); }).catch(() => {}); return; }
    if (button.dataset.tv) { address = button.dataset.tv; draw(); box.querySelector('h2').focus(); return; }
    const { go: action } = button.dataset;
    if (action === 'close') box.close();
    else if (action === 'next') go(at + 1);
    else if (action === 'back' && pairing && steps[at].install) { pairing = false; said = ''; draw(); }
    else if (action === 'back') go(at - 1);
    else if (action === 'find') find();
    else if (action === 'install') install();
    else if (action === 'allow') allow();
    else if (action === 'pair') enter();
    else if (action === 'code') saveCode();
    else if (action === 'serial') readSerial();
    else if (action === 'check') check();
  });
  box.addEventListener('change', ({ target }) => {
    if (!target.matches('.field') || target.matches('[data-code], [data-pair], [data-port]')) return;
    address = target.value.trim();
    draw();
  });
  box.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && event.target.matches('[data-pair], [data-port]') && !busy) enter();
    if (event.target.matches('input')) return;
    const button = box.querySelector(event.key === 'ArrowRight' ? '[data-go="next"]' : event.key === 'ArrowLeft' ? '[data-go="back"]' : 'none');
    if (button) button.click();
  });
  box.addEventListener('close', () => { box.remove(); onDone(installed); });
  draw();
  dressed.then(() => { box.showModal(); box.querySelector('h2').focus(); });
}
