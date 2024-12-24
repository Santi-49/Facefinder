import os
import face_recognition
import json
from tqdm import tqdm
from process import (
    load_faces_db,
    get_images_from_dir,
    compute_file_hash,
    save_faces_db,
)
import pyexiv2
import cv2
import sys
import unicodedata
from datetime import datetime


# Directories and database file
params = {
    "INPUT_DIR": "input/",
    "FACES_DB": "faces_db.json",
    "TOLERANCE": 0.6,  # Default: 0.6
    "KNOWN_FACES_DIR": "known_faces/",
    "HASH_ID": False,
    "TO_DELETE": [],
    "FIND_NAME": None
}
params["FIND_NAME"] = f"find_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}_{params['INPUT_DIR']}"
FACES_DB = params["FACES_DB"]

def get_encoding_to_find(dir):
    """Get the face encodings of images in FIND_DIR."""
    # Load images from find directory
    find_images = get_images_from_dir(dir)

    # Prepare results
    encodings = []

    for image_path in tqdm(
        find_images, desc="Encoding faces", unit="face", file=sys.stdout
    ):
        # Load image and extract face encodings
        image = cv2.imread(image_path)

        face_encodings = face_recognition.face_encodings(image)

        for face_encoding in face_encodings:
            encodings.append(
                {
                    "encoding": face_encoding,
                    "image_path": image_path,
                    # Name of the directory containing the image
                    "image_name": image_path.split("\\")[-2],
                    "found": set(),
                }
            )

    return encodings


def count_ocurrences(encodings, total_count):
    """Count the number of ocurrences of each face."""
    print()
    for encoding in encodings:
        name = encoding["image_path"].split("\\")[-2]
        if name not in total_count: 
            print(f"{name} hasn't been found in the search.")
            continue
        print(
            f"{encoding['image_path']}: {len(encoding['found'])} ocurrences | ",
            len(encoding["found"])
            / len(total_count[name])
            * 100,
            "% | Not found: ",
            len(total_count[name]-encoding["found"]),
            sep="",
        )
    print()
    print("Total ocurrences per face")
    for key, value in total_count.items():
        print(f"{key}: {len(value)} ocurrences")
    print()


def tag_one(image_path, tags, input_dir):
    # not in input_dir
    if not os.path.exists(image_path) or not image_path.startswith(os.path.abspath(input_dir)):
        print(f"Error tagging {image_path}: Image not found in input directory.")
        return False
    temp_file = None  # Temporary file for renaming
    try:
        # Normalize the filename to remove problematic characters
        normalized_path = unicodedata.normalize("NFKD", image_path)
        normalized_path = "".join(
            c for c in normalized_path if not unicodedata.combining(c)
        )

        if normalized_path != image_path:
            # Rename to a normalized temporary path
            temp_file = os.path.join(os.path.dirname(image_path), normalized_path)
            os.rename(image_path, temp_file)

        # Use the normalized path for pyexiv2
        target_path = temp_file if temp_file else image_path
        if target_path.lower().endswith(("jpg", "jpeg", "png")):
            metadata = pyexiv2.Image(target_path)
            metadata.modify_exif({"Exif.Image.XPKeywords": "; ".join(tags)})
            metadata.close()
        return True

    except Exception as e:
        print(f"Error tagging {image_path}: {e}")
        if temp_file and os.path.exists(temp_file):
            os.rename(temp_file, image_path)
        return False
    except KeyboardInterrupt:
        if temp_file and os.path.exists(temp_file):
            os.rename(temp_file, image_path)
        raise KeyboardInterrupt
              

def delete_tags(input_dir, tagged, path_hash, to_delete):
    print("Deleting all tags...")
    images_to_process = []
    for image_path in path_hash:
        for search in to_delete:
            if search in path_hash[image_path]["tags"]:
                images_to_process.append(image_path)
                break
    for image_path in tqdm(
        list(images_to_process),
        desc="Deleting tags",
        unit="image",
        file=sys.stdout,
    ):
        tags = []
        for search in path_hash[image_path]["tags"]:
            if search not in to_delete:
                tags.extend(path_hash[image_path]["tags"][search])

        res = tag_one(image_path, tags, input_dir)
        if res:
            # remove to_delete from tagged
            for search in to_delete:
                if search in path_hash[image_path]["tags"]:
                    del path_hash[image_path]["tags"][search]
                    tagged[search] -= 1

    for search in to_delete:
        if tagged[search] == 0:
            del tagged[search]
        else:
            print(f"Error deleting {search} tags. ({tagged[search]} remainning)")

    faces_db, _, _ = load_faces_db(FACES_DB)
    save_faces_db(FACES_DB, faces_db, path_hash, tagged)

    return tagged


