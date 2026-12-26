"""What can be done with the program and how, for whoever has never used it."""

from html import escape

from nicegui import ui

from .shell import Library, html, page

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
        "Dile en «Biblioteca» en qué carpetas están. Pueden ser del ordenador, de un disco, de un"
        " USB o de la red. En «Elegir qué se usa» quitas las que no quieras, como las de papeles.",
        "Con muchas fotos tarda horas. Puedes seguir usando el programa, pausar o apagar: continúa"
        " por donde iba.",
    )),
    ("Buscar una foto", (
        "En «Fotos», toca a una persona o escribe lo que buscas: un nombre, un sitio o lo que se"
        " ve, como «nieve» o «perro».",
        "Si eliges a varias personas, salen las fotos donde están juntas. Con las barras de arriba"
        " eliges los años.",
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
        "En «Salvapantallas» pulsa «Encender» y luego «Preparar la tele», solo la primera vez."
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
        "Toca sus caras en «Salvapantallas», o en «Preparar invitados» si vienen otro día.",
        "Mientras están, solo salen fotos donde aparece alguno de ellos. Las demás fotos de casa no"
        " se ven.",
        "Al irse, muestra el código en la tele: lo escanean con el móvil y se descargan las que"
        " hayas guardado.",
    )),
    ("Desde el móvil", (
        "Escanea el código de «Salvapantallas» con el wifi de casa. Puedes pasar fotos, elegir"
        " invitados y cambiar los ajustes.",
        "Si no quieres que cualquiera los cambie, pon un PIN.",
    )),
    ("La tele sin el ordenador", (
        "Prepara un disco o un USB en «Biblioteca», «Disco para la tele». Puede estar conectado al"
        " ordenador o a la propia tele. Lo que ya tenga no se toca.",
        "Elige cuántas fotos lleva y quién podrá ser invitado. Guarda copias pequeñas para verlas"
        " en la tele: no sirve como copia de seguridad.",
        "Déjalo conectado a la tele. No hay que volver a desenchufarlo: cuando el ordenador y la"
        " tele están encendidos a la vez, se pone al día solo.",
        "Sin el ordenador, pulsa arriba o abajo en el mando para elegir invitados.",
        "Quien se lleve el disco puede ver esas fotos.",
    )),
    ("Varios ordenadores en casa", (
        "En «Biblioteca», «Otros ordenadores de casa», pulsa «Emparejar» y acéptalo en el otro. Se"
        " hace una sola vez.",
        "Comparten las personas, los grupos y todo lo que ya se ha mirado, para no repetirlo. Las"
        " fotos no se copian: cada ordenador enseña las que tiene a mano.",
        "Las carpetas que marques como «Solo aquí» no se comparten.",
        "Se ponen al día cuando los dos tienen Facefinder abierto en la misma red. Si uno está"
        " apagado, lo hace al volver.",
    )),
    ("Las versiones nuevas", (
        "Se descargan solas. Puedes instalarlas cuando quieras, o se instalan cuando llevas un rato"
        " sin usar el programa y no está poniendo fotos ni mirando las nuevas.",
        "Al volver a abrirse sigue todo igual, hasta la misma foto en la tele.",
    )),
)  # fmt: skip


def _table(heads: tuple[str, ...], rows: tuple[tuple[str, ...], ...]) -> str:
    def cells(tag: str, row: tuple[str, ...]) -> str:
        return "".join(f"<{tag}>{escape(cell)}</{tag}>" for cell in row)

    body = "".join(f"<tr>{cells('td', row)}</tr>" for row in rows)
    return f"<table><thead><tr>{cells('th', heads)}</tr></thead><tbody>{body}</tbody></table>"


def about_page(lib: Library) -> None:
    """Explain everything that can be done, one thing at a time."""
    with page(lib, "Ajustes"), ui.element("div").classes("work about"):
        html("Cómo funciona", "h1")
        html("Todo lo que puedes hacer con Facefinder. Toca lo que te interese.", "p").classes(
            "mute"
        )
        for title, lines in PARTS:
            text = "".join(f"<p>{escape(line)}</p>" for line in lines)
            html(f"<summary>{escape(title)}</summary>{text}", "details")
        html("Qué tiene que estar encendido", "h2").classes("gap")
        html(_table(("Para", "Ordenador", "Tele", "Otro ordenador"), NEEDS))
        html("Cuándo pasa cada cosa", "h2").classes("gap")
        html(_table(("Qué", "Cuándo"), TIMES))
        html("La tele, los móviles y los ordenadores tienen que estar en la misma red de casa. Un"
             " wifi de invitados suele ser otra red.", "p").classes("mute gap")  # fmt: skip
