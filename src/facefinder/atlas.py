"""The map of the places where photos were taken."""

import json
from html import escape

from nicegui import run, ui

from .pages import Search, find_with
from .places import find_town, name_place
from .shell import Library, button, count, html, icon, page, photo_tile, tell, text_field, tiles
from .viewer import Viewer

SHOWN = 300


def map_page(lib: Library, search: Search) -> None:
    """Show photos on a map. Beside it, those of the area in view."""
    everything = {p.id: p for p in find_with(lib, search) if p.lat is not None}
    points = [[p.lat, p.lon, p.id] for p in everything.values()]
    in_view: list[int] = []
    area = ""

    async def moved(event) -> None:
        nonlocal in_view, area
        in_view = event.args["ids"]
        centre = event.args["centre"]
        # Far away, the name of the town in the middle says nothing
        close = event.args["zoom"] >= 9
        area = await run.io_bound(name_place, *centre) if close else ""
        listing.refresh()

    async def go(text: str) -> None:
        if text.strip():
            town = await run.io_bound(find_town, text)
            if town:
                ui.run_javascript(f"goTo({town[0]}, {town[1]})")
            else:
                tell("No encuentro ese lugar. Prueba con el nombre del pueblo o la ciudad.")

    with page(lib, "Mapa"):
        viewer = Viewer(lib)
        if not points:
            html("Todavía no hay fotos en el mapa", "h1")
            html(
                "Aparecen al procesar las que guardan dónde se hicieron, casi siempre de móvil.",
                "p",
            ).classes("mute").style("margin-top:10px")
            return
        ui.add_head_html(
            '<link rel="stylesheet" href="/static/leaflet.css">'
            '<script src="/static/leaflet.js"></script><script src="/static/map.js"></script>'
        )
        with ui.element("div").classes("finder"):
            html(icon("search")).style("display:contents")
            text_field(go, 'type=search placeholder="Ir a un lugar" aria-label="Ir a un lugar"')
        with ui.element("div").classes("atlas"):
            ui.element("div").props("id=map").classes("map").on(
                "moved", moved, js_handler="(event) => emit(event.detail)"
            )
            side = ui.element("section")
        with side:
            title = f"Mapa de {escape(search.names(lib))}" if search.people else "Mapa"
            html(title, "h1")
            if search.people or search.text:
                button("Ver todo el mapa", lambda: ui.navigate.to("/mapa")).style("margin-top:12px")
        ui.run_javascript(f"startMap({json.dumps(points)})")

        @ui.refreshable
        def listing() -> None:
            shown = [everything[i] for i in in_view[:SHOWN]]
            if not shown:
                html("No hay fotos en esta zona. Aleja el mapa para encontrarlas.", "p").classes(
                    "mute"
                )
                return
            with ui.element("div").classes("row").style("margin:14px 0 12px;gap:4px 10px"):
                html(area or "En esta zona", "h2")
                html(count(len(in_view), "foto", "fotos"), "span").classes("mute")
                if len(in_view) > SHOWN:
                    html(f"Se ven las {SHOWN} primeras; acerca el mapa.", "span").classes("mute")
            tiles(
                [("", [photo_tile(lib, p) for p in shown])],
                "photos untitled",
                lambda e: opened(e.args),
                always=False,
            )

        async def opened(args: dict) -> None:
            if "open" in args:
                await viewer.open(in_view[:SHOWN], args["open"])

        with side:
            listing()
