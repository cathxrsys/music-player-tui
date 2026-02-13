import curses
import sys
import time
import random
import io
import ctypes
import re
import bisect
from pathlib import Path
from dataclasses import dataclass
from enum import Enum

import vlc
import numpy as np
from mutagen import File as MutagenFile
from mutagen.flac import FLAC
from PIL import Image


# ==========================================================
# Models
# ==========================================================

class LoopMode(Enum):
    OFF = 0
    TRACK = 1
    PLAYLIST = 2


@dataclass
class Track:
    path: Path
    title: str
    artist: str
    duration: float
    cover: Image.Image | None
    bitrate_kbps: int | None = None


# ==========================================================
# Library
# ==========================================================

class Library:
    SUPPORTED = {".mp3", ".flac", ".wav"}

    def __init__(self, root: Path):
        self.root = root

    def scan(self):
        tracks = []
        if not self.root.exists():
            return []

        for file in self.root.rglob("*"):
            if file.suffix.lower() not in self.SUPPORTED:
                continue

            try:
                audio = MutagenFile(file, easy=False)
                if not audio: continue
                
                duration = audio.info.length if audio.info else 0
                bitrate_kbps = None
                if audio.info and hasattr(audio.info, "bitrate"):
                    bitrate = getattr(audio.info, "bitrate", None)
                    if isinstance(bitrate, (int, float)) and bitrate > 0:
                        bitrate_kbps = int(round(bitrate / 1000))

                title = file.stem
                artist = "Unknown"
                cover = None

                if file.suffix.lower() == ".flac":
                    flac = FLAC(file)
                    title = flac.get("title", [title])[0]
                    artist = flac.get("artist", [artist])[0]
                    if flac.pictures:
                        cover = Image.open(io.BytesIO(flac.pictures[0].data))
                elif audio:
                    title = str(audio.get("TIT2", [title])[0])
                    artist = str(audio.get("TPE1", [artist])[0])

                tracks.append(Track(file, str(title), str(artist), duration, cover, bitrate_kbps))
            except Exception:
                continue

        tracks.sort(key=lambda x: x.path.name)
        return tracks


# ==========================================================
# Playlist
# ==========================================================

class Playlist:
    def __init__(self, tracks):
        self.tracks = tracks
        self.index = 0
        self.random = False
        self.loop = LoopMode.OFF
        self.history = []

    def current(self):
        return self.tracks[self.index] if self.tracks else None

    def next(self):
        if not self.tracks: return
        old_index = self.index
        if self.random:
            self.index = random.randint(0, len(self.tracks) - 1)
        else:
            self.index = (self.index + 1) % len(self.tracks) if self.loop == LoopMode.PLAYLIST else min(self.index + 1, len(self.tracks) - 1)
        self.history.append(old_index)

    def previous(self):
        if self.history: self.index = self.history.pop()
        else: self.index = max(0, self.index - 1)


# ==========================================================
# Dual VLC Engine
# ==========================================================

