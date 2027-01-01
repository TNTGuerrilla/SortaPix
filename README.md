# SortaPix: A local photo storage and management system

SortaPix is a privacy-focused media management system designed as a local alternative to Google Photos, OneDrive, iCloud, etc. It performs automatic analysis and categorization of images and videos using light-weight AI models, making it able to run on low end hardware like a mini PC or low-powered home server.
The web interface allows users to upload, search, organize, and manage media files entirely offline, and can be accessed by any device on your local network.

## Features:

- Automated face, object, scene, and text analysis of photos and videos, run entirely on your own machine

- Local facial recognition and grouping with OpenCV's YuNet and SFace models, with tools to rename, merge, correct, and hide people, and to remove things mistaken for a face

- Tags for everyday objects, from an object detector trained on Open Images (YOLOv8s) together with SigLIP 2

- Scene recognition (Places365) for classifying environments (e.g., beach, forest, office)

- Description search using SigLIP 2: type something like "dog on a beach at sunset" and find matching photos even if nothing was tagged that way. Results come in two sections, exact tag matches ("Tagged") first, then description matches ("Looks like").

- Custom tags: teach SortaPix a tag of your own from example photos, then review how it ranks your library and choose where the cutoff falls

- Stacks: copies, bursts, and crops of the same shot are grouped under one tile, and can be unstacked or edited by hand

- View Similar finds photos and videos that look like the one you picked

- Optical Character Recognition (OCR) to find photos and videos by the words in them, such as "for sale"

- Dominant color analysis

- Timeline view with date-grouped media organization (file system date/time metadata)

