# demo

Tools that make films and pictures of AutoPCB from real runs. The boards, their open connections and their search times come from the run; from one board to the next the film draws, counts and tells the time evenly. They need KiCad 10, `PySide6-Essentials` and, for films, `ffmpeg`.

```sh
# Strip a copy of a board down to its locked VCC tracks, route it and keep every better board.
python scripts/run.py --project . demo record BOARD.kicad_pro results/film --keep VCC
# Make results/film/routing.mp4 and routing.gif of that run.
python scripts/run.py --project . demo film results/film --credit "Board: ..." --computer "a 4-core computer"
# Photograph the finished board while it turns in KiCad's 3D view.
python scripts/run.py --project . demo turn results/film/project/BOARD.kicad_pcb results/film/turn
# Press the buttons of the real desktop window on a copy and photograph each step.
python scripts/run.py --project . demo window COPY.kicad_pro results/film/window
```

`record` and `film` never change the project that they start from. `turn` keeps the pictures that its folder already has, so give another board, count, zoom or size a new folder. `window` works on the project it is given, so give it a copy. Name the owner and the licence of the board in `--credit`: most KiCad demo boards are CC BY-SA 4.0, which also covers pictures of the routed copy, and some do not allow commercial use.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`__init__.py`](__init__.py) | The demo tools, with no code of their own. | None | None |
| [`bare_project.py`](bare_project.py) | Copy a KiCad project and take the tracks off the copy's board, except those of named nets, which it locks. | `core/kicad_sexpr`, `core/project` | `record_run.py`, `verification` (1) |
| [`board_film.py`](board_film.py) | Turn a recorded run into a film and an animation with captions, the open connections and the run's clock. | `autopcb/board_view`, `autopcb/desktop`, `track_growth.py`, `video_file.py`, `PySide6` | `core` (1), `verification` (1) |
| [`record_run.py`](record_run.py) | Route, apply and verify a bare copy of a project and keep every better board with its time. | `autopcb`, `bare_project.py` | `core` (1), `verification` (1) |
| [`track_growth.py`](track_growth.py) | Draw the new tracks of a board as if they were laid one by one. | `autopcb/board_view`, `PySide6` | `board_film.py`, `verification` (1) |
| [`turntable.py`](turntable.py) | Photograph a board in 3D with KiCad while it turns. | `autopcb/native` | `core` (1), `verification` (1) |
| [`video_file.py`](video_file.py) | Write pictures to an MP4 video or an animation with `ffmpeg`. | `PySide6`, `ffmpeg` | `board_film.py` |
| [`window_pictures.py`](window_pictures.py) | Use the real desktop window on a project and photograph each step. | `autopcb/desktop`, `PySide6` | `core` (1) |
