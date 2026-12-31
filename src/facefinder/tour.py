"""The tutorial: every screen, drawn with all its buttons, and what each of them is for."""

import re
from html import escape

from nicegui import ui

from .shell import OTHERS, TABS, Library, button, html, icon, page

# Drawn, and not photographed, so that there is no photo of anybody in it. Each data-t is the number
# of a button, and has its line in the list of the screen, in that order.


def _btn(text: str, number: int = 0, kind: str = "", image: str = "") -> str:
    mark = f' data-t="{number}"' if number else ""
    label = f"{icon(image) if image else ''}{'' if kind.startswith('only') else text}"
    return f'<span class="btn {kind}"{mark}><span class="label">{label}</span></span>'


def _switch(options: str, number: int) -> str:
    first, *rest = options.split("|")
    others = "".join(f"<span>{option}</span>" for option in rest)
    return (
        f'<span class="t-switch" data-t="{number}"><span class="on">{first}</span>{others}</span>'
    )


def _photo(kind: str = "beach", more: str = "", style: str = "") -> str:
    scene = f'<div class="g-photo {kind}"><i></i><i></i><i></i><i></i></div>'
    return f'<div class="t-photo" style="{style}">{scene}{more}</div>'


def _face(shade: int, name: str = "", number: int = 0) -> str:
    mark = f' data-t="{number}"' if number else ""
    below = f"<b>{name}</b>" if name else ""
    return f'<span class="t-who"{mark}><i class="t-face s{shade}"></i>{below}</span>'


def _fold(name: str, amount: int, number: int = 0) -> str:
    mark = f' data-t="{number}"' if number else ""
    return f'<span class="btn"{mark}>{name} <small>{amount}</small> {icon("down")}</span>'


def _field(text: str, number: int, more: str = "", width: str = "60%") -> str:
    return (
        f'<div class="t-field" style="width:{width}" data-t="{number}">{icon("search")}'
        f"<span>{text}</span>{more}</div>"
    )


def _line(name: str, value: str, number: int = 0, small: str = "") -> str:
    mark = f' data-t="{number}"' if number else ""
    below = f"<small>{small}</small>" if small else ""
    return f'<div class="t-line"{mark}><span><b>{name}</b>{below}</span>{value}</div>'


def _bar(here: str = "", numbers: bool = False) -> str:
    def mark(number: int) -> str:
        return f' data-t="{number}"' if numbers else ""

    names = "".join(
        f'<span class="{"on" if name == here else ""}">{icon(image)}{name}</span>'
        for name, _, image in TABS
    )
    (devices, _, one), (settings, _, gear) = OTHERS
    return (
        f'<div class="t-rail"><b>Facefinder</b><div class="t-tabs"{mark(2)}>{names}</div>'
        f'<div class="t-tabs last"><span class="{"on" if here == devices else ""}">{icon(one)}'
        f'{devices}</span><span class="{"on" if here == settings else ""}"{mark(5)}>{icon(gear)}'
        f'{settings}</span></div><span class="t-status"{mark(3)}><i></i>240 sin procesar</span></div>'
        '<div class="t-top">'
        + (f'<span class="btn"{mark(1)}>{icon("left")} Volver</span>' if numbers else "")
        + f'<span class="btn push"{mark(4)}><span class="label">{icon("tv")} En directo</span></span>'
        "</div>"
    )


def _row(*parts: str, style: str = "") -> str:
    return f'<div class="row" style="{style}">{"".join(parts)}</div>'


YEARS = "".join(f'<i style="--n:{h}"></i>' for h in (30, 12, 34, 60, 38, 46, 90, 72, 24, 55, 40))
PHOTOS = _row(*map(_photo, ("snow", "garden", "beach")), style="margin-top:14px")
VALUE = f'<span class="mute">{{}} {icon("down")}</span>'

TICK = icon("check")

