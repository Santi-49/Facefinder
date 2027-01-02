"""What can be done with the program and how, for whoever has never used it."""

import re
from html import escape

from nicegui import ui

from .shell import STATIC, Library, html, page

# What it is called on the screen goes in « ». Without anything technical
ON = "Encendido"
OFF = "No hace falta"
NEEDS = (
    ("Ver fotos en la tele", ON, ON, OFF),
    ("Ver fotos en la tele con un disco preparado", OFF, ON, OFF),
    ("Que el disco de la tele reciba las fotos nuevas", ON, ON, OFF),
    ("Que dos ordenadores compartan lo que saben", ON, OFF, ON),
    ("Buscar, poner nombres o ver viajes", ON, OFF, OFF),
)
TIMES = (
    ("Fotos nuevas en tus carpetas", "Al abrir el programa, o con «Buscar fotos nuevas»"),
    ("Lo que cambias en un ordenador llega al otro", "En menos de un minuto, con los dos abiertos"),
    ("Fotos nuevas en el disco de la tele", "Al minuto de poner las fotos, y luego cada 6 horas"),
    ("La tele vuelve al ordenador al encenderlo", "En un minuto"),
    ("Los invitados", "Hasta la hora que digas. Si no dices nada, 8 horas"),
    ("El enlace de los invitados para el móvil", "Hasta las 6 de la mañana"),
    ("Versiones nuevas", "Se buscan solas mientras está abierto"),
)
PARTS = (
    ("Lo primero", (
        "Facefinder mira tus fotos una sola vez, reconoce quién sale y las pone en la tele cuando"
        " nadie la usa.",
        "Tus fotos se quedan donde están. No las mueve, no las cambia, no las borra y no las sube"
        " a internet.",
        "Dile en «Dispositivos» en qué carpetas están. Pueden ser del ordenador, de un disco, de un"
        " USB o de la red. En «Elegir carpetas» quitas las que no quieras, como las de papeles.",
        "Los discos externos salen aparte y son de toda la casa: conéctalos en cualquier ordenador"
        " emparejado y salen sus fotos, sin configurar nada. Aunque no estén conectados, se siguen"
        " viendo en pequeño.",
        "Con muchas fotos tarda horas. Puedes seguir usando el programa, pausar o apagar: continúa"
        " por donde iba.",
    )),
    ("Buscar una foto", (
        "En «Fotos», toca a una persona o escribe lo que buscas: un nombre, un sitio o lo que se"
        " ve, como «nieve» o «perro».",
        "Si eliges a varias personas, salen las fotos donde están juntas. Con las barras de"
        " la derecha eliges los años.",
        "Con el botón de la cámara buscas a alguien a partir de una foto suya.",
    )),
    ("Decir quién es quién", (
        "En «Personas», Facefinder junta las caras que se parecen y tú escribes el nombre. Empieza"
        " por la familia: con cada nombre acierta más.",
        "Si se equivoca, toca la cara y corrígelo. Lo que dices tú no lo cambia nunca.",
        "Puedes hacer grupos, como «Primos» o «Amigos», para elegirlos de una vez.",
    )),
    ("Los viajes", (
        "En «Viajes» salen solos, por la fecha y el sitio de las fotos. Si no tienen sitio, por el"
        " nombre de la carpeta.",
        "Si algo no es un viaje, quítalo con los tres puntos. Se puede recuperar.",
        "Puedes poner en la tele solo las fotos de un viaje.",
    )),
    ("Las fotos en la tele", (
        "En «Salvapantallas» pulsa «Poner mis fotos en la tele». La primera vez explica cómo"
        " prepararla."
        " Sirve cualquier tele con Android TV o Google TV.",
        "Tú eliges cuánto dura cada foto, si hay vídeos, de qué años y si se ve el lugar o la"
        " fecha. De los vídeos sale un trozo de 25 segundos de vez en cuando.",
        "Una foto que ya ha salido no vuelve hasta que pase el tiempo que elijas en «Recordar las"
        " vistas», si quedan otras.",
        "«Poco a poco» enseña dos o tres fotos de cada momento y pasa a otro cercano. «Mezclado»"
        " salta de un año a otro.",
        "Con el mando: izquierda y derecha para cambiar de foto, OK para guardarla, abajo para que"
        " no vuelva a salir y arriba para los ajustes.",
    )),
    ("Cuando vienen invitados", (
        "En «Salvapantallas», pulsa «Invitados»: elige quién viene, y si ya están o vienen más"
        " tarde.",
        "Mientras están, solo salen fotos donde aparece alguno de ellos. Las demás fotos de casa no"
        " se ven.",
        "Al irse, muestra el código en la tele: lo escanean con el móvil y se descargan las que"
        " hayas guardado.",
    )),
    ("Desde el móvil", (
        "Escanea el código de «Salvapantallas» con el wifi de casa. Puedes pasar fotos, elegir"
        " invitados y cambiar los ajustes.",
        "Cada móvil pide una vez el PIN que está junto al código: pulsa el ojo para verlo."
        " Si no lo tienes, puedes ponerlo.",
    )),
    ("La tele sin el ordenador", (
        "Prepara un disco o un USB en «Dispositivos», «Añadir disco». Puede estar conectado al"
        " ordenador o a la propia tele. Lo que ya tenga no se toca.",
        "Elige cuántas fotos lleva y quién podrá ser invitado. Guarda copias pequeñas para verlas"
        " en la tele: no sirve como copia de seguridad.",
        "Déjalo conectado a la tele. No hay que volver a desenchufarlo: cuando el ordenador y la"
        " tele están encendidos a la vez, se pone al día solo.",
        "Sin el ordenador, pulsa arriba en el mando para elegir invitados. Ahí sale también un"
        " código para manejar las fotos desde el móvil.",
        "Quien se lleve el disco puede ver esas fotos.",
    )),
    ("Varios ordenadores en casa", (
        "En «Dispositivos», «Otros ordenadores», pulsa «Emparejar» y acéptalo en el otro."
        " Desde entonces son una casa, con el nombre que quieras. Al siguiente lo acepta"
        " cualquiera.",
        "Comparten las personas, los grupos y todo lo que ya se ha mirado, para no repetirlo. Las"
        " fotos de los demás se ven con una nube, sin copiarlas.",
        "En «Dispositivos» eliges con quién se comparte cada carpeta.",
        "La tele la lleva uno cada vez, con los mismos ajustes e invitados en todos. Para cambiar,"
        " pulsa «Tomar el control» en «Salvapantallas».",
        "Se ponen al día cuando los dos tienen Facefinder abierto en la misma red. Si uno está"
        " apagado, lo hace al volver.",
    )),
    ("Al cerrar la ventana", (
        "Facefinder sigue en segundo plano, para la tele y los otros ordenadores. Gasta muy poco.",
        "Hay un icono junto al reloj para volver a abrirlo o para cerrarlo del todo.",
        "En «Ajustes» eliges si sigue o se cierra, y si se abre al encender el ordenador.",
    )),
    ("Las versiones nuevas", (
        "Se descargan solas. Puedes instalarlas cuando quieras, o se instalan cuando llevas un rato"
        " sin usar el programa y no está poniendo fotos ni mirando las nuevas.",
        "Al volver a abrirse sigue todo igual, hasta la misma foto en la tele.",
    )),
)  # fmt: skip


