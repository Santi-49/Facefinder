"""Search with a photo the user brings, even for people without a name."""

import logging
from base64 import b64encode
from dataclasses import dataclass
from html import escape

import cv2
import numpy as np
from nicegui import run, ui

from . import db, people
from .engine import Face
from .identify import recognise, similar_photos
from .media import face_crop, shrink, to_jpeg
from .shell import Library, button, count, html, page, tell, tile, tiles
from .viewer import Viewer

log = logging.getLogger(__name__)

SURE = 0.45  # the same person, almost certainly
MAYBE = 0.3
MOST = 400


@dataclass
class Query:
    """The photo brought by the user and the people in it."""

    image: np.ndarray
    faces: list[Face]
    vectors: np.ndarray
    owners: list[int | None]


def picture(data: bytes) -> str:
    """Embed a JPEG in the page. The user's photo is never written to disk."""
    return f"data:image/jpeg;base64,{b64encode(data).decode()}"


def read(lib: Library, data: bytes) -> Query | None:
    """Find and recognise the faces of a photo."""
    if not data:
        return None
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    faces = sorted(lib.engine.detect(image), key=lambda f: -f.box[2] * f.box[3])
    vectors, _ = lib.engine.embed([face.crop for face in faces])
    con = db.connect(lib.database)  # this runs in another thread
    try:
        return Query(image, faces, vectors, recognise(con, vectors))
    finally:
        con.close()


def search(lib: Library, vector: np.ndarray) -> list[tuple[db.Photo, float]]:
    """Find the photos of the person in a vector."""
    con = db.connect(lib.database)
    try:
        return similar_photos(con, vector, MOST, MAYBE)
    finally:
        con.close()


