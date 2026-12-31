"""The enlarged photo, where each face shows who it is and can be corrected."""

import json
import os
from collections.abc import Callable, Mapping
from html import escape
from pathlib import Path

from nicegui import background_tasks, run, ui
from nicegui.events import KeyEventArguments

from . import db, folders, off_television, people, trip_move
from .arriving import Arriving
from .dates import write, write_age
from .drives import is_folder, is_there
from .duplicates import set_main
from .gallery import copy_photos
from .reach import DISK, join_names
from .shell import (
    Library,
    ask_person,
    button,
    face_url,
    html,
    icon,
    label,
    live_button,
    tell,
    tell_change,
)
from .video import write_time


def show_file(path) -> None:
    """Show a file or a folder in the Windows Explorer."""
    if os.name != "nt":
        tell(str(path))
    elif is_folder(path):
        os.startfile(path)
    else:
        import subprocess

        subprocess.Popen(["explorer", "/select,", str(path)])


def open_file(path: Path) -> None:
    """Open a file with the program that Windows uses for it."""
    if os.name == "nt":
        os.startfile(path)
    else:
        tell(str(path))


class Viewer:
    """Shows one photo at a time from a list."""

    def __init__(
        self,
        lib: Library,
        on_close: Callable | None = None,
        trip: str = "",
        on_move: Callable[[list[int]], object] | None = None,
        on_cover: Callable[[int], object] | None = None,
    ) -> None:
        """Prepare it. In the page of a trip, it has its key and is told what leaves it."""
        self._on_cover = on_cover
        self._lib, self._trip, self._on_move = lib, trip, on_move
        self._photos: list[int] = []
        self._index = 0
        self._moments: Mapping[int, float] = {}
        self._photo = 0  # the one on screen, which may be a copy
        self._changed = False
        self._on_close = on_close
        self._dialog = ui.dialog().props("maximized transition-duration=120")
        self._dialog.on("hide", self._closed)
        with self._dialog:
            self._content = ui.element("div").classes("viewer")
        ui.keyboard(on_key=self._key, ignore=["input"])

    async def open(
        self, photos: list[int], photo: int, moments: Mapping[int, float] | None = None
    ) -> None:
        """Open a photo; the arrows move along the rest of the list.

        Videos start at the moment given for them.
        """
        self._moments = moments or {}
        self._photos, self._index = list(photos), photos.index(photo)
        self._dialog.open()
        await self._show()

    def _closed(self) -> None:
        if self._changed and self._on_close:
            self._changed = False
            self._on_close()

    async def _key(self, event: KeyEventArguments) -> None:
        if self._dialog.value and event.action.keydown:
            if event.key.arrow_left:
                await self._step(-1)
            elif event.key.arrow_right:
                await self._step(1)
            elif event.key == "t" and self._lib.saver:
                await self._take_off()
            elif event.key == "v":
                await self._move()
            elif event.key.delete and self._trip:
                self._leave_trip()

    async def _step(self, by: int) -> None:
        if 0 <= self._index + by < len(self._photos):
            self._index += by
            await self._show()

    async def _show(self, copy: int | None = None) -> None:
        """Show the current photo, or another one almost equal to it."""
        lib, photo = self._lib, copy or self._photos[self._index]
        copies = db.copies(lib.con, photo)
        taken, video, place = lib.con.execute(
            "SELECT taken, duration IS NOT NULL, place FROM photos WHERE id = ?", (photo,)
        ).fetchone()
        files = db.files_of(lib.con, photo)
        there = await run.io_bound(lambda: [file for file in files if is_there(file)])
        away = None if there else self._find_away(photo, bool(files))
        self._away, index = away, self._index
        if away and away[1] and not video and not lib.media.path("preview", photo).exists():
            self._content.clear()  # it may take some seconds
            with self._content, ui.element("div").classes("stage"):
                self._say_where(photo, away, coming=True)
                share = html("", "p").classes("share")
                ui.timer(0.3, lambda: share.set_content(self._tell_share(photo)))
            with self._content, ui.element("aside").classes("side"):
                self._first_line()
        if away and not video:
            files = [f for f in [await run.io_bound(lib.media.get, "preview", photo, True)] if f]
        path = files[0].name if files else ""
        width = height = 0
        if not video and files:
            try:
                width, height = await run.io_bound(lib.media.size, files[0])
            except OSError:
                pass  # it is explained below
        if index != self._index:
            return  # the user has already moved on
        self._photo = photo
        self._send()
        faces = db.faces_in(lib.con, photo)
        # Faces found by the old program and not processed yet may have odd boxes
        boxes = "".join(
            f'<button class="box" data-face="{face}" style="left:{x / width:.3%};'
            f'top:{y / height:.3%};width:{w / width:.3%};height:{h / height:.3%}">'
            f"<span>{escape(label(name))}</span></button>"
            for face, x, y, w, h, _, _, name in faces
            if width and w
        ) if width and not away else ""  # fmt: skip
        self._content.clear()
        with self._content:
            with ui.element("div").classes("stage with-copies" if len(copies) > 1 else "stage"):
                if video:
                    self._play(photo)
                elif width:
                    frame = html(
                        f'<img src="/media/preview/{photo}" alt="{escape(path)}">{boxes}'
                    ).classes("frame")
                    frame.on("click", self._fix, js_handler="""(event) => {
                        const face = event.target.closest('[data-face]');
                        if (face) emit(Number(face.dataset.face)); }""")  # fmt: skip
                else:
                    self._say_where(photo, away)
                if len(copies) > 1:
                    self._choose_copy(photo, copies)
                if self._index:
                    self._arrow("left", "before", "Foto anterior", -1)
                if self._index < len(self._photos) - 1:
                    self._arrow("right", "after", "Foto siguiente", 1)
            with ui.element("aside").classes("side"):
                self._first_line()
                if taken or place:
                    with ui.element("section"):
                        when = write(taken).removeprefix("el ").removeprefix("en ") if taken else ""
                        html(escape(when or place), "h2")
                        if when and place:
                            html(escape(place), "p").classes("mute")
                self._say_who(faces, taken)
                with ui.element("section"):
                    html("Este vídeo" if video else "Esta foto", "h2")
                    if video and not away:
                        button("Abrir con el reproductor", lambda: open_file(files[0]), "", "play")
                    if self._lib.live:
                        button("Poner en la cola de la tele", self._queue, "", "queue")
                    if self._lib.saver:
                        text = off_television.text(self._lib, [photo])
                        button(text, self._take_off, "", "eye-off").props('title="Tecla T"')
                    text = "Pasar a otro viaje" if self._trip else "Pasar a un viaje"
                    button(text, self._move, "", "trip").props('title="Tecla V"')
                    if self._trip:
                        button("Quitar del viaje", self._leave_trip, "", "close")
                    if self._on_cover:
                        button("Usar de portada", self._use_as_cover, "", "check")
                    if not away:
                        button("Mostrar en la carpeta", lambda: show_file(files[0]), "", "folder")
                    elif away[1]:
                        button("Guardar una copia aquí", self._save_here, "", "download")
                with ui.element("section"):
                    if away:
                        html("Dónde está", "h2")
                        for name, on in self._list_places(photo) or [away]:
                            state = "" if on else ". No está conectado"
                            html(f"{icon('cloud' if on else 'cloud-off')}<span>{escape(name)}"
                                 f"{state}</span>", "p").classes("mute where")  # fmt: skip
                    else:
                        html("Archivo", "h2")
                        html("<br>".join(escape(str(file)) for file in files), "p").classes("mute")
            for item in self._photos[self._index + 1 : self._index + 2]:  # ready for the next step
                html(f'<link rel="prefetch" as="image" href="/media/preview/{item}">')

    def _first_line(self) -> None:
        """Show how to be live, and how to close it."""
        with ui.element("div").classes("bar-of-it"):
            live_button(self._lib, self._begin)
            button("Cerrar", self._dialog.close, "only", "close").classes("shut")

    def _say_who(self, faces: list[tuple], taken: str | None) -> None:
        """List who is in it. Each one can be corrected."""
        with ui.element("section"):
            html("Quién sale" if faces else "No se ha encontrado ninguna cara", "h2")
            if faces:
                html("Pulsa una cara para decir quién es.", "p").classes("mute")
            for face, *_, seconds, born, name in faces:
                age = write_age(born, taken) if born and taken else ""
                with ui.element("button").classes("face").props(f"data-face={face}") as item:
                    item.on("click", lambda _, face=face: self._correct(face))
                    html(
                        f'<img src="{face_url(face)}" alt="">'
                        f"<span>{escape(label(name))}<small>{age}</small></span>"
                    ).classes("bare")
                if seconds:
                    self._list_moments(json.loads(seconds))

    def _say_where(self, photo: int, away: tuple[str, bool] | None, coming: bool = False) -> None:
        """Explain why a photo is not seen, and what to do. Usually nothing is wrong with it."""
        image, title = "", "Esta foto no se puede abrir"
        text = "Puede que el archivo esté dañado."
        if coming:
            image, title = "cloud", f"Trayéndola de {away[0]}"
            text = "Las que no están en este ordenador tardan un poco más."
        elif away and away[1]:
            image, title = "cloud", f"{away[0]} no ha podido traerla"
            text = "Está encendido, pero ocupado, o el disco de la foto no está conectado allí."
        elif away:
            image, title = "cloud-off", f"Esta foto está en {away[0]}"
            places = self._lib.reach.places_of(photo)
            text = "Ahora no está conectado. Para verla, enciéndelo y abre Facefinder allí."
            if len(places) > 1:
                text = "Ahora no hay ninguno conectado. Con uno basta para verla."
            elif places and places[0].startswith(DISK):
                text = "Ahora no está conectado. Conéctalo para verla."
        elif self._lib.absent:
            title = "No encuentro esta foto"
            text = "Si está en un disco externo, conéctalo."
        small = image and self._lib.media.path("thumb", photo).exists()
        top = f'<img src="/media/thumb/{photo}" alt="">' if small else ""
        html(f"{top}{icon(image) if image else ''}<h2>{escape(title)}</h2>"
             f'<p class="mute">{escape(text)}</p>').classes(
            "apart coming" if coming else "apart").props("role=status")  # fmt: skip
        if away and away[1] and not coming:
            button("Volver a probar", self._show, "main").classes("again")

    def _tell_share(self, photo: int) -> str:
        """Say how much of a photo has come. At first it is still being made there."""
        done = 100 * self._lib.sharing.share_of("preview", photo) if self._lib.sharing else 0
        return f'<span class="meter"><i style="width:{done:.0f}%"></i></span>{done:.0f} %'

    def _find_away(self, photo: int, was_here: bool) -> tuple[str, bool] | None:
        """Return the name of the computer that has a photo, and whether it answers."""
        some = self._list_places(photo)
        if on := [name for name, is_on in some if is_on]:
            return on[0], True
        if some:
            return join_names(name for name, _ in some), False
        return None if was_here else ("otro ordenador", False)

    def _list_places(self, photo: int) -> list[tuple[str, bool]]:
        """Return where a photo that is not here is, and whether each place is connected."""
        lib = self._lib
        places = set(lib.reach.places_of(photo))
        if lib.sharing and not places:  # it has just come
            places |= {computer for computer, _ in lib.sharing.find_holders(photo)}
        return sorted(
            ((lib.name_of(one), lib.is_on(one)) for one in places), key=lambda one: not one[1]
        )

    async def _save_here(self) -> None:
        """Bring the photo, whole, to a folder of the user."""
        with self._dialog:
            photo = next(p for p in db.all_photos(self._lib.con) if p.id == self._photo)
            photo = photo._replace(folder=db.HOUSE_FOLDER)  # it may be here, in a missing disk
            try:
                folder = folders.place_for_copies(self._lib.con, "De otros ordenadores")
            except ValueError as error:
                tell(str(error))
                return
            tell("Copiando…")
            failed = await run.io_bound(copy_photos, [photo], folder, self._lib.media.away)
            if failed:
                tell("No se ha podido copiar. ¿Sigue encendido ese ordenador?")
            else:
                tell("Copiada.", "Abrir carpeta", lambda: show_file(folder))

    def _send(self) -> None:
        """Show it on the television too, if the user is live."""
        if self._lib.live and self._lib.live.on:
            background_tasks.create(self._begin())

    async def _begin(self) -> None:
        problem = await run.io_bound(self._lib.live.open, self._photo)
        if problem and self._dialog.value:
            with self._dialog:
                tell(problem)

    async def _queue(self) -> None:
        with self._dialog:
            if not self._lib.has_television():
                tell("Falta preparar la tele: está en Salvapantallas.")
                return
            problem, missing = await run.io_bound(self._lib.live.queue, [self._photo])
            if missing and not problem:
                problem = "El ordenador que lleva la tele no tiene esta foto."
            tell(problem or "En la cola: saldrá en la tele cuando le toque.")

    async def _take_off(self) -> None:
        """Do not show it on the television, or show it again."""
        with self._dialog:  # the button disappears when the photo is shown again
            await off_television.turn(self._lib, [self._photo])
            await self._show(self._photo)

    async def _move(self) -> None:
        with self._dialog:  # what was clicked may disappear
            photo = self._photo
            await trip_move.move(self._lib, [photo], lambda key: self._moved(photo), self._trip)

    def _leave_trip(self) -> None:
        with self._dialog:
            photo = self._photo
            trip_move.put(self._lib, [photo], trip_move.OUT, "", lambda key: self._moved(photo))

    def _use_as_cover(self) -> None:
        with self._dialog:
            self._on_cover(self._photo)

    def _moved(self, photo: int) -> None:
        """Go on with the next one, if this one is not of the trip any more."""
        if not self._on_move:
            return
        self._on_move([photo])
        self._photos.pop(self._index)
        self._index = min(self._index, len(self._photos) - 1)
        if self._photos:
            background_tasks.create(self._show())
        else:
            self._dialog.close()

    def _play(self, video: int) -> None:
        """Show a video, at the moment that was searched."""
        spot = ui.element("div").classes("film")
        background_tasks.create(self._prepare(video, spot))

    async def _prepare(self, video: int, spot: ui.element, failed: float | None = None) -> None:
        """Make a copy of the videos that the window cannot play, while the user waits.

        Some can only be told once they fail, at a second: they go on from there with the copy.
        """
        done = 0.0

        def going(share: float) -> bool:
            nonlocal done
            done = share
            return not spot.is_deleted

        fails = failed is not None
        spot.clear()
        with spot:
            waiting = html("").classes("preparing").style(
                f"background-image: url(/media/thumb/{video})"
            )  # fmt: skip
            clock = ui.timer(
                0.4,
                lambda: waiting.set_content(
                    f"<p>Preparando el vídeo, {done * 100:.0f} %</p>"
                    if done
                    else "<p>Trayendo el vídeo…</p>"
                    if self._away
                    else "<p>Preparando el vídeo…</p>"
                ),
                immediate=False,
            )
        ready = await run.io_bound(self._lib.media.film, video, going, fails)
        if spot.is_deleted:
            return
        clock.cancel()
        spot.clear()
        start = failed if fails else self._moments.get(video, 0)
        with spot:
            if ready:
                film = ui.element("video").props(
                    f'controls playsinline poster="/media/thumb/{video}"'
                    f' src="/media/video/{video}{"?copy=1" if fails else ""}#t={start:.1f}"'
                )
                if fails:
                    film.props("autoplay").on("error", lambda: spot.classes("unplayable"))
                else:
                    film.on(
                        "error",
                        lambda e: self._prepare(video, spot, float(e.args or start)),
                        js_handler="(e) => emit(e.target.currentTime)",
                    )
                if coming := self._lib.media.arriving.get(video):
                    self._follow(coming)
            else:
                spot.classes("unplayable")
                if self._away or self._lib.reach.places_of(video):
                    self._say_where(video, self._away)
                    return
            html("Este vídeo no se puede ver aquí. Prueba con el reproductor.", "p")

    def _follow(self, coming: Arriving) -> None:
        """Say how much of a video has come, while it can already be seen."""
        said = html("", "small").classes("arriving").props("role=status")
        name = self._away[0] if self._away else "otro ordenador"

        def look() -> None:
            if coming.is_whole:
                said.set_content("")
                clock.cancel()
                return
            coming.look()
            said.set_content(f"Llegando de {escape(name)}, {coming.share * 100:.0f} %")

        clock = ui.timer(0.5, look)

    def _list_moments(self, seconds: list[float]) -> None:
        """Show when someone appears in a video, joining the moments that follow each other."""
        starts = [s for i, s in enumerate(seconds) if not i or s - seconds[i - 1] > 3]
        with ui.element("div").classes("moments"):
            for second in starts[:12]:
                go = "document.querySelectorAll('.film video')"
                go += f".forEach((video) => {{ video.currentTime = {second}; }})"
                button(write_time(second), lambda go=go: ui.run_javascript(go))

    def _choose_copy(self, photo: int, copies: list[int]) -> None:
        """Show the photos almost equal to this one, to look at them or change the main one."""
        with ui.element("div").classes("copies-bar"):
            for item in copies:
                mark = "on" if item == photo else ""
                with ui.element("button").classes(mark) as thumb:
                    thumb.props(
                        f'aria-label="Ver esta copia" aria-pressed={str(item == photo).lower()}'
                    )
                    thumb.on("click", lambda _, item=item: self._show(item))
                    html(f'<img src="/media/thumb/{item}" alt="">')
            if photo == copies[0]:
                html("Esta es la principal", "span").classes("mute")
            else:
                button("Usar como principal", lambda: self._set_main(photo))

    async def _set_main(self, photo: int) -> None:
        set_main(self._lib.con, photo)
        self._photos[self._index] = photo
        self._changed = True
        await self._show()

    def _arrow(self, image: str, where: str, text: str, by: int) -> None:
        with ui.element("button").classes(f"arrow {where}").props(f'aria-label="{text}"') as arrow:
            arrow.on("click", lambda: self._step(by))
            html(icon(image)).classes("bare")

    async def _fix(self, event) -> None:
        await self._correct(event.args)

    async def _correct(self, face: int) -> None:
        with self._dialog:  # what was clicked disappears when the photo is shown again
            await self._ask(face)

    async def _ask(self, face: int) -> None:
        con = self._lib.con
        person, name = con.execute(
            "SELECT n.id, n.name FROM faces f LEFT JOIN people n ON n.id = f.person_id"
            " WHERE f.id = ?", (face,),
        ).fetchone()  # fmt: skip
        known = name and people.is_named(name)
        chosen = await ask_person(
            self._lib, f"Si no es {name}, ¿quién es?" if known else "¿Quién es?", person,
            remove=f"Quitar a {name} de esta cara" if known else "",
        )  # fmt: skip
        if chosen is None:
            return
        self._changed = True
        if chosen == "":
            change, text = people.remove(con, person, [face]), f"Esta cara ya no es {name}."
        else:
            change, text = people.move(con, [face], chosen), f"Esta cara es {chosen}."
        tell_change(self._lib, text, change)
        await self._show(self._photo)