- Places: photos and videos with GPS location data by the town they were taken in, like albums
- Map view of photos that have GPS location data. The map itself comes from [OpenFreeMap](https://openfreemap.org), so your browser asks that site for the areas you look at; your photos are not sent. Without the internet, only the places of your photos are shown

- Media scanning (automatically every hour, or manually via button)

- Shows how many photos and videos there are and how large they are, for the library and for each folder, and how long a scan still takes

- Drag-and-drop uploads of single files or whole folders

- Real-time updates via WebSockets (Allows you to see new media appear without refreshing)

- Video thumbnail generation, and video analysis that samples one frame every 5 seconds

- Built in media viewer that fills the window, with zoom, downloads, and a strip for the photos of a stack

- Actions per photo or video (rename, show details, hide, view similar, add to album, show in folder). None of them changes the file

- A name and password for each person. Everyone shares the same library, but can hide photos and people just for themselves

- Deleting files, only for the users you allow it, with 30 days to change your mind

- An Info panel beside an opened photo, with its date, camera, file, people and tags, and a small map of where it was taken

- Album and profile pages for browsing and organizing people and collections

- A library of any number of folders, also on a NAS or other computer, with a checkbox for each subfolder

- Settings page for the description search model size, updates, users, and your own web addresses

- A layout for phones, with a bar at the bottom, photos that fill the screen, and swiping between them

- Toggleable light/dark theme persists between sessions/per device.

## Technology Stack:

- Backend: FastAPI (Python 3.11+), SQLite, OpenCV, PyTorch, Ultralytics, open_clip, Pytesseract

- Frontend: HTML, CSS, JavaScript (vanilla), Jinja2 templates (custom), Leaflet and MapLibre GL JS (map)

- AI Models: YuNet and SFace (OpenCV Zoo), YOLOv8s (Open Images), SigLIP 2, ResNet18 (Places365), Tesseract OCR

### Directory Structure Overview

```
SortaPix/ # contains main files (main_web.py, main.py, config.py, requirements.txt, etc.)
├── analyzer/ # AI inference pipeline: detection, faces, embeddings, custom tags, stacks
├── backend/ # FastAPI app (api.py), scanner, search, gallery, and View Similar
├── database/ # SQLite schema and queries (db.py, stack_store.py)
├── data/
│ ├── people/ # Cropped facial thumbnails
│ ├── media/ # Contains metadata.db
│ ├── config.json # User-configurable settings
│ ├── clip_vocabulary.json # The tags SortaPix can give
│ ├── detector_labels.json # Which tag each class of the object detector becomes
│ ├── tag_vectors/ # What SigLIP 2 compares photos with, precomputed
│ └── tag_thresholds.json # Per-tag confidence thresholds
├── static/ # CSS, JavaScript, and map assets
├── templates/ # Jinja2 HTML templates
├── tests/ # pytest suite and evaluation tools
├── tools/ # Builders for the vocabulary and the tag vectors
├── utils/ # Image handling, OCR, color features, tag policy, logging
├── main_web.py # Entrypoint that starts the web server
├── launcher.py # Runs the server and puts updates in place
├── tray.py # The same without a window, with an icon next to the clock (Windows)
├── main.py # Command line scanner
├── config.py # Configuration loader and defaults
```

## Installing

### On Windows

1. Download `SortaPix-<version>-setup.exe` from the [releases page](https://github.com/TNTGuerrilla/SortaPix/releases/latest) and open it.
2. Windows may say that it protected your PC, because the setup program is not signed by a publisher that it knows. If you downloaded it from the page above, choose "More info" and "Run anyway".
3. Follow the steps. SortaPix opens in your browser at the end, and asks [where your photos are and who uses it](#12-set-it-up).

You need no administrator rights, except for two optional things that Windows asks about: letting other devices in your home network open SortaPix, and Tesseract, which reads the text in photos. To uninstall SortaPix, use "Installed apps" in the Windows settings.

### On Linux

Run this in a terminal, as the user who will use SortaPix:

```bash
curl -fLO https://github.com/TNTGuerrilla/SortaPix/releases/latest/download/install.sh && bash install.sh
```

It asks a few questions, and then SortaPix runs in the background, also on a computer without a screen. There, it shows a link for doing the setup on another device. It needs Python 3.11, 3.12 or 3.13, and systemd for running in the background. Afterwards, `sortapix` in a terminal lists what you can do, such as `sortapix open`, `sortapix restart`, `sortapix users` and `sortapix uninstall`.

### Good to know

- Installing needs an internet connection and 4 GB of free space, or 11 GB with an NVIDIA graphics card. The AI models are downloaded at the first start, about 1.6 GB more.
- Uninstalling never touches your photos. It asks whether to keep what SortaPix knows about them, such as tags, names, albums and users.
- SortaPix is made for your home network. Do not make it reachable from the internet, for example with port forwarding: connections are not encrypted, and SortaPix can do whatever the user who installed it can do. See [Opening SortaPix from other places](#opening-sortapix-from-other-places).
- **What was tried:** Windows 11, with the processor and with an RTX 3090, and Ubuntu 24.04 inside Windows (WSL), with the processor. It should also work on Windows 10, other Linux systems, and a Raspberry Pi with a 64-bit system, but nobody has tried those yet.

## Setup by Hand

You only need these steps to change the code of SortaPix, or to run it on macOS. They are written for Windows. On macOS or Linux, activate the virtual environment with `source .venv/bin/activate` in step 7.

### 1. Install Python (3.11 or newer, tested on 3.11.9)

- Download Python from [https://python.org](https://python.org) or search for python 3.11.9. Python 3.10 no longer works: the pinned numpy needs 3.11.
- During install, check the box that says "Add Python to PATH" and select "Disable Path Limit" on the next setup page.
- Complete the installation.

### 2. Install Git (Recommended)

- Download Git from [https://git-scm.com/](https://git-scm.com/).
- Install it with default settings.

### 3. Install Tesseract OCR (Recommended)

- Tesseract reads the text in your photos so it can be searched. Without it, SortaPix still runs but skips text extraction.
- On Windows, use the installer from [https://github.com/UB-Mannheim/tesseract/wiki](https://github.com/UB-Mannheim/tesseract/wiki) and keep the default install folder (`C:\Program Files\Tesseract-OCR`), which SortaPix finds automatically. If you install it somewhere else, set the path on the Settings page.

### 4. Install Visual Studio Code (Recommended)

- Download VSCode from [https://code.visualstudio.com/](https://code.visualstudio.com/).
- Install it normally.
- Inside VSCode, install the Python extension (published by Microsoft).

### 5. Download the Project Files

If you have Git installed:

- Open a terminal or command prompt.
- Run `git clone https://github.com/TNTGuerrilla/SortaPix.git`
- Then move into the folder with `cd SortaPix`

If you don't have Git:

- Download `sortapix-<version>.zip` from the [releases page](https://github.com/TNTGuerrilla/SortaPix/releases) and extract it somewhere easy to find.

### 6. Create a Virtual Environment

- Open a terminal inside the project folder (SortaPix).
- Run `python -m venv .venv`

### 7. Activate the Virtual Environment

- On Windows Command Prompt: `.venv\Scripts\activate`
- On Windows PowerShell: `.\.venv\Scripts\Activate.ps1`

(The easiest way to do this inside VS Code is to open a new terminal using the `Terminal` tab, then selecting the `New Terminal` option.)

After activating, the terminal prompt should show something like `(.venv)`.

### 8. Install Required Python Packages

- With the virtual environment active, run: `pip install -r requirements.txt`

If the PC has an NVIDIA graphics card, run `pip install -r requirements-gpu.txt` instead. It downloads about 3 GB more and makes analyzing new photos and videos about twice as fast, measured on an RTX 3090 with a fast processor. A PC with a slower processor gains more. For a card of the RTX 50 series, first change `cu126` to `cu128` on the three lines in that file. The Settings page shows whether the card is in use, and can turn it off. If the card is missing, too old, or runs out of memory, SortaPix uses the processor. The same command adds it to an existing installation.

### 9. Download the AI Models

There is nothing to download by hand. SortaPix fetches its models on the first start, which needs an internet connection and takes a few minutes: the YOLOv8 object detector (23 MB), SigLIP 2 for tags and description search (about 1.5 GB, or 4.5 GB for the "Large" size), the YuNet and SFace face models (about 39 MB), and Places365. Scans wait until they are ready, and the Photos page shows how far the download is. Model weights are not covered by the SortaPix license; see [Third-party models and licenses](#third-party-models-and-licenses).

The `data/media` and `data/people` folders are created automatically on first start.

### 10. Launch the Application

- **On Windows,** run `python main_web.py --tray` in the terminal, which you can close afterwards. SortaPix then runs without a window, with an [icon next to the clock](#the-icon-next-to-the-clock).
- **On macOS or Linux,** or to see in the terminal what SortaPix does, run `python main_web.py`. You should see output like `Uvicorn running on http://0.0.0.0:8000`. SortaPix stops when you close the terminal.

### 11. Open the Web Interface

- SortaPix opens in your web browser by itself when you start it. To open it again later, click its icon, or run `python main_web.py --open` in the project folder.
- From another device on your network, visit `http://<this computer's IP address>:8000`.

You should see the SortaPix homepage. To open it when you are away from home, see [Opening SortaPix from other places](#opening-sortapix-from-other-places).

"Show in Folder" and the window for choosing a folder open on the computer that runs SortaPix, so they are only offered there, in the browser that SortaPix opened itself. If they are missing on that computer, click the icon, or run `python main_web.py --open`. Other devices offer "Copy Address" and a text field instead.

### 12. Set It Up

SortaPix asks two things in the browser window that it opened:

1. **Where are your photos?** Press "Add Folder" for each folder. A NAS or another computer works too: choose the folder that has everything in it. If there are no photos on this computer yet, start with an empty folder for uploads. See [Folders](#folders).
2. **Who uses SortaPix?** Add yourself and others with a name and a password, or go on without a login. You can add users later, too. See [Users](#users).

The Photos page then fills while SortaPix looks through your folders, and says how far it is. The first time, that waits for the download of the AI models.

Until you finish these steps, SortaPix opens on no other device, so that nobody gets ahead of you. If the computer that runs SortaPix has no screen, run `python main_web.py --link` there. It shows a link for doing the setup on another device. Open the link there and press "Start". It works once, for 15 minutes.

- "Settings" has the size of the description search model. A larger one is more accurate, but slower, and uses more memory. It can also be turned off, and tagging then uses the smallest size. A change takes effect after a restart.

### 13. Start Using the App

- Put new photos and videos into one of your folders, or drag them onto the page to upload.
- Click "Detect New Media" to analyze and categorize your files. New files are also picked up by an automatic scan, a minute after SortaPix starts and then every hour.
- Use Search, Albums, People, Custom Tags, and Map to browse your media.
- Use the options menu (three dots) on each photo or video to rename, view similar, hide, etc.

## The Icon Next to the Clock

On Windows, `python main_web.py --tray` starts SortaPix without a window. Its icon is next to the clock. Windows may hide it behind the small arrow there, and you can drag it out.

Click the icon to open SortaPix in your browser. Right-click it for the rest:

- **Map, Albums, Places** and the other pages open directly.
- **Detect New Media** looks through your folders now.
- **Install update** appears when there is a newer version. See [Updating](#updating).
- **Users and passwords** opens a window for what only this computer may do: reset a forgotten password, let someone delete files, remove a user or bring them back, sign someone in by itself on this computer, and turn the [login](#users) off or on. It also erases what SortaPix has stored about photos that are gone, and shows the log.
- **Start with Windows** starts SortaPix whenever you sign in to Windows. The browser stays closed then.
- **Restart** and **Quit**. Your other devices can only open SortaPix while it runs.

What the terminal would show is in `data/logs/sortapix.log`, without the list of opened pages. It is at most 1 MB large, and one older file is kept.

## Folders

SortaPix does not move, rename, change or delete the photos and videos in your folders. It only remembers where they are, and what it found out about them. There are two exceptions: it adds the files you upload, and a user you allow it can [delete files](#deleting-files).

- **Add Folder** works for folders on this computer, a USB drive, or a NAS or other computer (`\\NAS\Photos`, or its drive letter). SortaPix first shows its subfolders, all ticked, so that you can untick the ones you do not want. Beside each one it says how many photos and videos are in it, and how large they are. Nothing is added before you press "Add". Keep the other computer on, or its photos cannot be opened. From another device, adding a folder needs the [login](#users) to be on, since anyone on your network could look into any folder of your computer otherwise.
- **The checkboxes** say what is included. Unticking a subfolder hides its photos, and ticking it brings them back. To include only some subfolders, untick the folder itself, then tick those.
- **How far it is:** the button at the bottom of the menu shows how many files are done and about how long the rest takes. Press it to see each folder. On a phone it appears above the bottom menu while photos are added. Photos are added while SortaPix still counts the rest, and you can use everything meanwhile. When there is nothing to add, the button shows what is in your library (on a phone, look under "More").
- **Rescan** looks for new, changed and missing files in the chosen folder. All folders are scanned every hour, too.
- **Use for uploads** sends new uploads to the chosen folder. Until you choose one, they go to a folder named "SortaPix" in your Pictures, or in your home folder if OneDrive copies your Pictures to the cloud.
- **Remove** takes a folder off the list and hides its photos. Adding it again brings them back.
- **Change location** is for a new drive letter, a renamed NAS, or a folder that you moved. SortaPix compares the new place with what it knows, says how many photos it recognized, and changes nothing until you agree. Tags, people, albums and hidden photos stay as they are.
- Photos that are only in the cloud (OneDrive and similar) are left out, so that SortaPix does not download your whole collection. The page says how many. Choose "Always keep on this device" for them in File Explorer, then Rescan.
- When a drive or NAS is not connected, its photos stay in the library, and SortaPix notices when it is back.

`python main.py scan "D:/photos"` adds and scans a folder from the terminal.

**Hiding:** "Hide" in the options menu takes a photo out of view, and "Hide" on a person's page takes them off the People page. When you are signed in, both are only for you, and nobody else can tell. "Hide for everyone" is there too. The Hidden page brings both back. It also lists photos whose files are missing.

**Erasing:** SortaPix keeps what it knows about the photos of folders you remove or untick, so that they can come back. To erase that for good, use "Users and passwords" in the menu of the [icon](#the-icon-next-to-the-clock), or stop SortaPix and run `python main_web.py --erase` in the project folder. Both show what would go, ask first, and never touch the photos.

### Deleting files

Nobody can delete files until you allow it. Turn on the [users](#users). On the computer that runs SortaPix, right-click its icon, choose "Users and passwords" (or run `python main_web.py --users`), and choose who may. They then find "Delete file" in the options menu, and "Delete files" when several photos are selected.

A deleted file moves to a folder named `.sortapix-trash` at the top of its folder, so it stays on the same drive. For 30 days, "Restore" on the Hidden page puts it back where it was, with its tags, people and albums. After that, SortaPix erases the file and everything it knows about it. Only days on which SortaPix runs count, and nothing is erased while the folder is off your list or its drive is not connected.

If you ever start over with an empty library, the files in these trash folders stay there until you move or delete them yourself.

SortaPix refuses to delete a file that has changed since the last scan, or that is in the folder only through a link.

## On a phone

Open SortaPix's address in the phone's browser. Photos, Albums and People are in the bar at the bottom, and "More" has the rest. In an opened photo, swipe to the side for the next one, and tap the "i" at the top for its date, people, tags and place. Hold a photo in the gallery to select several. The phone's Back button closes what is open.

## Opening SortaPix from other places

These addresses work without any setup:

- `http://localhost:8000` on the computer that runs SortaPix
- That computer's IP address, including one from a VPN app such as Tailscale, ZeroTier, or Hamachi
- Its name on your home network, such as `http://my-pc:8000` or `http://my-pc.local:8000`, and its Tailscale name ending in `.ts.net`

**Away from home,** a VPN app is the simplest and safest way: install it on both devices, then open the IP address it gives the computer that runs SortaPix.

**With your own domain name,** for example through Cloudflare, open the Settings page on the computer that runs SortaPix, in the browser that SortaPix opened itself (click its icon, or run `python main_web.py --open`), type the name (such as `photos.example.com`) under "Your Own Web Addresses", and save. It works right away. SortaPix refuses names it does not know, because a harmful website could otherwise pose as SortaPix and reach your photos. Entering `*` accepts every name and turns this protection off. The setting is stored as `ALLOWED_HOSTS` in `data/config.json`.

**Warning:** The login is off if you skipped it during the setup. Without it, anyone who can open SortaPix's address can see your photos and change their tags, people, and albums, so add one before you use a public address.

### If your phone cannot open SortaPix

- Your phone has to be in the same network as the computer that runs SortaPix, and not in the guest network of your router.
- On the computer, "Settings" must say that other devices can open SortaPix.
- Windows has to let other devices in. If you did not allow that during the installation, or it treats your home network as a public one, start the setup program again. Leave "Let phones and computers in my home network open SortaPix" ticked, and answer "Yes" when it asks whether this is your home network. That only concerns SortaPix, and does not change your network settings.

## Users

Each person can have a name and password of their own. Everyone shares the same photos, tags, people and albums, and may change all of them. You can add them during the [setup](#12-set-it-up), or later:

1. On the computer that runs SortaPix, open "Settings" in the browser window that SortaPix opened, and choose "Add the first user". This turns the login on, so every device then asks for a name and password.
2. Add the others there, too. Each person finds "Account" behind the round picture at the top right, for their own password, picture and color.

With "Remember this device", a device stays signed in for 30 days, and otherwise for 8 hours.

**On the computer that runs SortaPix,** "Users and passwords" in the menu of the [icon](#the-icon-next-to-the-clock), or `python main_web.py --users` in the project folder, does what no user can do from another device: reset a forgotten password, remove a user or bring them back, let someone delete files, sign someone in by itself on this computer, and turn the login off or on.

After five wrong passwords, SortaPix makes that visitor wait, longer each time.

**What the login does not protect:** your photos are ordinary files, so whoever can open their folder can see them without SortaPix, also the hidden ones and those in the trash folder. Whoever uses the computer that runs SortaPix can give themselves a password. On a plain `http://` address, someone who can record the traffic on your network could read your password, so use `https://` or a VPN app outside your home.

## Updating

"Settings" shows which version you have, and whether there is a newer one. SortaPix asks GitHub once a week, which sends nothing about you or your photos, and you can turn that off there. All versions are listed on the [releases page](https://github.com/TNTGuerrilla/SortaPix/releases).

**To install a new version,** choose "Install update" in the menu of the [icon](#the-icon-next-to-the-clock), or open "Settings" and press "Install". While the [login](#users) is off, this works only on the computer that runs SortaPix, in the browser that SortaPix opened there, since anyone on your network could press the button otherwise. SortaPix then:

1. Downloads the new version, and checks that the maker of SortaPix has signed it. A changed or fake version is not installed, even if someone managed to put it on the releases page.
2. Installs changed Python packages beside the current ones. This needs free space, about 3 GB, or 10 GB with graphics card support, and keeps whichever of the two you have.
3. Restarts, backs up the program and the database to `data/updates/backup`, and tries the new version. If it does not start, or the power fails, the previous version and database are put back. On Windows, a small window shows how far the update is, and the Settings page shows it too.

Your photos, settings, and people are not touched. SortaPix is not available for a few minutes while it restarts.

**With git,** SortaPix only tells you about new versions. Stop it with `Ctrl+C`, or "Quit" in the menu of its icon, run `git pull`, activate the virtual environment (step 7 above), run the command from step 8 again, and start SortaPix.

**By hand,** for example without a virtual environment: stop SortaPix, copy the `data` folder somewhere safe, and extract `sortapix-<version>.zip` from the releases page over the old folder. Then run the command from step 8 again and start SortaPix. Do not use GitHub's "Source code" files for this, because their `data/config.json` and `data/blacklist.json` would replace yours.

Stay online for the first start, since a new version may need to download new models.

Photos and videos that are already in your library keep their tags and people. Improvements to the analysis only apply to files added after the update.

## Notes:

- Several photos or video frames are analyzed at once: one on a processor with 4 threads, three with 8 threads, and up to eight on larger ones. A graphics card allows more on a small processor, and a PC with little memory gets fewer. To choose the number yourself, for example to keep more of the processor free, add `"ANALYSIS_WORKERS": 2` to `data/config.json` and restart.
- Every video is analyzed, whatever its size or length, sampling one frame every 5 seconds. Long videos take longer to index, but memory use does not grow with file size, since only a few frames are held at a time.
- In videos, only faces at least 80 pixels across are recognized, and someone new is added to People only when they are seen in two or more sampled frames. Clips under 6 seconds have a single sampled frame, so one is enough there.

- Metadata is stored in SQLite (data/media/metadata.db)

- Real-time updates and loading are handled using WebSockets

- All classification and organization happens within the database, leaving the actual files and folders unchanged.

## Third-party models and licenses

The model weights are not part of this repository. They are downloaded separately, by you or automatically on first run, and each is covered by its own license, not by the SortaPix license. Check these before using SortaPix for anything beyond personal use.

| Component | Used for | License |
|---|---|---|
| YOLOv8s weights trained on Open Images V7 (`yolov8s-oiv7.pt`) and the `ultralytics` package | Object detection | AGPL-3.0 (Ultralytics also sells an Enterprise license) |
| YuNet face detector (`face_detection_yunet_2023mar.onnx`, OpenCV Zoo) | Face detection | MIT. Trained on WIDER FACE, whose annotations are CC BY-NC-ND 4.0 |
| SFace face recognizer (`face_recognition_sface_2021dec.onnx`, OpenCV Zoo) | Face recognition | Apache-2.0. The dataset this exact weight was trained on is not documented ([opencv/opencv_zoo#313](https://github.com/opencv/opencv_zoo/issues/313)) |
| SigLIP 2 weights (`timm/ViT-*-SigLIP2*`) through `open_clip` | Tags, description search and similar photos | Apache-2.0 (`open_clip` is MIT) |
| Places365 ResNet18 weights | Scene tags | CC BY (the Places365 repository code is MIT) |
| Tesseract OCR and `pytesseract` | Text in images | Apache-2.0 |

Places365: B. Zhou, A. Lapedriza, A. Khosla, A. Oliva, A. Torralba. "Places: A 10 million Image Database for Scene Recognition." IEEE Transactions on Pattern Analysis and Machine Intelligence, 2017. http://places2.csail.mit.edu

### Face recognition models

SortaPix uses OpenCV Zoo's YuNet detector (MIT) and SFace recognizer (Apache-2.0). They replaced InsightFace's `buffalo_l` pack, which is licensed for non-commercial research only. In a comparison on a hand-labelled set of photos they found slightly fewer faces and told people apart slightly less accurately than `buffalo_l`, while running about four times faster in half the memory. The licenses on the weights are permissive, but the training data is less clear. YuNet's dataset has restrictive terms, and SFace's is not documented (see the table above).

Face embeddings from different recognizers cannot be compared. On the first start after upgrading, SortaPix recomputes each saved person's embedding from their stored face crops; faces already tagged in analyzed photos keep their names.

- The first start after upgrading needs an internet connection once, to download the face models.
- A person cannot be recomputed if their saved crops are too small (under 50 px) or if no face is found in them again. The console log names each of these people.
- New photos of such a person are not matched, and they can come back as a new "Person N". To fix this, merge the new person into the known one, or correct one photo of them.

### Bundled third-party files

- Leaflet 1.9.4 (`static/leaflet.js`, `static/leaflet.css`, `static/images/`) - BSD-2-Clause, (c) 2010-2023 Vladimir Agafonkin, (c) 2010-2011 CloudMade
- Leaflet.heat 0.2.0 (`static/leaflet-heat.js`) - BSD-2-Clause, (c) 2014 Vladimir Agafonkin (`static/licenses/leaflet-heat.txt`)
- MapLibre GL JS 5.24.2 (`static/maplibre-gl.js`, `static/maplibre-gl.css`) - BSD-3-Clause, (c) 2023 MapLibre contributors, (c) 2020 Mapbox, with parts by others (`static/licenses/maplibre-gl.txt`)
- MapLibre GL Leaflet 0.1.4 (`static/leaflet-maplibre-gl.js`) - ISC, (c) 2021 MapLibre contributors, (c) 2014 Mapbox (`static/licenses/leaflet-maplibre-gl.txt`)
- Cropper.js 1.6.1 (`static/cropper.min.js`, `static/cropper.min.css`) - MIT, (c) 2015-present Chen Fengyuan (`static/licenses/cropper.txt`)
- Roboto (`static/fonts/roboto-*.woff2`) - SIL Open Font License 1.1, (c) 2011 The Roboto Project Authors (`static/licenses/roboto.txt`)
- Google Sans (`static/fonts/google-sans-*.woff2`) - SIL Open Font License 1.1, (c) 2025 The Google Sans Project Authors (`static/licenses/google-sans.txt`)
- Material Symbols, only the icons in use (`static/fonts/material-symbols-outlined.ttf`) - Apache-2.0, (c) Google LLC (`static/licenses/material-symbols.txt`)
- Names and places of towns (`backend/towns.npz`) - from GeoNames (https://www.geonames.org/), CC BY 4.0, changed as described in `static/licenses/geonames.txt`
- Open Images V7 class list (`tools/vocabulary/oidv7-class-descriptions-boxable.csv`), from which the detector vocabulary is derived - (c) Google LLC, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)

## Disclaimer

This project is not affiliated with, endorsed by, or associated with Google or any of its services. Any similarities in functionality or design are unintentional.

## License

Copyright (C) 2025-2026 TNTGuerrilla

SortaPix is licensed under the GNU Affero General Public License v3.0. See [LICENSE](LICENSE) for the full text. If you run a modified version of SortaPix as a network service, the AGPL requires you to offer its source code to that service's users. Third-party components keep their own licenses, listed above. Contributions are welcome.
