# Security

## Reporting a problem

Please do not open a public issue. Use **Report a vulnerability** in the
[Security tab](https://github.com/Santi-49/Facefinder/security) of the repository, and say how to
repeat it. Do not send real photos or databases.

Only the last version gets fixes. The program updates by itself.

## What it protects

- The photos are only read. They, the names and the faces never leave the computers of the house.
- The program answers only to its own window. Other web pages open in the computer cannot use it.
- Phones and televisions use addresses with a random key, and what changes the settings asks for a
  PIN. Paired computers check who the other one is, and talk encrypted.
- Updates and models are checked against a known SHA-256 before they are used.

## What goes to the internet

- GitHub, to look for a new version every three hours and to download it.
- GitHub and Hugging Face, once, to download the models.
- OpenStreetMap, for the drawing of the map: it learns which area is being looked at.
- GitHub again if *Guía en internet* is opened.

There is no telemetry. The report of *Ajustes, Avanzado* is a file that only the user can send.
