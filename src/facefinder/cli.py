"""Command line. Run it with --help to see the commands."""

import argparse
import json
import logging
from pathlib import Path

import truststore
from tqdm import tqdm

from . import agents, config, db, sync, televisions
from .duplicates import stack_photos
from .engine import Engine
from .folders import add_folder, is_theirs
from .gallery import copy_photos, export_gallery
from .group import group_unnamed
from .identify import THRESHOLD, add_examples, identify, largest_face, similar_photos
from .index import index_photos, progress, scan_folders
from .look import Looker
from .media import Media
from .people import rename
from .suggest import suggest
from .television import TelevisionError, set_up, take_away
from .upgrade import upgrade


def build_parser() -> argparse.ArgumentParser:
    """Describe the commands."""
    parser = argparse.ArgumentParser(prog="faces", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    command = commands.add_parser("app", help="open the interface")
    command.add_argument("--browser", action="store_true", help="use the browser, not a window")
    command.add_argument("--hidden", action="store_true", help="begin without the window")

    command = commands.add_parser("folder", help="add a folder with photos")
    command.add_argument("path", type=Path)

    command = commands.add_parser("index", help="scan new photos and name the faces")
    command.add_argument("--limit", type=int, help="stop after this many photos")

    command = commands.add_parser("identify", help="name the faces again")
    command.add_argument("--threshold", type=float, default=THRESHOLD, help="higher is stricter")

    commands.add_parser("people", help="list the people and how many photos they are in")

    command = commands.add_parser("find", help="find photos by person")
    command.add_argument("names", nargs="+")
    command.add_argument("--any", action="store_true", help="any of them instead of all together")
    command.add_argument("--from", dest="year_from", type=int, metavar="YEAR")
    command.add_argument("--to", dest="year_to", type=int, metavar="YEAR")
    command.add_argument("--copy", type=Path, metavar="FOLDER", help="copy the photos there")

    command = commands.add_parser("similar", help="find the person in a photo, without a name")
    command.add_argument("photo", type=Path)
    command.add_argument("--limit", type=int, default=50)

    command = commands.add_parser("add", help="learn a person from photos of them")
    command.add_argument("name")
    command.add_argument("folder", type=Path)

    command = commands.add_parser("rename", help="rename a person, or merge two")
    command.add_argument("old")
    command.add_argument("new")

    command = commands.add_parser("tv", help="put the screensaver on an Android television")
    command.add_argument("ip", help="its address, such as 192.168.1.20")
    command.add_argument("--remove", action="store_true", help="put back the one it had")

    command = commands.add_parser(
        "agent", help="for AI agents: search, name, copy and trips, in JSON"
    )
    command.add_argument("--out", type=Path, help="write the answer in a file")
    agents.add_commands(command)

    command = commands.add_parser("disk", help="leave the photos in a disk for the television")
    command.add_argument("path", type=Path, help="the disk, such as E:\\")
    command.add_argument("--apply", action="store_true", help="copy them, not only say how many")

    command = commands.add_parser("sync", help="share the names with the computers of the house")
    command.add_argument("folder", type=Path, nargs="?", help="one that all of them can see")
    command.add_argument("--off", action="store_true", help="stop sharing. The names stay")
    command.add_argument("--undo", action="store_true", help="undo the last exchange")
    command.add_argument("--same", metavar="ID", help="two with the same name are one person")
    command.add_argument("--other", nargs=2, metavar=("ID", "NAME"), help="or are two")

    commands.add_parser("gallery", help="save one face per person and year in data/people")
    return parser


def main(argv: list[str] | None = None) -> None:
    """Run a command."""
    truststore.inject_into_ssl()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_parser().parse_args(argv)
    if args.command == "app":
        from .app import launch  # the interface takes a moment to load

        launch(native=not args.browser, hidden=args.hidden)
        return
    upgrade(config.DB_PATH, config.ROOT / ".env")
    con = db.connect(config.DB_PATH)
    try:
        run(args, con)
    except KeyboardInterrupt:
        print("Stopped. Everything done so far is saved.")
    finally:
        con.close()


def set_television(con, ip: str, remove: bool) -> None:
    """Install the screensaver on a television, or remove it."""
    from .saver import Saver
    from .saver_web import television_address

    media = Media(config.DB_PATH, config.CACHE_DIR / db.library(con))
    saver = Saver(config.DB_PATH, media)
    if not saver.settings.on and not remove:
        raise SystemExit("Primero abre Facefinder y enciende el salvapantallas en su pestaña.")
    print("Si la tele lo pregunta, marca «Permitir siempre» y acepta.")
    try:
        if remove:
            take_away(con, config.CACHE_DIR, ip)
            print("Listo: la tele vuelve a tener el salvapantallas de antes.")
        else:
            set_up(con, config.CACHE_DIR, ip, television_address(saver))
            televisions.remember(con, ip)
            print("Listo. Las fotos tienen que aparecer ahora en la tele.")
    except TelevisionError as error:
        raise SystemExit(str(error)) from None


def fill_disk(con, path: Path, apply: bool) -> None:
    """Say what is missing in the disk of a television, and copy it if it is asked."""
    from . import disk
    from .saver import Saver

    media = Media(config.DB_PATH, config.CACHE_DIR / db.library(con))
    saver = Saver(config.DB_PATH, media)
    try:
        plan = disk.look(path, saver)
        print(f"Carpeta: {plan.folder}")
        print(f"Fotos: {len(plan.wanted)}. Faltan {len(plan.missing)}, sobran {len(plan.old)}.")
        print(f"Ocupan unos {plan.needed / 1e9:.1f} GB. Libres: {plan.free / 1e9:.1f} GB.")
        if not apply:
            print("No se ha escrito nada. Repítelo con --apply para copiarlas.")
            return
        with tqdm(total=len(plan.missing), unit="foto") as bar:
            failed = disk.fill(plan, saver, media, going=bar.update)
        print("Listo." + (f" {failed} no se han podido leer." if failed else ""))
    except disk.DiskError as error:
        raise SystemExit(str(error)) from None


def share_names(con, args: argparse.Namespace) -> None:
    """Exchange the names with other computers, by means of a folder."""
    try:
        if args.off:
            if sync.is_on(con):
                file = sync.turn_off(con)
                print(f"En la carpeta común queda {file}, con nombres y caras. Bórralo a mano.")
            print("Este ordenador ya no comparte. Los nombres se quedan como están.")
            return
        if args.undo:
            print(f"Deshecho: {sync.undo(con) if sync.is_on(con) else 0} cambios.")
        if args.same:
            sync.answer(con, args.same, True)
        if args.other:
            sync.answer(con, args.other[0], False, args.other[1])
        if args.folder:
            if not args.folder.expanduser().is_dir():
                raise sync.SyncError(f"No se encuentra {args.folder}.")
            sync.turn_on(con)
            changes, wrong = sync.meet(con, args.folder)
            print("\n".join([f"Listo: {changes} cambios de los otros ordenadores.", *wrong]))
        for ask in sync.questions(con) if sync.is_on(con) else []:
            print(f"¿{ask.name} es la misma persona en los dos ordenadores?")
            print(f'  Sí: --same {ask.uid}\n  No: --other {ask.uid} "Otro nombre"')
    except sync.SyncError as error:
        raise SystemExit(str(error)) from None


def run(args: argparse.Namespace, con) -> None:
    """Dispatch a parsed command."""
    if args.command == "agent":
        # Before doing anything: otherwise it would seem that nothing was done
        if args.out and args.out.suffix != ".json":  # never on top of a photo
            raise SystemExit("--out has to end in .json")
        if args.out and is_theirs(con, args.out):
            raise SystemExit("--out cannot be among the photos of the user")
        if args.out and not args.out.absolute().parent.is_dir():
            raise SystemExit("the folder of --out does not exist")
        text = json.dumps(agents.answer(args, con), ensure_ascii=False, indent=1)
        if args.out:  # the installed program has no console to write in
            args.out.write_text(text, "utf-8")
        else:
            print(text)
    elif args.command == "tv":
        set_television(con, args.ip, args.remove)
    elif args.command == "disk":
        fill_disk(con, args.path, args.apply)
    elif args.command == "sync":
        share_names(con, args)
    elif args.command == "folder":
        add_folder(con, args.path)
    elif args.command == "index":
        scan_folders(con)
        pending = progress(con)[db.PENDING]
        media = Media(config.DB_PATH, config.CACHE_DIR / db.library(con))
        engine = Engine(config.MODELS_DIR)
        looker = Looker(config.MODELS_DIR)
        with tqdm(total=min(pending, args.limit or pending), unit="file") as bar:
            for step in index_photos(con, engine, looker, media, args.limit):
                bar.update(step.files)
        stack_photos(con)
        print(f"{identify(con)} faces recognised, {group_unnamed(con)} new groups")
        suggest(con)
    elif args.command == "identify":
        print(f"{identify(con, args.threshold)} faces recognised, {group_unnamed(con)} new groups")
    elif args.command == "people":
        rows = con.execute(
            """SELECT n.name, COUNT(DISTINCT f.photo_id), MIN(p.year), MAX(p.year)
               FROM people n LEFT JOIN faces f ON f.person_id = n.id
               LEFT JOIN photos p ON p.id = f.photo_id GROUP BY n.id ORDER BY 2 DESC"""
        )
        for name, photos, first, last in rows:
            print(f"{name:<20} {photos:>6} photos  {first or ''}-{last or ''}")
    elif args.command == "find":
        people = [db.person_id(con, name) for name in args.names]
        found = db.find_photos(con, people, args.any, args.year_from, args.year_to)
        photos = [photo for photo in found if not photo.is_away]
        if args.copy:
            if is_theirs(con, args.copy):
                raise SystemExit("That folder has the photos of the user: choose another one.")
            copy_photos(photos, args.copy)
        else:
            print("\n".join(str(photo.file) for photo in photos))
        print(f"{len(photos)} photos" + (f" copied to {args.copy}" if args.copy else ""))
    elif args.command == "similar":
        vector = largest_face(Engine(config.MODELS_DIR), args.photo)
        if vector is None:
            raise SystemExit("No face found in that photo.")
        for photo, score in similar_photos(con, vector, args.limit):
            print(f"{score * 100:5.1f}  {photo.file}")
    elif args.command == "add":
        count = add_examples(con, Engine(config.MODELS_DIR), args.name, args.folder)
        print(f"{count} examples of {args.name}. {identify(con) if count else 0} faces with a name")
    elif args.command == "rename":
        rename(con, db.person_id(con, args.old), args.new)
    elif args.command == "gallery":
        folder = config.DATA_DIR / "people"
        print(f"{export_gallery(con, folder)} faces saved in {folder}")
