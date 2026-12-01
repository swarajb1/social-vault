# social-vault

Save social media posts to your own computer. The project is organised into **modes**. Each mode has its own folder for code and downloads. All modes share one Poetry setup, one `Makefile`, one `.gitignore` and the `private_data/` folder at the project root.

| Mode | What it does | Interface |
|---|---|---|
| [`public-reels`](public-reels/) | Downloads public Instagram and Facebook reels | Command line |

> **Public reels only.** The `public-reels` mode doesn't log in or use cookies. Private and restricted reels aren't supported, and neither are public reels that require a login to open. Save only your own posts or posts you have permission to save. Public doesn't mean free to reuse, and platforms may restrict automated downloading in their terms.

## Requirements

- macOS. It hasn't been tested on other systems.
- Python 3.12 or newer
- [Poetry](https://python-poetry.org/) 2
- `ffmpeg`, which includes `ffprobe`: `brew install ffmpeg`

## Quick start

1. Install the dependencies from the project root:

   ```bash
   poetry install
   ```

2. Create the links file:

   ```bash
   mkdir -p private_data
   touch private_data/links.txt
   ```

3. Add one reel link per line. Replace these placeholders with real links:

   ```text
   # Instagram
   https://www.instagram.com/reel/REEL_ID/

   # Facebook
   https://www.facebook.com/reel/1234567890
   ```

4. Download them:

   ```bash
   make download
   ```

## Commands

Run these from the project root:

| Command | What it does |
|---|---|
| `make` | Shows the available commands |
| `make install` | Installs the locked dependencies |
| `make download` | Downloads every link in `private_data/links.txt` |
| `make list` | Lists saved reels |
| `make test` | Runs the offline checks |

These commands currently run the `public-reels` mode. If you call `poetry run public-reels download` directly, run it from `public-reels/`, because the app looks for `../private_data/links.txt` and `downloads/` relative to the current folder.

## Supported links

Links must start with `https://`. Query strings such as `?igsh=...` are accepted.

| Platform | Hosts | Paths |
|---|---|---|
| Instagram | `instagram.com`, `www.instagram.com` | `/p/ID`, `/reel/ID`, `/reels/ID` |
| Facebook | `facebook.com`, `www.facebook.com`, `m.facebook.com` | `/reel/ID` |

Facebook share links, `fb.watch` links and Instagram links with a username in the path are rejected. Photo and multi-item posts aren't supported.

## The links file

- Blank lines and lines starting with `#` are ignored.
- The app only reads the file. It never changes or clears it.
- A bad or failed link is reported with its line number, and the other links still run. The command then exits with an error.
- Every run reads the whole file. A reel that's already saved isn't downloaded again unless its video file is missing.

## Output

Everything is saved inside `public-reels/downloads/`:

```text
downloads/
  instagram/    videos
  facebook/     videos
  sessions/     one CSV per download run
  vault.db      SQLite history, including links and original captions
  .work/        temporary files
```

### File names

```text
username__datetime__postid.mp4
```

- `username` is the account handle or, if there isn't one, the display name. Spaces and most symbols are replaced or removed. If nothing usable is left, it's `unknown`.
- `datetime` is when the reel was posted, in UTC, such as `20260101-093000Z`. If it isn't available, it's left out: `username__postid.mp4`.
- `postid` is the ID from the link.

### Session CSV

Each run that has at least one downloaded or already saved reel creates a new CSV with two columns, `file_name` and `description` (the caption). It includes already saved reels that are still listed in `links.txt`. Failed links are left out, and each reel appears once.

Captions can span several lines. In the CSV, a caption starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'` to reduce the risk of a spreadsheet running it as a formula. This isn't a guarantee for every spreadsheet app. The database keeps the original caption.

### Video format

The app converts VP9 video to H.264, which fixed a playback problem with a test Instagram reel. Conversion can make the file much larger. Other codecs, including AV1, are left unchanged and may not play on every device. If conversion fails, the original is kept in `downloads/.work/`, and the error shows its path.

## Private data

The root `.gitignore` excludes `private_data/`, `downloads/` and `temp/`. This doesn't encrypt them. Your links and the captions are stored as plain text on your computer.

## Troubleshooting

| Problem | What to try |
|---|---|
| `cannot read .../links.txt` | Create the file at the path shown and save it. |
| `ffmpeg and ffprobe not found` | Run `brew install ffmpeg`. |
| `Unsupported URL` | Check the link against [Supported links](#supported-links). |
| A download fails | Check that the reel opens without a login. A removed post, network problem or rate limit can also cause this. |
| Downloads that used to work now fail | The site may have changed. From the project root, run `poetry update yt-dlp`, then run the tests and try a download. |

`make install` installs the versions in `poetry.lock`. It doesn't upgrade them.

## Development

```text
.gitignore             shared ignore rules
Makefile               commands
pyproject.toml         shared Poetry project
poetry.lock
private_data/          your links, not in Git
public-reels/
  src/public_reels/
    cli.py             commands
    core.py            link checks, file names and download flow
    video.py           yt-dlp, ffprobe and ffmpeg
    store.py           files, SQLite and session CSV
  tests/test_core.py   offline checks
```

The offline checks cover link parsing, file names, links file reading, CSV output and error message cleanup. They don't download anything:

```bash
make test
```

### Adding a mode

1. Create a folder for the mode with its own code. Add its commands to the root `Makefile` under their own names, and check that the root `.gitignore` covers its generated files.
2. In the root `pyproject.toml`, add its entry under `packages`, its command under `[project.scripts]` and any new dependencies.
3. Run `poetry lock`, then `poetry install`.
4. Test every mode if a shared dependency changed.

Modes keep their code and downloads separate. If a mode needs links, give it its own file in `private_data/`. Give each web app its own port if they need to run at the same time.

## Status and limitations

- The command line works. A local web page, planned for `127.0.0.1:5003`, isn't built yet.
- Real downloads have been tested with only one Instagram `/p/` reel and one Facebook reel.
- Instagram `/reel/` and `/reels/` links have only been checked offline. Private reels, photo or multi-item posts and long link lists haven't been tested.
- Setup has been tested on only one Mac, which also had Homebrew's `yt-dlp` installed. It hasn't been tested on a clean machine.
