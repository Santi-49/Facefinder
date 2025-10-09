import os
import face_recognition
import json
from tqdm import tqdm
from datetime import datetime
import hashlib
from PIL import Image
import io
import cv2
import sys


# Directories and database file
params = {
    "INPUT_DIR": "input/",
    "FACES_DB": "faces_db.json",
    "HASH_ID": False,
    "PROCESS": 1
}
FACES_DB = params["FACES_DB"]


def compute_file_hash_2(file_path):
    """Computes the SHA256 hash of a file excluding metadata.

    Args:
        file_path (str): The path to the file.

    Returns:
        str: The SHA256 hash of the file.
    """
    hash_func = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(8192):
            hash_func.update(chunk)
    return hash_func.hexdigest()


def compute_file_hash(file_path):
    """Computes the SHA256 hash of a file's image data, ignoring metadata.

    This is done by opening the image, saving it to a memory buffer without metadata,
    and then computing the hash of the buffer.

    Args:
        file_path (str): The path to the image file.

    Returns:
        str: The SHA256 hash of the image data.
    """
    hash_func = hashlib.sha256()

    # Open the image and strip metadata by saving it to memory (without EXIF or other metadata)
    with open(file_path, "rb") as f:
        img = Image.open(f)
        img_bytes = io.BytesIO()
        img.save(img_bytes, format=img.format)  # Save without metadata (e.g., EXIF)

    # Reopen the in-memory image to compute hash on the raw pixel data
    img_bytes.seek(0)
    while chunk := img_bytes.read(8192):
        hash_func.update(chunk)

    return hash_func.hexdigest()


def load_faces_db(db_path):
    """Loads the face database from a JSON file.

    If the database file exists, it's loaded. Otherwise, empty dictionaries are returned.

    Args:
        db_path (str): The path to the database JSON file.

    Returns:
        tuple: A tuple containing:
            - dict: The faces database.
            - dict: The path hash database.
            - dict: The tagged searches database.
    """
    if os.path.exists(db_path):
        with open(db_path, "r") as db_file:
            return json.load(db_file)
   
    return {}, {}, {}


def save_faces_db(db_path, db_face, db_path_hash, tagged):
    """Saves the face database to a JSON file.

    Args:
        db_path (str): The path to the database JSON file.
        db_face (dict): The faces database.
        db_path_hash (dict): The path hash database.
        tagged (dict): The tagged searches database.
    """
    print("Saving database...")
    with open(db_path, "w") as db_file:
        json.dump([db_face, db_path_hash, tagged], db_file, indent=4)


def get_images_from_dir(directory):
    """Recursively gets a list of image files from a directory.

    It searches for .jpg, .jpeg, and .png files in the given directory
    and all its subdirectories, excluding the $RECYCLE.BIN folder.

    Args:
        directory (str): The path to the directory to scan.

    Returns:
        list: A list of full paths to the image files found.
    """
    image_files = []

    for root, _, files in os.walk(directory):
        for file_name in files:
            if (
                file_name.lower().endswith(("jpg", "jpeg", "png"))
                and "$RECYCLE.BIN" not in root
            ):
                image_files.append(os.path.normpath(os.path.join(root, file_name)))

    return image_files


def get_images_to_process_hash(input_dir, faces_db):
    """Gets a list of images to process based on their hash.

    It compares the hashes of images in the input directory with the hashes
    in the faces database. Images not found in the database are added to a
    list to be processed.

    Args:
        input_dir (str): The path to the directory of images.
        faces_db (dict): The faces database.

    Returns:
        list: A list of image paths that need to be processed.
    """
    print("Checking images to process...")
    all_images = get_images_from_dir(input_dir)
    to_process = []
    for image_path in tqdm(
        all_images, desc="Checking to process", unit="image", file=sys.stdout
    ):
        try:
            image_hash = compute_file_hash(image_path)
        except Exception as e:
            print(f"Error processing {image_path}: {e}")

        if image_hash not in faces_db:
            to_process.append(image_path)

    return to_process


def get_images_to_process_path(input_dir, path_hash):
    """Gets a list of images to process based on their path and creation date.

    It checks if an image's path is in the path_hash database and if its creation
    date has changed. If either is true, the image is added to a list to be processed.

    Args:
        input_dir (str): The path to the directory of images.
        path_hash (dict): The path hash database.

    Returns:
        list: A list of image paths that need to be processed.
    """
    print("Checking images to process...")
    all_images = get_images_from_dir(input_dir)
    to_process = []

    for image_path in tqdm(
        all_images, desc="Checking to process", unit="image", file=sys.stdout
    ):
        try:
            image_path = os.path.abspath(image_path)
            c_date = datetime.fromtimestamp(os.path.getctime(image_path)).isoformat()  # date created
        except Exception as e:
            print(f"Error processing {image_path}: {e}")
 
        
        if image_path not in path_hash or path_hash[image_path]["c_date"] != c_date:
            to_process.append(image_path)

    print(f"Images to process: {len(to_process)}")

    return to_process


def process_image(image_path):
    """Processes a single image to detect and encode faces.

    It loads an image, finds all faces, and extracts their encodings.

    Args:
        image_path (str): The path to the image file.

    Returns:
        dict: A dictionary containing the image's file path, a list of face data
              (encodings and locations), and the processing timestamp.

    Raises:
        Exception: If the image file cannot be loaded.
    """
    image = cv2.imread(image_path)

    if image is None:
        raise Exception("Unable to load image file.")
    image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    face_locations = face_recognition.face_locations(image)
    face_encodings = face_recognition.face_encodings(image, face_locations)

    faces_data = []
    for encoding, location in zip(face_encodings, face_locations):
        faces_data.append({"encoding": encoding.tolist(), "location": location})

    return {
        # full file path
        "file_path": os.path.abspath(image_path),
        "faces": faces_data,
        "processed_at": datetime.now().isoformat(),  # Convert datetime to string
    }


def process(faces_db, path_hash, params):
    """Main function to process all images and update the database."""
    INPUT_DIR = params["INPUT_DIR"]
    HASH_ID = params["HASH_ID"]

    # Get the list of images to process
    if HASH_ID:
        images_to_process = get_images_to_process_hash(INPUT_DIR, faces_db)
    else:
        images_to_process = get_images_to_process_path(INPUT_DIR, path_hash)
    
    if params["PROCESS"] == 2:
        print("Do you want to process the images? (y/n): ")
        inp = input()

        if inp.lower() == "n":
            print("Processing cancelled.")
            return
    
    # Process images
    try:
        for image_path in tqdm(
            images_to_process, desc="Processing", unit="image", file=sys.stdout
        ):
            try:
                image_hash = compute_file_hash(image_path)
                if image_hash in faces_db:
                    c_date = datetime.fromtimestamp(os.path.getctime(image_path)).isoformat()
                    path_hash[image_path] = {"c_date": c_date, "hash": image_hash, "tags": {}}
                    continue
                faces_db[image_hash] = process_image(image_path)
                c_date = datetime.fromtimestamp(os.path.getctime(image_path)).isoformat()
                path_hash[image_path] = {"c_date": c_date, "hash": image_hash, "tags": {}}
            except Exception as e:
                # delete the image from the database if processing fails
                print(f"\nError processing {image_path}: {e}")
    except KeyboardInterrupt:
        print(f"Processing interrupted.")
        
    print("Processing completed.")


if __name__ == "__main__":
    faces_db, path_hash, tagged = load_faces_db(FACES_DB)
    process(faces_db, path_hash, params)
    save_faces_db(FACES_DB, faces_db, path_hash, tagged)
