# music-player-tui
Music Player TUI. Only vibecode.

## Features:

* Loop (list & track)
* Randomize list
* Thumbnail in terminal (required truecolor support)
* Progress Bar
* Support MP3 & FLAC formats
* Graphic visualization equalizer

## Controls:

q - previous track<br>
w - pause<br>
e - next track<br>

r - randomize toggle<br>
c - loop toogle<br>

## Using

```python
python3 -m venv myenv
source myenv/bin/activate
pip install -r requirements.txt
python music.py MUSIC_FOLDER
```

### Required:

Python 3<br>
Terminal with TrueColor support<br>
python-vlc<br>
mutagen<br>
pillow<br>
numpy<br>

## Screenshots:

![Screenshot1](screenshots/image_2026-02-13_18-44-37.png)
![Screenshot1](screenshots/image_2026-02-13_18-45-39.png)
![Screenshot1](screenshots/image_2026-02-13_18-46-37.png)