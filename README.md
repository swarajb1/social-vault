# social-vault

Save social media posts to your own computer. The project is organised into **modes**. Each mode is a Python package under `src/` with its own commands.

| Mode | What it does | Interface |
|---|---|---|
| [`public-reels`](src/public_reels/) | Downloads public Instagram pictures, carousels and reels, and Facebook reels | Command line |

> **Public posts only (Facebook: reels only).** The `public-reels` mode doesn't log in or use cookies. Private and restricted posts aren't supported, and neither are public posts that require a login to open. Save only your own posts or posts you have permission to save. Public doesn't mean free to reuse, and platforms may restrict automated downloading in their terms.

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

3. Add one link per line. Replace these placeholders with real links:

   ```text
   # Instagram post (pictures, carousel or video)
   https://www.instagram.com/p/POST_ID/

   # Instagram reel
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
| `make insta-saved-download` | Downloads and marks your [saved Instagram links](#saved-instagram-links) |
| `make list` | Lists saved posts |
| `make test` | Runs the offline checks |

These commands currently run the `public-reels` mode. If you call `poetry run public-reels download` directly, run it from the project root, because the app looks for `private_data/links.txt` and `downloads/` in the current folder.

## Supported links

Links must start with `https://`. Query strings such as `?igsh=...` are accepted.

| Platform | Hosts | Paths |
|---|---|---|
| Instagram | `instagram.com`, `www.instagram.com` | `/p/ID`, `/reel/ID`, `/reels/ID` |
| Facebook | `facebook.com`, `www.facebook.com`, `m.facebook.com` | `/reel/ID` |

Facebook share links, `fb.watch` links and Instagram links with a username in the path are rejected. Facebook picture and multi-item posts aren't supported.

What gets saved depends on the link:

| Link | What is saved |
|---|---|
| Instagram `/p/ID` | A single picture, every item in a carousel, or a video. `?img_index=` is ignored, so the whole carousel is saved. |
| Instagram `/reel/ID` or `/reels/ID` | One video. A link that has no video fails, so use the `/p/ID` form for pictures. |
| Facebook `/reel/ID` | One video. |

A picture is saved only if Instagram marks the item as a picture. If it marks an item as a video but no video comes back, the whole post fails instead of saving the cover image. This relies on a private part of `yt-dlp`. If an update changes it, `/p/` links fail with a message rather than guessing.

## The links file

- Blank lines and lines starting with `#` are ignored.
- The app only reads the file. It never changes or clears it.
- A bad or failed link is reported with its line number, and the other links still run. The command then exits with an error.
- Every run reads the whole file. A post that's already saved isn't downloaded again unless one of its files is missing.

## Saved Instagram links

For a long list, such as your Instagram saved posts, use a separate file: `private_data/saved-posts/instagram/links.txt`. It follows the same rules as the links file, but accepts Instagram links only. It uses the same download steps and folders, still without login or cookies. This command doesn't read your saved list or unsave anything.

```bash
make insta-saved-download               # try 10 links
make insta-saved-download LIMIT=all     # try the rest
make insta-saved-download RETRY=1       # also try failed links again
```

Each post is marked in `status.csv` next to the links file:

| Column | Meaning |
|---|---|
| `post_id`, `link` | The post and the link used |
| `status` | `available`: all received files and the description CSV rows were saved. `failed`: the post wasn't completed. |
| `reason` | The error for a failed post. A restricted post, network problem or site change can all cause one. |
| `checked_at` | When the mark last changed, in UTC |

- The links file is never changed. The status file is replaced safely after each mark. If the app can't read it, the run stops without changing it. Close it in spreadsheet apps before a run, and don't save over it from one.
- `LIMIT` counts links the app tries to download. Posts already saved don't count, but they're added to the run's description CSV.
- There's a random 10 to 20 second pause between download attempts.
- The run stops after 5 failures in a row, or when it recognises a rate limit. A rate-limited link isn't marked. The rate limit messages haven't been seen in a real run.
- Links marked `failed` are skipped until you use `RETRY=1`. Retries try new links first, then the ones that failed longest ago.
- A post with a missing or zero byte file is downloaded again.
- The command ends with an error if any link failed.

