"""The menu of the right button on a face."""

from types import SimpleNamespace

from nicegui import Client, ui

from facefinder import families, family_menu


def test_the_menu_opens_when_it_is_full(monkeypatch):
    """Opened empty, it chose its place without its height and went out below the window."""
    monkeypatch.setattr(families, "list_families", lambda con: [])
    with Client(ui.page("/family-menu"), request=None):
        menu = family_menu.FamilyMenu(SimpleNamespace(con=None), lambda: None, lambda _: None)
        face = ui.element("button")
        menu.add(face, SimpleNamespace(id=1, name="Ana"))
    assert menu._menu.props["no-parent-event"]  # the browser does not open it by itself
    opened = []
    monkeypatch.setattr(
        menu._menu,
        "run_method",
        lambda name, where: opened.append((name, where, len(menu._content.default_slot.children))),
    )
    (listener,) = face._event_listeners.values()
    where = {"clientX": 10, "clientY": 500}
    listener.handler(SimpleNamespace(args=where))
    assert opened == [("show", where, 2)]  # the question and «Nuevo grupo…»
