from process import *  # type: ignore
from find import *  # type: ignore
import warnings

warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", category=DeprecationWarning)


params = {
    "INPUT_DIR": "Favoritas/",
    "FACES_DB": "faces_db.json",
    "TOLERANCE": 0.6,  # Default: 0.6
    "KNOWN_FACES_DIR": "known_faces/",
    "HASH_ID": False,
    "TO_DELETE": [],
    "PROCESS": 1,
    "FIND": True,
    "FIND_NAME": None
}

FACES_DB = params["FACES_DB"]


def questions(tagged):
    """Ask the user if they want to process or find faces."""
    print("\nDo you want to process the missing images in the database? (\033[4my\033[0m/n/w):") 
    choice = input(" > ")
    if choice.lower() == "n":
        params["PROCESS"] = 0
    elif choice.lower() == "w":
        params["PROCESS"] = 2
    elif choice.lower() == "y" or choice == "":
        params["PROCESS"] = 1
    else:
        print("Invalid option. Please try again.")
        return questions(tagged)
    
    print("\nDo you want to find faces in images? (\033[4my\033[0m/n):")
    choice = input(" > ")
    if choice.lower() == "n":
        params["FIND"] = False
    elif choice.lower() == "y" or choice == "":
        params["FIND"] = True
    else:
        print("Invalid option. Please try again.")
        return questions(tagged)
    
    if params["FIND"]:
        print("\nWhat name do you want the find to be saved as? (default: find_'date')")
        choice = input(" > ")
        if choice == "":
            params["FIND_NAME"] = f"find_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}_{params['INPUT_DIR']}"
        elif choice not in tagged:
            params["FIND_NAME"] = choice
        else:
            print("Name already exists in the database. Please choose another name.")
            return questions(tagged)
        
    print("\nDo you want to delete any tags from pasts finds? (y/\033[4mn\033[0m):")
    choice = input(" > ")
    if choice.lower() == "y":
        print("\nWhich tags do you want to delete? (separate with commas or type all):")
        for finds in tagged:
            print(f" - {finds}: {tagged[finds]}")
        finds = input(" > ")
        if finds == "":
            print("No tags to delete.")
            params["TO_DELETE"] = []
        elif finds.lower() == "all":
            params["TO_DELETE"] = list(tagged.keys())
        else: 
            finds = finds.split(",")
            for find in finds:
                params["TO_DELETE"].append(find.strip())
            for find in params["TO_DELETE"]:
                if find not in tagged:
                    print(f"{find} not found in the database.")
                    params["TO_DELETE"].remove(find)
    elif choice.lower() == "n" or choice == "":
        params["TO_DELETE"] = []
    else:
        print("Invalid option. Please try again.")
        return questions(tagged)
    return 


def main():
    """Main function to find matching faces in images."""
    # Load the faces database
    faces_db, path_hash, tagged = load_faces_db(FACES_DB)
    questions(tagged)
    #exit()
    if params["PROCESS"] != 0:
        process(faces_db, path_hash, params)
        save_faces_db(FACES_DB, faces_db, path_hash, tagged)    
    # Delete tags
    delete_tags(params["INPUT_DIR"], tagged, path_hash, params["TO_DELETE"])
    if params["FIND"]:
        find(faces_db, path_hash, tagged, params)
        save_faces_db(FACES_DB, faces_db, path_hash, tagged)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Error: {e}")
        exit(0) 