SCREENS: tuple[tuple[str, str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "El menú",
        "Está en todas las páginas.",
        _bar("Fotos", numbers=True) + "<h1>¿A quién buscas?</h1>" + PHOTOS,
        (
            ("Volver", "A la página anterior, donde la dejaste."),
            ("Las partes", "Buscar, poner nombres, los viajes, el mapa y la tele. Con las fotos en la tele, debajo sale la de ahora."),
            ("Sin procesar", "Cuántas fotos faltan por mirar. Púlsalo para empezar o pausar."),
            ("En directo", "La foto que abras sale en la tele al momento, hasta que lo apagues."),
            ("Ajustes", "Los ajustes del programa, la ayuda y este tutorial."),
        ),
    ),
    (
        "Fotos",
        "Para encontrar cualquier foto.",
        _bar("Fotos")
        + _field("Busca: nieve, Nochebuena 2023, un nombre…", 1, f'<span class="push" data-t="2">{icon("camera")}</span>')
        + "<h1 style='margin-top:26px'>¿A quién buscas?</h1>"
        + _row(_fold("Los de casa", 4, 5), _fold("Primos", 6), _fold("Los demás", 20), style="margin-top:16px")
        + f'<div class="t-years" data-t="6">{YEARS}</div>'
        + _row(
            _switch("Con personas|Todas", 7),
            f'<span class="btn push" data-t="3"><span class="label">{icon("order")} Más recientes</span></span>',
            _btn("", 4, "only", "filter"),
            style="margin-top:22px",
        )
        + _row(
            _photo("snow", '<span class="t-check" data-t="9"></span>').replace("<div", '<div data-t="8"', 1),
            _photo("garden"),
            _photo("beach"),
            style="margin-top:14px",
        ),
        (
            ("Buscar", "Escribe un nombre, un sitio, un año o lo que se ve en la foto. O todo junto: «Ana nieve 2015»."),
            ("La cámara", "Busca a alguien a partir de una foto suya."),
            ("El orden", "Las más recientes o las más antiguas primero."),
            ("Filtros", "Solo fotos o vídeos, un mes, la edad que tenían, o que no salga nadie más."),
            ("Las personas", "Abre un grupo y toca las caras. Con varias, salen las fotos donde están juntas."),
            ("Los años", "Siempre a la derecha. Toca uno, o arrastra para elegir varios."),
            ("Con personas o todas", "«Todas» incluye los paisajes y las fotos sin caras."),
            ("Una foto", "Tócala para verla grande."),
            ("El círculo", "Marca varias fotos. Abajo salen las opciones: ponerlas en la tele, copiarlas a una carpeta, no sacarlas en la tele o pasarlas a un viaje."),
        ),
    ),
    (
        "Una foto abierta",
        "Con las flechas del teclado también pasas de una a otra.",
        '<div class="t-dark"><div>'
        + _photo(
            "beach",
            '<span class="t-box" data-t="2"></span>'
            f'<span class="t-side" data-t="1">{icon("right")}</span>',
            "width:100%;aspect-ratio:4/3",
        )
        + "</div><aside>"
        + _btn("", 9, "only", "close")
        + "<h2>Quién sale</h2>"
        + _row(_face(1), "<b>Ana</b>")
        + _row(_face(2), "<b>Luis</b>")
        + "<h2>Esta foto</h2>"
        + _btn("Poner en la cola de la tele", 3, "", "queue")
        + _btn("No sacar en la tele", 4, "", "eye-off")
        + _btn("Pasar a un viaje", 5, "", "trip")
        + "<h2>Archivo</h2>"
        + _btn("Mostrar en la carpeta", 6, "", "folder")
        + "<h2>Dónde está</h2>"
        + f'<p class="mute" data-t="7">{icon("cloud")} En el otro ordenador</p>'
        + _btn("Guardar una copia aquí", 8, "", "download")
        + "</aside></div>",
        (
            ("Las flechas", "La foto anterior y la siguiente."),
            ("Una cara", "Tócala, en la foto o en la lista, para decir quién es o corregirlo."),
            ("Poner en la cola de la tele", "Sale en la tele después de la que se ve ahora."),
            ("No sacar en la tele", "No vuelve a salir allí. La foto no se borra."),
            ("Pasar a un viaje", "La añade a un viaje, o crea uno con ella."),
            ("Mostrar en la carpeta", "Abre la carpeta donde está el archivo."),
            ("La nube", "La foto está en otro ordenador de la casa. Tachada, ahora no está conectado."),
            ("Guardar una copia aquí", "Trae la foto entera a este ordenador."),
            ("Cerrar", "Vuelve a la lista. También con Esc."),
        ),
    ),
    (
        "Personas",
        "Facefinder junta las caras que se parecen. Tú dices quién es cada una.",
        _bar("Personas")
        + _row("<h1>Personas</h1>", _btn("", 1, "only push", "more"))
        + _field("Busca a alguien", 2, width="40%")
        + _row(_fold("Los de casa", 4, 3), _fold("Primos", 6), _fold("Los demás", 20), style="margin-top:16px")
        + "<h2>13 personas por nombrar</h2>"
        + '<div class="row t-cards">'
        + "<div>" + _row(*(_face(3) for _ in range(4)))
        + '<span class="t-input" data-t="4">¿Quién es?</span>'
        + _row("<small>24 fotos</small>", '<b class="push" data-t="5">No me interesa</b>') + "</div>"
        + "<div>" + _row(*(_face(4) for _ in range(4)))
        + '<span class="t-input">¿Quién es?</span>'
        + _row("<small>19 fotos</small>", '<b class="push">No me interesa</b>') + "</div></div>",
        (
            ("Los tres puntos", "Crear un grupo, como «Primos», y ordenarlos. Al lado, «Poner nombres» baja a los que faltan."),
            ("Buscar", "Encuentra a alguien por su nombre."),
            ("Los grupos", "Ábrelos para ver a su gente. Toca una cara para ir a su página, o usa el botón derecho para cambiarla de grupo."),
            ("¿Quién es?", "Escribe el nombre. Si ya existe, se unen. Empieza por la familia: cada nombre ayuda con los demás."),
            ("No me interesa", "Para desconocidos. Deja de preguntarte por esa cara."),
        ),
    ),
    (
        "Una persona",
        "Todas sus caras, para revisarlas.",
        _bar("Personas")
        + _row(
            _face(1, "", 1).replace("t-who", "t-who large"),
            '<h1 data-t="2">Ana</h1>',
            _btn("Ver sus fotos", 3, "main push"),
            _btn("", 4, "only", "more"),
        )
        + _row(*(_face(1, year) for year in ("2008", "2012", "2016", "2020")), style="margin-top:20px")
        + _row(
            "<span>Toca las caras que no sean de Ana.</span>",
            _switch("Por año|Las dudosas primero", 5).replace("t-switch", "t-switch push"),
            style="margin-top:20px",
        )
        + _row(_face(1), _face(1), _face(2, "", 6), _face(1), _face(1), style="margin-top:14px"),
        (
            ("La portada", "Elige la cara que la representa."),
            ("El nombre", "Púlsalo para cambiarlo. Al lado se pone la fecha de nacimiento, y las fotos dicen qué edad tenía."),
            ("Ver sus fotos", "Todas las fotos donde sale."),
            ("Los tres puntos", "Unirla con otra que es la misma, cambiarla de grupo u ocultarla."),
            ("Las dudosas primero", "Pone delante las caras en las que puede haberse equivocado."),
            ("Una cara que no es suya", "Tócala y di de quién es. Lo que dices tú no lo cambia nunca."),
        ),
    ),
    (
        "Viajes",
        "Salen solos, por la fecha y el sitio de las fotos.",
        _bar("Viajes")
        + _field("Busca: nieve, Roma, 2019, un nombre…", 1)
        + _row(
            "<h1>Viajes</h1>",
            _switch("Por años|Los más importantes", 2),
            _btn("Crear un viaje", 3, "push"),
            style="margin-top:22px",
        )
        + _row(_btn("Quién fue", 4), '<span class="chip" data-t="5">Nieve</span><span class="chip">Playa</span>', style="margin-top:16px")
        + '<div class="row" style="margin-top:22px"><div data-t="6">'
        + _photo("snow", '<span class="t-year">2018</span>') + "<b>La Molina con Primos</b></div>"
        + "<div>" + _photo("beach", '<span class="t-year">2016</span>') + "<b>Playa de Pals</b></div></div>",
        (
            ("Buscar", "Por sitio, año, persona o lo que se ve."),
            ("Por años o los más importantes", "Los importantes son los de más días y más fotos."),
            ("Crear un viaje", "Con las fechas que tú digas."),
            ("Quién fue", "Solo los viajes donde estaban esas personas."),
            ("Las etiquetas", "Solo los de un tipo, como nieve o playa."),
            ("Un viaje", "Ábrelo para ver sus fotos día a día."),
        ),
    ),
    (
        "Un viaje",
        "Sus fotos, por días.",
        _bar("Viajes")
        + _row(
            "<h1>La Molina</h1>",
            _btn("Cambiar el nombre", 1, "plain push"),
            _btn("Poner en la cola de la tele", 2, "main", "queue"),
            _btn("", 3, "only", "more"),
        )
        + _row('<span class="chip">Viaje</span><span class="chip">Nieve</span>', _btn("Cambiar etiquetas", 4, "plain"), style="margin-top:14px")
        + _row(_face(1, "Ana", 5), _face(2, "Luis"), _face(3, "Marta"), _face(4, "Pablo"), style="margin-top:14px")
        + "<h2>28 de diciembre</h2>" + PHOTOS,
        (
            ("Cambiar el nombre", "El que tú quieras, con las fechas igual."),
            ("Poner en la cola de la tele", "Enseña el viaje en la tele, foto a foto."),
            ("Los tres puntos", "Dejar solo este viaje en el salvapantallas, copiarlo a una carpeta o a un disco, o decir que no es un viaje."),
            ("Cambiar etiquetas", "Para encontrarlo después por tipo."),
            ("Quién fue", "Toca una cara para ir a su página."),
        ),
    ),
    (
        "Mapa",
        "Las fotos que guardan dónde se hicieron, como casi todas las del móvil.",
        _bar("Mapa")
        + _field("Ir a un lugar", 1)
        + '<div class="t-two" style="margin-top:22px"><div class="t-map"><span class="t-zoom" data-t="2">+<br>&minus;</span>'
        + '<span class="t-pin" style="left:62%;top:30%" data-t="3">' + _photo("snow") + "<em>12</em></span>"
        + '<span class="t-pin" style="left:36%;top:52%">' + _photo("beach") + "<em>48</em></span></div>"
        + '<div><h1>Mapa</h1><h2 data-t="4" style="width:max-content">En esta zona</h2><div class="t-next">'
        + "".join(map(_photo, ("snow", "garden", "beach", "snow"))) + "</div></div></div>",
        (
            ("Ir a un lugar", "Escribe una ciudad y el mapa va allí."),
            ("Acercar y alejar", "También con la rueda del ratón."),
            ("Un montón de fotos", "El número dice cuántas hay. Púlsalo para acercarte."),
            ("En esta zona", "Al lado salen las fotos de lo que se ve en el mapa."),
        ),
    ),
    (
        "Salvapantallas",
        "Lo que está saliendo en la tele, y lo que viene.",
        _bar("Salvapantallas")
        + '<div class="t-two"><div>'
        + _photo("beach", f'<span class="t-away" data-t="1">{icon("close")}</span>', "width:100%;aspect-ratio:16/9")
        + _row(
            "<b>Agosto de 2016</b>",
            _btn("", 2, "only push", "save"),
            _btn("", 3, "only", "previous"),
            _btn("", 4, "only", "pause"),
            _btn("", 0, "only", "next"),
            _btn("Poner en la tele", 5, "main"),
            style="margin-top:14px",
        )
        + _row("<b>Quién sale</b>", "<span>Salen los de casa.</span>", _btn("Invitados", 7, "main push"), style="margin-top:26px")
        + "</div><div><h2 style='margin-top:0'>A continuación</h2>"
        + '<div class="t-queue" data-t="6">'
        + "".join(
            f"<div>{_photo(kind)}<b>{place}</b></div>"
            for kind, place in (("snow", "Alp"), ("garden", "Barcelona"), ("beach", "Pals"))
        )
        + "</div>"
        + _row('<span class="t-qr" data-t="8"></span>', "<b>Desde el móvil</b>", style="margin-top:26px")
        + _btn("Apagar el salvapantallas", 9, "", "power")
        + "</div></div>",
        (
            ("La cruz", "Quita esta foto de la tele y no vuelve a salir allí. Se puede deshacer."),
            ("Guardar", "La aparta para dársela a los invitados."),
            ("Anterior y siguiente", "Cambian la foto en la tele."),
            ("Pausa", "Deja quieta la foto que se ve."),
            ("Poner en la tele", "Las fotos salen ya, sin esperar a que la tele esté sin usar."),
            ("A continuación", "Las siguientes fotos. Con la cruz quitas una antes de que salga."),
            ("Invitados", "Di quién viene y solo salen fotos suyas."),
            ("El código", "Escanéalo para manejar todo esto desde el móvil, con el wifi de casa."),
            ("Apagar el salvapantallas", "La tele vuelve a lo suyo hasta que lo enciendas."),
        ),
    ),
    (
        "Los ajustes de la tele",
        "Debajo, en Salvapantallas. Cada línea se abre al pulsarla y se guarda sola.",
        _bar("Salvapantallas")
        + "<h1>Ajustes</h1><h2>Quién y qué sale</h2>"
        + _line("Qué sale", VALUE.format("Con personas"), 1)
        + _line("Los de casa", VALUE.format("Ana, Luis"), 2)
        + _line("Quién no sale nunca", VALUE.format("Nadie"), 3)
        + _line("Años", VALUE.format("Todos"), 4)
        + _line("Viajes", VALUE.format("Todas las fotos"), 5)
        + _btn("Más opciones", 6, "plain", "down")
        + "<h2>Cómo se ve</h2>"
        + _line("Cada foto", VALUE.format("1 min"), 7)
        + _line("Vídeos", VALUE.format("Sin sonido"), 8)
        + _line("Texto en la foto", VALUE.format("Lugar, fecha"), 9)
        + "<h2>Cuando hay invitados</h2>"
        + _line("Qué pueden buscar en el móvil", VALUE.format("Solo las guardadas"), 10)
        + "<h2>La tele y los móviles</h2>"
        + _line("En qué tele", VALUE.format("Salón"), 11)
        + _line("Móviles y otras pantallas", VALUE.format("Solo ver"), 12)
        + _line("PIN para el móvil", VALUE.format("No"), 13),
        (
            ("Qué sale", "Solo fotos con personas, también alguna del sitio, o todas."),
            ("Los de casa", "Quienes salen cuando no hay invitados. Es el mismo grupo que en Personas."),
            ("Quién no sale nunca", "Ninguna foto donde aparezca, tampoco con invitados."),
            ("Años", "Todos, o los que elijas."),
            ("Viajes", "Todas las fotos, o solo las de los viajes que elijas."),
            ("Más opciones", "Lo que casi nunca hace falta, como las carpetas o las fotos que quitaste."),
            ("Cada foto", "Cuánto dura. En «Auto» se reparten hasta que se van los invitados."),
            ("Vídeos", "Si salen, y con cuánto volumen."),
            ("Texto en la foto", "Lo que se lee en una esquina: el lugar, la fecha, quién sale."),
            ("Qué pueden buscar en el móvil", "Solo las fotos que guardes con OK, o todas en las que salgan."),
            ("En qué tele", "Añadir otra, cambiarle el nombre, y cuándo empiezan las fotos y se apaga."),
            ("Móviles y otras pantallas", "Si las otras pantallas solo miran, o también cambian la foto."),
            ("PIN para el móvil", "Cada móvil lo escribe una vez. Así no cambia los ajustes cualquiera."),
        ),
    ),
    (
        "Invitados",
        "Mientras están, solo salen fotos con alguno de ellos.",
        '<div class="t-ask"><h1>Invitados</h1><h2>Quién viene</h2>'
        + _row(_fold("Los de casa", 4), _fold("Primos", 6, 1), _fold("Los demás", 20))
        + "<h2>Cuándo</h2>"
        + _row(_switch("Ya están aquí|Vienen más tarde", 2), '<span data-t="3">Se van a las <span class="t-input">22:00</span></span>')
        + "<h2>Mientras estén</h2>"
        + _line("Qué sale", _switch("Solo personas|Con paisajes", 4))
        + _line("Vídeos", _switch("No|Sin sonido|Bajo|Medio|Alto", 5))
        + _line("Cada foto", _switch("Auto|15 s|30 s|1 min", 6))
        + _row(_btn("Ver los pasos", 7, "plain"), _btn("Cancelar", 0, "push"), _btn("Guardar", 8, "main"), style="margin-top:24px")
        + "</div>",
        (
            ("Quién viene", "Abre un grupo y toca las caras, o elige el grupo entero."),
            ("Cuándo", "Empieza ya, o a la hora que digas."),
            ("Se van a las", "A esa hora vuelven a salir los de casa. Si se van antes, pulsa «Volver ya»."),
            ("Qué sale", "«Con paisajes» añade alguna foto del sitio, de los viajes donde estuvieron."),
            ("Vídeos", "Con o sin sonido, solo durante la visita."),
            ("Cada foto", "«Auto» reparte las fotos hasta la hora de irse, sin repetir."),
            ("Ver los pasos", "Una visita entera explicada, hasta que se llevan las fotos."),
            ("Guardar", "Empieza, o queda preparado. Vuelve a pulsar «Invitados» para cambiarlo."),
        ),
    ),
    (
        "El mando de la tele",
        "Las fotos empiezan solas cuando nadie usa la tele.",
        '<div class="t-tele"><div class="t-remote"><i data-t="1">' + icon("up") + '</i><i data-t="2">' + icon("left") + '</i>'
        '<i data-t="3">OK</i><i>' + icon("right") + '</i><i data-t="4">' + icon("down") + '</i><i data-t="5">Atrás</i></div>'
        + _photo("snow", '<div class="g-text"><b>La Molina</b>Enero de 2012</div>', "flex:1;aspect-ratio:16/9")
        + "</div>",
        (
            ("Arriba", "Abre los ajustes: quién sale, cuánto dura cada foto, y el código para el móvil."),
            ("Izquierda y derecha", "Foto anterior y siguiente. En un vídeo, 30 segundos."),
            ("OK", "Guarda la foto para los invitados. Dos veces seguidas, muestra el código para descargarlas."),
            ("Abajo", "Esa foto no vuelve a salir. Con OK lo deshaces."),
            ("Atrás", "Quita las fotos y vuelve a la tele."),
        ),
    ),
    (
        "La segunda pantalla",
        "En un móvil, una tableta u otro ordenador, con el código de la tele. Enseña lo mismo que ella.",
        '<div class="t-mobile">'
        + _photo("beach", "", "width:100%;height:100%")
        + '<span class="btn" style="left:20px;bottom:20px" data-t="1">Ver y descargar fotos</span>'
        + '<span class="btn" style="left:260px;bottom:20px" data-t="2">Volver a la tele</span>'
        + f'<span class="t-tool" style="right:200px" data-t="3">{icon("pause")}</span>'
        + f'<span class="t-tool" style="right:140px" data-t="4">{icon("download")}</span>'
        + f'<span class="t-tool" style="right:80px" data-t="5">{icon("search")}</span>'
        + f'<span class="t-tool" style="right:20px" data-t="6">{icon("full")}</span>'
        + f'<span class="t-tool" style="left:20px;top:45%" data-t="7">{icon("left")}</span>'
        + f'<span class="t-tool" style="right:20px;top:45%">{icon("right")}</span></div>',
        (
            ("Ver y descargar fotos", "Las guardadas para los invitados, para elegir y descargar."),
            ("Volver a la tele", "Sigue otra vez lo que sale en la tele, si te habías ido a otra foto."),
            ("Pausa", "Solo en esta pantalla. La tele continúa."),
            ("Descargar", "La foto que estás viendo."),
            ("Buscar", "Entre las fotos que se pueden ver desde el móvil."),
            ("Pantalla completa", "Sin la barra del navegador."),
            ("Las flechas", "Fotos anteriores y siguientes, sin cambiar la tele. Pellizca para ampliar."),
        ),
    ),
    (
        "Dispositivos",
        "Los ordenadores, discos y teles de casa. Tus fotos pueden estar en varios.",
        _bar("Dispositivos")
        + "<h1>Dispositivos</h1><h2>Este ordenador</h2>"
        + _line("Mis imágenes", _btn("Elegir carpetas", 1) + _btn("", 2, "only", "more"), 0, "12.480 fotos y vídeos")
        + _btn("Añadir carpeta", 3)
        + "<h2>Otros ordenadores</h2>"
        + _line("El del despacho", _btn("", 0, "only", "more"), 0, "Al día")
        + _line("El portátil nuevo", _btn("Emparejar", 4, "main"), 0, "Abierto")
        + _line("Ver aquí sus fotos", _switch("Sí|No", 5), 0, "4.300 fotos que no están aquí")
        + "<h2>Discos</h2>"
        + _line("Copia de casa", _btn("Ponerla al día", 6) + _btn("", 7, "only", "more"), 0, "Conectado aquí. Copia de seguridad de ayer")
        + _row(_btn("Añadir disco", 8), _btn("", 9, "only", "more"))
        + "<h2>Teles</h2>"
        + _line("Salón", _btn("", 10, "only", "more"), 0, "Mostrando las fotos"),
        (
            ("Elegir carpetas", "Quita las que no quieras ver, como las de papeles. No se borra nada."),
            ("Los tres puntos", "Lo que se usa menos: compartir la carpeta, expulsar su disco o quitarla."),
            ("Añadir carpeta", "Del ordenador, de un disco, de un USB o de la red."),
            ("Emparejar", "Une otro ordenador a la casa. Hay que aceptarlo también en el otro."),
            ("Ver aquí sus fotos", "Salen con una nube, sin que ocupen sitio. Tachada: ahora no se puede abrir."),
            ("Ponerla al día", "Copia solo las fotos nuevas. Si se corta, sigue sola."),
            ("Los tres puntos del disco", "Cambiar lo que lleva, revisar la copia, ponerle nombre o quitarlo si ya no lo tienes."),
            ("Añadir disco", "Para guardar tus fotos, para la tele o para las dos cosas."),
            ("Los tres puntos de los discos", "Recuperar una copia de seguridad, y el código para sus nombres."),
            ("Los tres puntos de la tele", "Su nombre, y cuándo se enciende y se apaga."),
        ),
    ),
    (
        "Preparar un disco",
        "Sirve uno que ya tenga cosas: no se tocan.",
        _bar("Dispositivos")
        + "<h1>Preparar un disco</h1><h2>Qué disco</h2>"
        + _line("Mi disco (E:)", _btn("Elegir", 1, "main"), 0, "800 GB libres")
        + _row(_btn("Elegir una carpeta", 0, "plain"))
        + "<h2>Para qué</h2>"
        + _line("Copia de seguridad", f'<span class="t-tick" data-t="2">{TICK}</span>', 0, "Todo, 48.000 fotos y vídeos")
        + _row(_btn("Elegir qué fotos", 3), style="margin:4px 0 14px")
        + _line("Verlas en la tele", f'<span class="t-tick" data-t="4">{TICK}</span>', 0, "31.000 fotos y vídeos, sin fotos sin nadie")
        + _row(_btn("Elegir qué fotos", 5), style="margin:4px 0 14px")
        + _row(_btn("Preparar el disco", 6, "main"), style="margin-top:20px"),
        (
            ("Elegir", "El disco o el USB, conectado al ordenador o a la tele."),
            ("Copia de seguridad", "Guarda tus originales, por si se estropea el ordenador."),
            ("Elegir qué fotos se guardan", "Está todo marcado. Quita carpetas, personas o años."),
            ("Verlas en la tele", "Conecta después el disco a la tele, y salen sin el ordenador."),
            ("Elegir qué fotos salen", "Lo mismo, pero para la tele. Por ejemplo, sin paisajes."),
            ("Preparar el disco", "Empieza. Si se corta, sigue por donde iba."),
        ),
    ),
    (
        "Actividad",
        "Lo que hace solo: procesar tus fotos, sincronizar con otros ordenadores y copiar.",
        _bar()
        + "<h1>Actividad</h1><p><b>Procesado el 92 %</b></p>"
        + '<div class="t-progress"><i></i></div><p>Faltan 240 fotos. Tardaría 7 minutos.</p>'
        + _row(_btn("Procesar lo que falta", 1, "main"), _btn("Buscar fotos nuevas", 2), _btn("Ver las carpetas", 3, "plain"), style="margin-top:18px")
        + f'<h2 data-t="4" style="width:max-content">Lo que está mirado de cada año</h2><div class="t-years full">{YEARS}</div>',
        (
            ("Procesar lo que falta", "Empieza, y se puede pausar. Apagar el ordenador no lo estropea: continúa donde lo dejó."),
            ("Buscar fotos nuevas", "Mira si hay fotos nuevas en tus carpetas. También lo hace solo."),
            ("Ver las carpetas", "Va a Dispositivos."),
            ("Lo que está mirado", "Los años que ya están completos salen llenos."),
        ),
    ),
    (
        "Ajustes",
        "En el menú, abajo.",
        _bar()
        + "<h1>Ajustes</h1><h2>Este ordenador</h2>"
        + '<span class="t-input" data-t="1">El del salón</span>'
        + _switch("Seguir en segundo plano|Cerrarse", 2)
        + "<h2>Versión</h2>" + _btn("Buscar actualizaciones", 3)
        + "<h2>Ayuda</h2>"
        + _row(_btn("Ver el tutorial", 4, "main"), _btn("Cómo funciona", 5), _btn("Copiar para un asistente", 6))
        + "<h2>Avanzado</h2>" + _btn("Guardar el informe", 7),
        (
            ("Nombre de este ordenador", "Así lo ven los otros de casa."),
            ("Al cerrar la ventana", "En segundo plano, la tele sigue con sus fotos. Gasta muy poco."),
            ("Buscar actualizaciones", "Se instalan solas cuando no lo usas. Aquí, sin esperar."),
            ("Ver el tutorial", "Vuelve a empezar este."),
            ("Cómo funciona", "Todo explicado por temas, y qué tiene que estar encendido."),
            ("Copiar para un asistente", "Copia lo que hace Facefinder para preguntarle una duda a una IA. No lleva fotos ni nombres."),
            ("Guardar el informe", "Si algo falla o va lento, para pasárselo a quien te ayude, sin fotos ni nombres."),
        ),
    ),
)  # fmt: skip