class DualVLC:
    def __init__(self, bars=64):
        self.bars = bars
        self.spectrum = np.zeros(bars)
        self.player_instance = vlc.Instance("--no-video --quiet")
        self.player = self.player_instance.media_player_new()
        self.analyzer_instance = vlc.Instance("--no-video --aout=dummy --quiet")
        self.analyzer = self.analyzer_instance.media_player_new()
        self._setup_audio_callback()

    def _setup_audio_callback(self):
        @ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_uint, ctypes.c_int64)
        def play_cb(opaque, samples, count, pts):
            pcm = np.ctypeslib.as_array(samples, shape=(count,))
            usable = (len(pcm) // 2) * 2
            if usable < 2: return
            mono = pcm[:usable].reshape(-1, 2).mean(axis=1).astype(np.float32)
            windowed = mono * np.hanning(len(mono))
            fft = np.abs(np.fft.rfft(windowed))
            freqs = np.fft.rfftfreq(len(mono), 1 / 44100)
            band_edges = np.logspace(np.log10(20), np.log10(10000), self.bars + 1)
            values = []
            for i in range(self.bars):
                idx = np.where((freqs >= band_edges[i]) & (freqs < band_edges[i+1]))[0]
                values.append(np.mean(fft[idx]) if len(idx) else 0)
            self.spectrum = np.clip(np.sqrt(np.array(values)) * np.linspace(0.75, 1.0, self.bars) * 0.0012, 0, 1)

        self._play_cb = play_cb
        self.analyzer.audio_set_callbacks(self._play_cb, None, None, None, None, None)
        self.analyzer.audio_set_format("S16N", 44100, 2)

    def load(self, track):
        m1, m2 = self.player_instance.media_new(str(track.path)), self.analyzer_instance.media_new(str(track.path))
        self.player.set_media(m1); self.analyzer.set_media(m2)

    def play(self): self.player.play(); self.analyzer.play()
    def pause(self): self.player.pause(); self.analyzer.pause()
    def is_playing(self): return self.player.is_playing()
    def finished(self): return self.player.get_state() == vlc.State.Ended
    def get_spectrum(self): return self.spectrum.copy()
    def get_position_seconds(self, duration_hint=None):
        ms = self.player.get_time()
        return ms / 1000.0 if ms >= 0 else 0.0


# ==========================================================
# Renderer
# ==========================================================

class Renderer:
    MAX_HEIGHT = 18

    def __init__(self, stdscr):
        self.stdscr = stdscr
        curses.curs_set(0)
        curses.start_color()
        curses.use_default_colors()
        self.cached_colors = None
        self.lyric_dim_attr = curses.A_DIM
        if curses.has_colors():
            try:
                curses.init_pair(10, 8, -1)
                self.lyric_dim_attr = curses.color_pair(10)
            except curses.error: pass

    def draw(self, playlist, engine, lyric_prev="", lyric_current="", lyric_next=""):
        h, w = self.stdscr.getmaxyx()
        track = playlist.current()
        if not track: return

        position = engine.get_position_seconds(track.duration)
        lyric_top, lyric_bottom = 3, 5
        cover_size = min(h // 3, w // 4)
        cover_top = max(lyric_bottom + 2, (h - cover_size) // 2 - 2)
        progress_y = min(h - 2, cover_top + cover_size + 1)

        self._prepare_colors(track.cover, w)
        for y in [1, lyric_top, lyric_top+1, lyric_top+2, progress_y]: self._clear_row(y, w)

        self._draw_header(track, playlist, engine, w, 1)
        self._draw_track_meta(track, w, 1)
        self._draw_lyric_triplet(lyric_prev, lyric_current, lyric_next, w, lyric_top)
        self._draw_progress(position, track.duration, w, progress_y)

        self.stdscr.refresh()

        # Отрисовка спектра и обложки (блокируем только строки текста и саму картинку)
        blocked_rows = {1, lyric_top, lyric_top+1, lyric_top+2, progress_y}
        blocked_rows.update(range(cover_top, cover_top + cover_size))

        self._draw_spectrum(h-2, w, engine.get_spectrum(), lyric_bottom+1, blocked_rows)
        self._draw_cover(track.cover, cover_top, w, cover_size)
        sys.stdout.flush()

    def _clear_row(self, y, w):
        try: self.stdscr.addstr(y, 0, " " * (w - 1))
        except curses.error: pass

    def _prepare_colors(self, cover, w):
        if not cover: self.cached_colors = [(255, 255, 255)] * w
        else:
            img = cover.resize((w, 1)).convert("RGB")
            self.cached_colors = [img.getpixel((x, 0)) for x in range(w)]

    def _draw_header(self, track, playlist, engine, w, y):
        icon = "▶" if engine.is_playing() else "⏸"
        loop = {LoopMode.OFF: "", LoopMode.TRACK: " 🔂", LoopMode.PLAYLIST: " 🔁"}[playlist.loop]
        text = f"{icon} {track.artist} — {track.title}{' 🔀' if playlist.random else ''}{loop}"
        try: self.stdscr.addstr(y, max(0, (w - len(text)) // 2), text[:w-1])
        except curses.error: pass

    def _draw_lyric_triplet(self, p, c, n, w, y):
        for i, (txt, attr) in enumerate([(p, self.lyric_dim_attr), (c, curses.A_BOLD), (n, self.lyric_dim_attr)]):
            try: self.stdscr.addstr(y+i, max(0, (w - len(txt or "")) // 2), (txt or "")[:w-1], attr)
            except curses.error: pass

    def _draw_track_meta(self, track, w, y):
        ext = track.path.suffix.upper().lstrip(".")
        text = f"{ext} • {track.bitrate_kbps} kbps" if track.bitrate_kbps else ext
        try: self.stdscr.addstr(y, max(0, w - len(text) - 2), text[:w-1])
        except curses.error: pass

    def _draw_spectrum(self, base_y, w, spectrum, reserved_top, blocked):
        bars = len(spectrum)
        for y in range(base_y - self.MAX_HEIGHT, base_y + 1):
            if y >= reserved_top and y not in blocked:
                sys.stdout.write(f"\033[{y+1};1H" + " " * w)
        for x in range(w):
            h = int(spectrum[int((x/w)*bars)] * self.MAX_HEIGHT)
            r, g, b = self.cached_colors[x]
            for j in range(h):
                y = base_y - j
                if y >= reserved_top and y not in blocked:
                    sys.stdout.write(f"\033[{y+1};{x+1}H\033[38;2;{r};{g};{b}m█\033[39m")

    def _draw_progress(self, pos, dur, w, y):
        if dur <= 0: return
        bar_w = min(40, w - 20)
        filled = int((pos / dur) * bar_w)
        text = f"[{'█'*filled}{'░'*(bar_w-filled)}] {int(pos)//60:02}:{int(pos)%60:02}"
        try: self.stdscr.addstr(y, max(0, (w - len(text)) // 2), text[:w-1])
        except curses.error: pass

    def _draw_cover(self, image, top, w, size):
        if not image: return
        if top > 0: # Очистка строки строго НАД обложкой
            sys.stdout.write(f"\033[{top};1H" + " " * w)
        left = (w - size * 2) // 2
        img = image.resize((size, size)).convert("RGB")
        for y in range(size):
            sys.stdout.write(f"\033[{top+y+1};{left+1}H")
            for x in range(size):
                r, g, b = img.getpixel((x, y))
                sys.stdout.write(f"\033[48;2;{r};{g};{b}m  \033[49m")


# ==========================================================
# App
# ==========================================================

class MusicApp:
    def __init__(self, music_dir):
        self.playlist = Playlist(Library(Path(music_dir)).scan())
        self.engine = DualVLC()
        self.current_lyrics, self.current_lyrics_times = [], []

    def _parse_lrc(self, path):
        if not path.exists(): return [], []
        lines, pattern = [], re.compile(r"\[(\d+):(\d+)(?:\.(\d+))?\]")
        try:
            content = path.read_bytes().decode("utf-8-sig", errors="replace")
            for line in content.splitlines():
                matches = list(pattern.finditer(line))
                txt = pattern.sub("", line).strip()
                for m in matches:
                    ms = int(m.group(3).ljust(3, "0")[:3]) if m.group(3) else 0
                    lines.append((int(m.group(1))*60 + int(m.group(2)) + ms/1000, txt))
            lines.sort()
            return lines, [x[0] for x in lines]
        except: return [], []

    def _current_lyric_triplet(self):
        if not self.playlist.tracks: return "", "No Music Found", ""
        if not self.current_lyrics: return "", "", ""
        now = self.engine.get_position_seconds()
        idx = bisect.bisect_right(self.current_lyrics_times, now) - 1
        p = self.current_lyrics[idx-1][1] if idx > 0 else ""
        c = self.current_lyrics[idx][1] if idx >= 0 else ""
        n = self.current_lyrics[idx+1][1] if idx+1 < len(self.current_lyrics) else ""
        return p, c, n

    def run(self, stdscr):
        renderer = Renderer(stdscr)
        if not self.playlist.tracks: return
        self._load_current(); self.engine.play()
        stdscr.nodelay(True)
        time.sleep(0.2) # Даем время на загрузку первой обложки

        while True:
            p, c, n = self._current_lyric_triplet()
            renderer.draw(self.playlist, self.engine, p, c, n)
            if self.engine.finished():
                self.playlist.next(); self._load_current(); self.engine.play(); time.sleep(0.1)
            
            key = stdscr.getch()
            if key != -1:
                k = chr(key).lower()
                if k == " ": self.engine.pause() if self.engine.is_playing() else self.engine.play()
                elif k == "e": self.playlist.next(); self._load_current(); self.engine.play(); time.sleep(0.1)
                elif k == "q": self.playlist.previous(); self._load_current(); self.engine.play(); time.sleep(0.1)
                elif k == "r": self.playlist.random = not self.playlist.random
                elif k == "c": self.playlist.loop = LoopMode((self.playlist.loop.value + 1) % 3)
                elif k == "x": break
            time.sleep(0.03)

    def _load_current(self):
        t = self.playlist.current()
        if not t: return
        self.engine.load(t)
        lrc = t.path.with_suffix(".lrc")
        self.current_lyrics, self.current_lyrics_times = self._parse_lrc(lrc)

def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "./music"
    curses.wrapper(lambda stdscr: MusicApp(path).run(stdscr))

if __name__ == "__main__":
    main()