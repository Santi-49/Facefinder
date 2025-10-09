# Face Recognition and Tagging

This project is a command-line application for processing a collection of images to recognize faces, build a database of face encodings, and then use this database to find and tag known individuals in a larger set of pictures.

## Features

- **Process Images**: Scans a directory of images, detects faces, and stores their encodings in a JSON database. This avoids reprocessing images that haven't changed.
- **Find Faces**: Compares faces from a "known faces" directory against the processed image database to find matches.
- **Tag Images**: Automatically writes the names of recognized individuals as keywords into the EXIF metadata of the image files.
- **Interactive CLI**: Asks the user for configuration options at runtime.
- **Database Management**: Allows for deleting old search tags from images and the database.

## How It Works

The system is composed of three main Python scripts:

- `main.py`: The main entry point of the application. It handles user interaction and orchestrates the overall workflow.
- `process.py`: Contains functions for scanning image directories, computing file hashes (to detect changes), processing images to find and encode faces, and managing the face database.
- `find.py`: Contains functions for comparing a set of known faces against the database, finding matches, and writing tags to image metadata.

The application maintains a `faces_db.json` file that stores three key pieces of information:
1.  **Faces Database**: A dictionary mapping a unique hash of each image file to its facial encoding data.
2.  **Path Hash Database**: A dictionary mapping the absolute path of each image file to its hash and creation date, used for quick change detection.
3.  **Tagged Searches**: A dictionary that keeps track of named "find" operations and how many images are tagged for each.

## Setup

1.  **Clone the repository:**
    ```bash
    git clone <repository-url>
    cd <repository-directory>
    ```

2.  **Install dependencies:**
    This project requires Python and several libraries. It is highly recommended to use a virtual environment.
    ```bash
    pip install -r requirements.txt
    ```
    *Note: A `requirements.txt` file is not provided. You will need to install the following libraries manually if one does not exist:*
    `pip install opencv-python face-recognition tqdm pyexiv2`

3.  **Create directories:**
    The application expects a specific directory structure. Create the following folders in the root of the project:
    - `input/`: Place the large collection of images you want to process and search within here. You can change this in the `params` dictionary in `main.py`.
    - `known_faces/`: Place images of the people you want to find. Each person should have their own sub-directory inside `known_faces/`, and the name of the sub-directory will be used as the tag. For example:
        ```
        known_faces/
        └── Person-A/
            ├── image1.jpg
            └── image2.png
        ```

## Usage

Run the main script from the command line:
```bash
python main.py
```

The application will then ask you a series of questions:

1.  **Process missing images? (y/n/w)**:
    - `y` (default): Scan the `input` directory and process any new or changed images, adding them to the database.
    - `n`: Skip the processing step.
    - `w`: Shows the files to be processed and asks for confirmation before proceeding.

2.  **Find faces in images? (y/n)**:
    - `y` (default): Search for the known faces in the processed images.
    - `n`: Skip the finding and tagging step.

3.  **What name do you want the find to be saved as?**:
    - If you chose to find faces, you'll be asked to name the search operation. This name will be used to track the tags. You can accept the default (e.g., `find_2023-10-27_10-30-00_input/`) or provide your own.

4.  **Delete any tags from pasts finds? (y/n)**:
    - `y`: Allows you to remove all tags associated with a previous find operation from the images and the database. You can specify one or more find names, or `all`.
    - `n` (default): Skip the deletion step.

The application will show progress bars for time-consuming operations like processing images and searching for faces.