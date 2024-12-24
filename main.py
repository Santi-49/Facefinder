from process import *  # type: ignore
from find import *  # type: ignore


params = {
    "INPUT_DIR": "input/",
    "FACES_DB": "faces_db.json",
    "TOLERANCE": 0.6,  # Default: 0.6
    "KNOWN_FACES_DIR": "known_faces/",
    "HASH_ID": False,
}

FACES_DB = params["FACES_DB"]


def main():
    """Main function to find matching faces in images."""
    # Load the faces database
    faces_db, path_hash, tagged = load_faces_db(FACES_DB)
    process(faces_db, path_hash, params)
    save_faces_db(FACES_DB, faces_db, path_hash, tagged)
    find(faces_db, path_hash, tagged, params)
    save_faces_db(FACES_DB, faces_db, path_hash, tagged)


if __name__ == "__main__":
    main()