def lookup_page(lib: Library) -> None:
    """Show who is in a photo and find more photos of them."""
    query: Query | None = None
    chosen: int | None = None
    found: list[tuple[db.Photo, float]] = []
    busy = False

    async def receive(event) -> None:
        nonlocal query, chosen, busy
        busy = True
        content.refresh()
        client, problem = ui.context.client, ""
        try:
            query = await run.io_bound(read, lib, await event.file.read())
            if query is None:
                problem = "Ese archivo no se puede leer. Prueba con una foto JPG o PNG."
        except OSError:
            log.exception("The recognition is not ready")
            problem = "Falta descargar el reconocimiento. Conecta el ordenador a internet."
        except Exception:
            log.exception("The faces of a photo could not be found")
            problem = "No se han podido buscar las caras. Prueba con otra foto."
        busy, chosen = False, None
        if problem:
            query = None
        with client:  # what sent the photo is not there any more
            content.refresh()
            if problem:
                tell(problem)

    async def look_for(face: int) -> None:
        nonlocal chosen, found
        found = await run.io_bound(search, lib, query.vectors[face])
        chosen = face
        content.refresh()
        ui.run_javascript(
            "setTimeout(() => document.querySelector('.results')?.scrollIntoView("
            "{behavior: 'smooth'}), 100)"
        )

    with page(lib, "Fotos"):
        viewer = Viewer(lib)
        html("Buscar con una foto", "h1")

        @ui.refreshable
        def content() -> None:
            if busy:
                html("Buscando caras…", "p").classes("mute").style("margin-top:20px")
                return
            if query is None:
                drop_area()
                return
            with ui.element("div").classes("query"):
                height, width = query.image.shape[:2]
                boxes = "".join(
                    f'<span class="box{" lit" if i == chosen else ""}" data-face="{i}" style="'
                    f"left:{x / width:.3%};top:{y / height:.3%};"
                    f'width:{w / width:.3%};height:{h / height:.3%}"></span>'
                    for i, (x, y, w, h) in enumerate(f.box for f in query.faces)
                )
                preview = to_jpeg(shrink(query.image, 1000 / max(width, height)))
                html(f'<img src="{picture(preview)}" alt="Tu foto">{boxes}').classes("frame")
                with ui.element("div").classes("who-is"):
                    list_faces()
            if chosen is not None:
                results()

        def list_faces() -> None:
            known = {p.id: p for p in lib.people()}
            named = []
            if not query.faces:
                html("No se ve ninguna cara", "h2")
                html("Prueba con otra en la que se vean de frente y más grandes.", "p")
            strangers = 0
            for i, (face, owner) in enumerate(zip(query.faces, query.owners, strict=True)):
                person = known.get(owner)
                if person and people.is_named(person.name):
                    named.append(person)
                    text = f"Parece {person.name}"
                else:
                    strangers += 1
                    text = f"Persona {strangers}, sin nombre"
                with ui.element("div").classes("found").props(f"data-face={i}"):
                    html(
                        f'<img src="{picture(face_crop(query.image, face.box))}" alt="">'
                        f"<b>{escape(text)}</b>"
                    ).style("display:contents")
                    button("Buscar a esta persona", lambda i=i: look_for(i))
            with ui.element("div").classes("row").style("margin-top:18px"):
                together = list(dict.fromkeys(p.id for p in named))
                if len(together) > 1:
                    target = f"/?p={','.join(map(str, together))}"
                    button("Fotos con todos los que reconozco",
                           lambda: ui.navigate.to(target), "main")  # fmt: skip
                button("Usar otra foto", lambda: ui.navigate.to("/foto"))

        def results() -> None:
            owner = query.owners[chosen]
            person = next((p for p in lib.people() if p.id == owner), None)
            sure = [p for p, likeness in found if likeness >= SURE]
            maybe = [p for p, likeness in found if likeness < SURE]
            with ui.element("div").classes("row gap results"):
                if person:
                    named = people.is_named(person.name)
                    html(escape(person.name) if named else "Persona sin nombre", "h1")
                    html(count(person.photos, "foto", "fotos"), "span").classes("mute")
                    ui.element("span").classes("push")
                    if named:
                        button(f"Ver todas las de {person.name}",
                               lambda: ui.navigate.to(f"/?p={person.id}"), "main")  # fmt: skip
                    else:
                        button("Ponerle nombre",
                               lambda: ui.navigate.to(f"/persona/{person.id}"), "main")  # fmt: skip
                else:
                    html("Fotos en las que podría salir", "h1")
            if not found:
                html("No aparece nadie que se le parezca en las fotos procesadas.", "p").style(
                    "margin-top:12px"
                )
                return
            photos = [p.id for p, _ in found]
            sections = [("Se parece mucho", sure), ("Quizá sea", maybe)]
            tiles(
                [
                    (title, [tile(p.id, f"/media/thumb/{p.id}", p.path) for p in group])
                    for title, group in sections
                    if group
                ],
                "photos",
                lambda e: open_photo(e.args, photos),
                always=False,
            )

        async def open_photo(args: dict, photos: list[int]) -> None:
            if "open" in args:
                await viewer.open(photos, args["open"])

        def drop_area() -> None:
            pending = lib.work.counts[db.PENDING]
            html(
                "Encuentra a las personas que salen en ella, tengan nombre o no. "
                "Tu foto no se guarda.", "p",
            ).classes("mute").style("margin-top:10px")  # fmt: skip
            with ui.element("div").classes("drop"):
                upload = ui.upload(on_upload=receive, auto_upload=True, max_files=1)
                upload.props('accept="image/jpeg,image/png,image/webp"')
                html("Arrastra aquí una foto", "h2")
                choose = button("Elegir una foto", lambda: None, "main")
                choose.on("click", js_handler=f"() => pickFile({upload.id})")
            if pending:
                html(f"Solo busca en las fotos procesadas. Faltan {count(pending, 'foto', 'fotos')}"
                     " por procesar.", "p").classes("mute").style("margin-top:16px")  # fmt: skip

        content()
