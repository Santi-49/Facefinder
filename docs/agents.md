# Commands for AI agents

They work on the library of the user in this computer, also with Facefinder open. Every answer is
JSON. An `error` says what to correct.

With the program installed, there is no console: ask for the answer in a file, which has to end in
`.json`, and read it.

```powershell
Start-Process -Wait "$env:LOCALAPPDATA\Programs\Facefinder\Facefinder.exe" 'agent --out "C:\Temp\answer.json" people'
```

From the code: `uv run --no-sync faces agent people`.

| Ask | Answer |
|---|---|
| `people` | People, and `groups` of faces without a name. `faces` are small pictures to look at |
| `trips` | Trips and days out, with their `key` |
| `search --person 4 --text nieve --from 2015` | Photos. Repeat `--person` for several, and add `--any` for any of them. Also `--trip KEY`, `--to YEAR` and `--limit 100` |
| `export "D:\Album" --trip KEY` | Copies the photos of a search to a folder |
| `name 31 "Marta"` | Names a group. If somebody is already called that, both become one |
| `undo` | Undoes the last `name` |

## Rules

1. `export`, `name` and `undo` only rehearse. Show the user what they answer, and repeat with
   `--apply` only if they agree.
2. Names are said by the user. Do not guess who somebody is from their face.
3. Never write, move or delete anything in the folders of their photos. `export` refuses it too.
4. The names, the faces and the photos are of real people. Do not send them anywhere unless the user
   asks for it.
5. After naming, the user may have to change the tab in Facefinder to see it.