def find_matching_faces(find_dir, faces_db, path_hash, tolerance, known_faces_dir, use_hash=True):
    """Find images in FIND_DIR that match encodings in the faces database."""
    encodings = get_encoding_to_find(known_faces_dir)

    # Load images from input directory
    images = get_images_from_dir(find_dir)
    print(f"Found {len(images)} images to search.")

    # Prepare results
    matches = {} # {image_path: [matching_image_paths]}
    total_count = {}
    count = 0

    for image_path in tqdm(images, desc="Searching", unit="image", file=sys.stdout):
        # Load image and extract face encodings
        image_path = os.path.abspath(image_path)
        key = compute_file_hash(image_path) if use_hash else path_hash[image_path]["hash"] if image_path in path_hash else None

        if key in faces_db:
            image_encodings = faces_db[key]["faces"]
            for encoding in encodings:
                for face in image_encodings:
                    match = face_recognition.compare_faces(
                        [face["encoding"]], encoding["encoding"], tolerance
                    )
                    if match[0]:
                        # Count the number of matches
                        encoding["found"].add(faces_db[key]["file_path"])

                        if encoding["image_name"] not in total_count:
                            total_count[encoding["image_name"]] = set()
                        total_count[encoding["image_name"]].add(
                            faces_db[key]["file_path"]
                        )

                        # Add the matching image to the results
                        if image_path in matches:
                            matches[image_path].append(encoding["image_name"])
                        else:
                            matches[image_path] = [encoding["image_name"]]
                        break
        else:
            count += 1

    print(f"Found {count} images that are not in the database and {len(matches)} that are.")

    count_ocurrences(encodings, total_count)
    return matches


def find(faces_db, path_hash, tagged, params):
    """Main function to find matching faces in images."""
    INPUT_DIR = params["INPUT_DIR"]
    TOLERANCE = params["TOLERANCE"]
    KNOWN_FACES_DIR = params["KNOWN_FACES_DIR"]
    HASH_ID = params["HASH_ID"]

    if not faces_db:
        print("Face database is empty or not found. Please process images first.")
        return
    
    # Find matching faces
    try:
        if HASH_ID:
            matches = find_matching_faces(INPUT_DIR, faces_db, path_hash, TOLERANCE, KNOWN_FACES_DIR)
        else:
            matches = find_matching_faces(INPUT_DIR, faces_db, path_hash, TOLERANCE, KNOWN_FACES_DIR, use_hash=False)
        if not matches:
            print("No matches found.")
            return
    except KeyboardInterrupt:
        print(f"Processing interrupted.")
        return
    except Exception as e:
        print(f"Error processing images: {e}")
        return
    

    search_name = params["FIND_NAME"]
    tagged[search_name] = 0 

    try:
        for image_path, matching_images in tqdm(matches.items(), desc="Tagging", unit="image", file=sys.stdout):
            try:
                if image_path not in path_hash:
                    c_date = datetime.fromtimestamp(os.path.getctime(image_path)).isoformat()
                    path_hash[image_path] = {"c_date": c_date, "hash": compute_file_hash(image_path), "tags": {}}
                tags = []
                for search in path_hash[image_path]["tags"]:
                    tags.extend(path_hash[image_path]["tags"][search])
                tags.extend(matching_images)
                tag_one(image_path, tags, INPUT_DIR)
                path_hash[image_path]["tags"][search_name] = list(set(matching_images))
                tagged[search_name] += 1
            except Exception as e:
                print(f"Error tagging images: {e}")
            except KeyboardInterrupt:
                print(f"Tagging interrupted.")
                return
    except KeyboardInterrupt:
        print(f"Processing interrupted.")
    
    


if __name__ == "__main__":
    faces_db, path_hash, tagged = load_faces_db(FACES_DB)
    #delete_tags(params["INPUT_DIR"], tagged, path_hash, [search for search in tagged])
    #exit()
    find(faces_db, path_hash, tagged, params)
    save_faces_db(FACES_DB, faces_db, path_hash, tagged)