SHARED = (
    ("Personas y caras", "Quién es cada uno, los grupos y los cumpleaños", "Sí", "Sí"),
    ("Viajes", "Nombres, etiquetas, portadas y los que creas", "Sí", "Sí"),
    ("La tele", "Sus ajustes, los invitados, el PIN y las fotos que quitas", "Sí", "Sí"),
    ("Lo ya mirado", "Quién sale y qué se ve en cada foto, para no repetirlo", "Sí", "Sí"),
    ("Dónde está cada foto", "En qué ordenadores y discos", "Sí", "Sí"),
    ("Las fotos", "No se copian solas: se traen al abrirlas", "Al abrirlas", "Las que ya tenga"),
)
MIXED = (
    "Cada cosa que dices es una ficha: de qué trata, qué dices, quién lo dijo y cuándo. Los"
    " ordenadores solo se pasan las fichas nuevas. Si dos no coinciden, gana lo que dice una"
    " persona, y entre dos personas, lo último.",
    "Lo de las carpetas que no compartes no sale de tu ordenador. Las que compartes solo con"
    " algunos van por el wifi, nunca en un disco.",
)

MARKS = {ON: "on", OFF: "off"}


def _written(text: str) -> str:
    """Return a text with the names of the screen as they are seen there."""
    return re.sub("«(.+?)»", r"<b>\1</b>", escape(text))


def _table(heads: tuple[str, ...], rows: tuple[tuple[str, ...], ...]) -> str:
    def cells(row: tuple[str, ...]) -> str:
        # In a narrow window each row is a block, and each cell needs its title
        return "".join(
            f'<td data-of="{escape(head)}" class="{MARKS.get(cell, "")}">{_written(cell)}</td>'
            for head, cell in zip(heads, row, strict=True)
        )

    top = "".join(f"<th>{escape(head)}</th>" for head in heads)
    body = "".join(f"<tr>{cells(row)}</tr>" for row in rows)
    return f"<table><thead><tr>{top}</tr></thead><tbody>{body}</tbody></table>"


def about_page(lib: Library) -> None:
    """Explain everything that can be done, with a list of it at the side."""
    network = (
        "La tele, los móviles y los ordenadores tienen que estar en la misma red de casa. Un wifi"
        " de invitados suele ser otra red."
    )
    parts = [
        (title, "".join(f"<p>{_written(line)}</p>" for line in lines)) for title, lines in PARTS
    ]
    needs = _table(("Para", "Ordenador", "Tele", "Otro ordenador"), NEEDS)
    shared = _table(("Qué", "Qué incluye", "Por el wifi", "En un disco"), SHARED)
    mixed = "".join(f"<p>{_written(line)}</p>" for line in MIXED)
    parts.insert(0, ("Tu casa de un vistazo", (STATIC / "house.svg").read_text("utf-8")))
    parts.insert(2, ("Qué se comparte", shared + mixed))
    parts.append(("Qué tiene que estar encendido", f"{needs}<p>{network}</p>"))
    parts.append(("Cuándo pasa cada cosa", _table(("Qué", "Cuándo"), TIMES)))
    with page(lib, "Ajustes"), ui.element("div").classes("about"):
        html("".join(
            f'<a href="#parte-{i}">{escape(title)}</a>' for i, (title, _) in enumerate(parts)
        ), "nav").props('aria-label="Partes"')  # fmt: skip
        with ui.element("div"):
            html("Cómo funciona", "h1")
            html("".join(
                f'<section id="parte-{i}"><h2>{escape(title)}</h2>{text}</section>'
                for i, (title, text) in enumerate(parts)
            ))  # fmt: skip