def _written(text: str) -> str:
    return re.sub("«(.+?)»", r"<b>\1</b>", escape(text))


def _list(items: tuple[tuple[str, str], ...]) -> str:
    return "".join(
        f'<li data-of="{i}"><b>{escape(name)}</b><p>{_written(text)}</p></li>'
        for i, (name, text) in enumerate(items, 1)
    )


def tour_page(lib: Library, at: int = 1) -> None:
    """Show a screen of the tutorial, with the way to the others."""
    at = max(1, min(at, len(SCREENS)))
    title, what, drawing, items = SCREENS[at - 1]
    # The keys and the size of the drawing, which has always the same width inside
    ui.add_body_html("""<script>
      document.addEventListener('keydown', (event) => {
        const way = {ArrowRight: 'next', ArrowLeft: 'prev'}[event.key];
        const link = way && document.querySelector(`.tour a[rel=${way}]`);
        if (link) link.click();
      });
      function fitTour() {
        const inside = document.querySelector('.t-inside'), frame = inside.parentElement;
        new ResizeObserver(() => {
          inside.style.zoom = frame.clientWidth / 1000;
        }).observe(frame);
      }
      function lightTour(event) {
        const one = event.target.closest('[data-t], [data-of]');
        const number = one && (one.dataset.t || one.dataset.of);
        document.querySelectorAll('.tour [data-t], .tour [data-of]').forEach((each) =>
          each.classList.toggle('lit', (each.dataset.t || each.dataset.of) === number));
      }
    </script>""")
    with page(lib, "Ajustes"), ui.element("div").classes("tour"):
        html("".join(
            f'<a href="/tutorial?en={i}"{" class=here aria-current=page" if i == at else ""}>'
            f"{escape(name)}</a>"
            for i, (name, *_) in enumerate(SCREENS, 1)
        ), "nav").props('aria-label="Pantallas"')  # fmt: skip
        with ui.element("div"):
            html(f'<p class="mute">{at} de {len(SCREENS)}</p><h1>{escape(title)}</h1>'
                 f"<p>{escape(what)}</p>")  # fmt: skip
            html(f'<div class="t-frame" aria-hidden="true"><div class="t-inside">{drawing}</div>'
                 f"</div><ol>{_list(items)}</ol>").props(
                'onmouseover="lightTour(event)" onclick="lightTour(event)"')  # fmt: skip
            back = f'<a class="btn" rel="prev" href="/tutorial?en={at - 1}">Anterior</a>'
            on = f'<a class="btn main" rel="next" href="/tutorial?en={at + 1}">Siguiente</a>'
            again = '<a class="btn" href="/tutorial">Volver a empezar</a>'
            html(f"{back if at > 1 else ''}<span class=push></span>"
                 f"{on if at < len(SCREENS) else again}").classes("t-foot")  # fmt: skip
            if at == len(SCREENS):
                button("Terminar", lambda: ui.navigate.to("/"), "main")
    ui.run_javascript("fitTour()")