## Output

Everything is saved inside `downloads/` at the project root:

```text
downloads/
  instagram/    pictures and videos
  facebook/     videos
  sessions/     one CSV per download run
  vault.db      SQLite history, including links and original captions
  .work/        temporary files
```

### File names

```text
username__datetime__postid.jpg          single picture
username__datetime__postid.mp4          single video
username__datetime__01__postid.jpg      carousel, item 1
username__datetime__02__postid.mp4      carousel, item 2
```

- `username` is the account handle or, if there isn't one, the display name. Spaces and most symbols are replaced or removed. If nothing usable is left, it's `unknown`.
- `datetime` is when the post was published, in UTC, such as `20260101-093000Z`. If it isn't available, it's left out: `username__postid.mp4`.
- The two-digit number is the item's position, and only carousels have it.
- `postid` is the ID from the link.

A post is saved completely or not at all. If any item fails, none of its files are saved.

### Picture checks

Pictures must be JPEG, at most 30 MB, and come over `https` from Instagram's or Facebook's image servers without a redirect. Each one must decode and match the original size Instagram reports, so a crop or thumbnail is rejected.

### Session CSV

Each run that has at least one downloaded or already saved post creates a new CSV with two columns, `file_name` and `description` (the caption). There is one row per file, so every file in a carousel has the same description. It includes already saved posts that are still listed in `links.txt`. Failed links are left out, and each file appears once.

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
| `There is no video in this post` | A `/reel/` link must contain a video. For a picture, use the `/p/ID` form. |
| A download fails | Check that the post opens without a login. A removed post, network problem or rate limit can also cause this. |
| Downloads that used to work now fail | The site may have changed. From the project root, run `poetry update yt-dlp`, then run the tests and try a download. |

`make install` installs the versions in `poetry.lock`. It doesn't upgrade them.

## Development

```text
.gitignore             shared ignore rules
Makefile               commands
pyproject.toml         shared Poetry project
poetry.lock
README.md
private_data/          your links, not in Git
downloads/             saved files and history, not in Git
src/public_reels/
  cli.py               commands
  core.py              link checks, file names and download flow
  video.py             yt-dlp, ffprobe and ffmpeg
  pictures.py          picture fetching and checks
  store.py             files, SQLite and session CSV
  marks.py             status file for saved links
tests/test_core.py     offline checks
```

The offline checks cover link parsing, file names, links file reading, CSV output, error message cleanup, picture rules, the all-or-nothing save, status marks and the saved link run's limits, retries and stops. They need `ffmpeg` and don't download anything:

```bash
make test
```

### Adding a mode

1. Create a package for the mode under `src/`. Add its commands to the root `Makefile` under their own names, and check that the root `.gitignore` covers its generated files.
2. In the root `pyproject.toml`, add its entry under `packages`, its command under `[project.scripts]` and any new dependencies.
3. Run `poetry lock`, then `poetry install`.
4. Test every mode if a shared dependency changed.

Modes don't get separate download folders automatically. Before adding one, decide where it stores files and database records under `downloads/` so it doesn't clash with another mode. If a mode needs links, give it its own file in `private_data/`. Give each web app its own port if they need to run at the same time.

## Status and limitations

- The command line works. A local web page, planned for `127.0.0.1:5003`, isn't built yet.
- Real downloads have been tested with one single picture, carousels of 5 and 13 pictures, one Instagram reel and one Facebook reel.
- **A real carousel that mixes pictures and videos hasn't been tested.** It was only simulated by joining the data of a real picture and a real reel.
- All tested pictures were portrait. Square and landscape pictures, and picture order compared with the live post, haven't been checked.
- A real `/reels/` link and private posts haven't been tested. The saved links command has been run on five real links, not on a long list or one that hit a rate limit.
- Setup has been tested on only one Mac, which also had Homebrew's `yt-dlp` installed. It hasn't been tested on a clean machine.
