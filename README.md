# social-vault

Save social media posts to your own computer. The project is organised into **modes**. Each mode is a Python package under `src/` with its own commands.

| Mode | What it does | Interface |
|---|---|---|
| [`public-reels`](src/public_reels/) | Downloads public Instagram pictures, carousels and reels, and Facebook reels | Command line |
| [`saved-posts`](src/saved_posts/) | Collects your Instagram saved post links, downloads while logged in, and unsaves downloaded posts. | Command line, with Chrome |

> **Public posts only (Facebook: reels only).** The `public-reels` mode doesn't log in or use cookies; only [`insta-login-download`](#downloading-while-logged-in) downloads with your login. In `public-reels`, private and restricted posts aren't supported, and neither are public posts that require a login to open. Save only your own posts or posts you have permission to save. Public doesn't mean free to reuse, and platforms may restrict automated downloading in their terms.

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
| `make insta-login-download` | [**Logs in**, downloads, then **unsaves**](#downloading-while-logged-in) saved links that failed in public mode, or those in another links file |
| `make insta-saved-page-download` | [**Logs in**, opens your first saved post and moves on with the right arrow key: downloads each post publicly first, then with your login, then **unsaves** it](#downloading-from-the-saved-page) |
| `make insta-collect` | [Adds your saved post links](#saved-posts-mode) to the saved links file |
| `make insta-unsave` | [**Unsaves**](#unsaving) posts you've downloaded, link by link. `PREVIEW=1` only lists them. |
| `make insta-move-links` | Moves the last 200 Instagram links of `private_data/saved_posts_original.txt` to the end of the saved links file, in order. `COUNT=` sets another number. Links already in the saved links or status file are taken out but not added again. |
| `make insta-unsave-list` | Lists every downloaded link still to [unsave](#unsaving). Opens no Chrome and changes nothing. |
| `make test` | Runs the offline checks |

The `insta-login-download`, `insta-saved-page-download`, `insta-collect` and `insta-unsave` commands run the `saved-posts` mode. The others run `public-reels`. If you call `poetry run public-reels download` directly, run it from the project root, because the app looks for `private_data/links.txt` and `downloads/` in the current folder.

**Only one command that changes something runs at a time.** They share a lock, `private_data/.run.lock`. If one is running, the next stops at once with an error that names it, and changes nothing. The lock ends with the command, also after a crash or `Ctrl-C`, so never delete the file. `make insta-unsave-list`, `PREVIEW=1` runs and `public-reels list` only read, so they work at any time. The lock doesn't cover your own edits to a links file during a run.

### Terminal lines

Every line about a post has the same columns, padded so they line up: the counter, `Line N` when the link came from a links file, the link, the stage, then the message. A note about a post outside the run's count leaves the counter blank. A line wraps at 150 characters, and each wrapped row starts under the message column.

```text
[ 1/10] https://www.instagram.com/p/POST_ID/ : public    : downloaded: 9 files in downloads/instagram
[ 1/10] https://www.instagram.com/p/POST_ID/ : unsave    : unsaved
[ 2/10] https://www.instagram.com/p/POST_ID/ : public    : try 1 failed: ...
[ 2/10] https://www.instagram.com/p/POST_ID/ : logged in : downloaded: 1 file in downloads/instagram
```

| Stage | Meaning |
|---|---|
| `public` | A download without a login |
| `logged in` | A download with your login |
| `stored` | Already saved on disk; nothing was requested |
| `unsave` | The unsave result |
| `check` | Anything else: a preview entry, a passed-over post, an invalid link, a failed CSV write |

`insta-saved-page-download` also splits its totals by stage: `Downloaded 2 (public 1, logged in 1), ... failed 1 (public 0, logged in 1)`. The link column is padded for the usual 11-character post ID there, because the posts aren't known in advance; a longer ID pushes its line out.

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

For a long list, such as your Instagram saved posts, use a separate file: `private_data/saved-posts/instagram/links.txt`. It follows the same rules as the links file, but accepts Instagram links only, and **links are moved out of it once tried**: it holds the links still waiting. It uses the same download steps and folders, still without login or cookies. This command doesn't read your saved list or unsave anything.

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

- **Once a link is marked, every line of that post is removed from the links file.** The mark is written first, so a stopped run can leave a link in both files; the next run removes it. Comments, blank lines, invalid links, rate-limited links and untried links stay. Links already marked by an earlier run are moved without a download. Lines are matched by post ID, and the file is replaced safely after each removal.
- Each post a run downloads is also added to `completed.csv` next to the links file: `post_id`, `link`, `method` (`public`, `logged_in` for [`insta-login-download`](#downloading-while-logged-in), or `unknown` for downloads made before this file existed) and `downloaded_at` in UTC. Rows are only appended. A post downloaded again keeps its first row, and failed or already saved posts get none. `status.csv` still lists downloaded posts too.
- The status file is replaced safely after each mark. If the app can't read it, the run stops without changing it. Close it in spreadsheet apps before a run, and don't save over it from one.
- `LIMIT` counts links the app tries to download. Posts already saved don't count, but they're added to the run's description CSV.
- There's a 5 second pause between download attempts, the same as `make download`.
- Failed links don't stop the run; it stops only when it recognises a rate limit. A rate-limited link isn't marked. The rate limit messages haven't been seen in a real run.
- Links marked `failed` are taken from the status file. They're skipped until you use `RETRY=1`, or until [`insta-login-download`](#downloading-while-logged-in) tries them with your login. Retries try new links first, then the ones that failed longest ago.
- A post with a zero byte file is downloaded again once you add its link back to the links file. A post whose files were moved away or deleted isn't: `vault.db` still has it.
- The command ends with an error if any link failed.

## Saved posts mode

**Automating your account has risks.** Instagram's terms restrict automated access, so your account could be challenged, limited or disabled. Logging in often from a new browser profile may also trigger security checks. The waits between actions don't remove these risks.

```bash
make insta-collect                  # add saved post links to the saved links file
make insta-unsave PREVIEW=1         # list what would be opened; no Chrome
make insta-unsave LIMIT=1           # REALLY unsaves: opens one link
make insta-collect SCROLLS=all      # read the whole list; the default is 5 scrolls
```

Run these in a terminal. Google Chrome is required. Selenium may download the matching Chrome driver and keeps it in `~/.cache/selenium/`. The app turns off that downloader's usage statistics.

1. Chrome opens with a new temporary profile, so **every run logs in again**. The profile is deleted when the run ends. If the app or Chrome crashes, deletion isn't guaranteed.

   - **With a login file** at `zz_saved/logins/insta.json`, the app fills in Instagram's form once and presses Enter. It types only on the `www.instagram.com` login page, and doesn't print or log your login details. It never tries a second time.
   - **Without the file**, you log in yourself.
   - **Then it waits up to 30 seconds** and carries on. With a login file, the wait ends as soon as you're logged in or Instagram's login code page has loaded. Without one it is always the full 30 seconds, for you to log in. Then `insta-collect` opens your saved page, `insta-unsave` opens the first link. The 30 seconds start when the app presses Enter, when its attempt fails, or, without a login file, when the login page opens. If you aren't logged in by then, it stops, tries to log out and reports an error. A recognised rate-limit message stops it sooner. With a login file, if Instagram then asks for a login code, the terminal asks you for it and the app types it in. Type only the code there, not in Chrome. After each code it checks for up to 10 seconds that Instagram accepts it. If the code page is still showing, it asks again at once, up to 5 times. After 5 refused codes it stops at the login and closes Chrome, without trying to log out. Without a login file, 30 seconds may be too short to type your login and code yourself: run it again if so.

   The file looks like this:

   ```json
   {"username": "your login", "password": "your password"}
   ```

   **Your password is stored as plain text in that file.** The root `.gitignore` excludes `zz_saved/`, but ignoring isn't encryption. Limit the file to your own account with `chmod 600 zz_saved/logins/insta.json`. Delete it to go back to logging in yourself. Automatic login may be more likely to trigger Instagram's security checks.
2. For `insta-collect` only: the saved page's address is kept in `private_data/saved-posts/instagram/saved_url.txt`. **If that file is missing, there's no 30 second limit:** log in, open your All posts saved page yourself, then press Enter in the terminal.
3. `insta-collect` scrolls the list and reads posts before each scroll, because the page removes posts that move out of view. Every action waits for the page to finish loading, then a random 5 to 10 seconds.
4. **It tries to log out before Chrome closes**, after success, an error, a stop check, `Ctrl-C`, a normal stop signal or a closed terminal. This takes about half a minute or longer. Press `Ctrl-C` again to skip it.

If you see `LOG OUT NOT CONFIRMED`, you may still be logged in on Instagram's side. End that session from another Instagram login, in the list of places where you're logged in. The command exits with an error.

- Logout clicks `Settings`, then `Log out`, in Instagram's own menu. It needs the page in English.
- Logout is confirmed only by Instagram's logged-out page: a password box or account chooser, with no site menu.
- After a security check or rate limit, it tries once. It doesn't solve or dismiss a check, or navigate away from a security check page.
- A crash, forced quit, power loss or lost connection can prevent logout. After a forced quit, Chrome may stay open and logged in: close it yourself.

- `insta-collect` only appends posts that aren't already in the saved links file or its status file, comparing post IDs. It reads the file again before adding a link, so a link you add by hand during the run isn't repeated. It never changes existing lines.
- The run stops on a login page, security check or recognised rate-limit message. The message text checks haven't been seen in a real run. The app doesn't hide that the browser is automated.
- Reaching several scrolls with nothing new doesn't prove every saved post was found.

### Downloading while logged in

**This command changes your account: it unsaves each post once it's downloaded.** You don't get a chance to check the files first. "Downloaded" means no recorded file is empty, and the history and description CSV were written. It doesn't show that a file plays, or that a carousel has every item in the live post. Saving a post again may not restore its place or collections.

**This sends your logged-in session through `yt-dlp`, which isn't your browser.** Instagram's terms restrict automated collection. It can end the session, ask for a security check, or limit or disable your account. The pauses and stop rules don't remove this risk. Save only posts you have permission to save.

```bash
make insta-login-download PREVIEW=1                       # list the links; no Chrome, nothing changed
make insta-login-download LIMIT=1                         # REALLY unsaves: one link marked failed
make insta-login-download FILE=temp/batch.txt LIMIT=all   # every link in another file
```

- **Which links:** without `FILE`, those marked `failed` in `status.csv` that have no complete download. The saved links file isn't read or changed. With `FILE`, every Instagram link in it that has no complete download, plus downloaded ones with no finished unsave in the log. Those are only unsaved (`PREVIEW=1` shows them as `unsave only`) and go first. Then come untried links, then failed ones, tried longest ago first. `LIMIT` caps all of them together.
- **Each post:** download, then open its page in the same logged-in Chrome and [unsave it](#unsaving) in the same way as `insta-unsave`. A failed download stays saved. A post logged as `unsaved`, `not_saved` or `skipped` isn't opened again.
- It logs in as described above, then copies the browser's Instagram cookies into `yt-dlp` **in memory only**. They aren't written to a file or printed. It tries to log out when the run ends.
- There are **20 seconds between a post, including its unsave, and the next download**. The items of one carousel are downloaded together. Posts that only need unsaving use the browser waits: page load, then 5 to 10 seconds.
- Files, `vault.db`, `status.csv` and the session CSV work as in public mode. A failure's reason starts with `Logged in:`. The unsave columns are updated when the run starts and ends; during the run, `unsave_log.jsonl` records progress. If you unsave a restricted post and later lose access to it, you may not get it back.
- **It stops** if `yt-dlp` drops the session cookie, on HTTP 401, 403 or 429, on a message containing `checkpoint` or `challenge` or a recognised rate limit, or after 3 failures in a row. An HTTP 400 marks that post failed but never counts toward the 3 or the exit code. A skipped or unconfirmed unsave never stops the run. A link that stops a download isn't marked, except by the 3 failures rule. It doesn't restart itself. A security check that `yt-dlp` reports another way counts as an ordinary failure.

### Downloading from the saved page

**This command changes your account: it unsaves each post once it's downloaded,** as [`insta-login-download`](#downloading-while-logged-in) does, with the same risks.

```bash
make insta-saved-page-download LIMIT=1    # REALLY unsaves: one post
make insta-saved-page-download            # 10 posts
```

- **How it moves:** it logs in, opens your All posts saved page (from `saved_url.txt`, as `insta-collect` does) and clicks the first post. The post opens in a window over the saved page. After each post it presses the right arrow key for the next one. Chrome never opens a post's own link. If the next post doesn't show within 20 seconds, the run ends there: the end of your saved posts, or the page didn't move on.
- **Each post, before the next one:**
  1. Not downloaded yet: a public download without your login. If it fails, a second public try after 5 seconds. If that fails too, a download with your login after 5 seconds. The downloads use `yt-dlp` with the post's address, outside Chrome.
  2. Downloaded, now or earlier: the bookmark in the post window is clicked once and the window must then show `Save`. A failed download stays saved.
  3. A post that `vault.db` already has isn't downloaded again, even if its files were moved away. It's only unsaved, also when the log says it was unsaved or skipped before, and `status.csv` is updated when the run ends. A post with an empty file is downloaded again.
- **`LIMIT`** counts every post the walk handles, including those that are only unsaved. It must be a number: `all` isn't accepted. There's no preview. The saved links file isn't read or changed.
- **Unsaving in the window** follows the same rules as [unsaving](#unsaving): `attempt` is logged before the click, results go to `unsave_log.jsonl`, and a skipped or unconfirmed post doesn't stop the run. One difference: the post page is reloaded to confirm an unsave, but the window would close on a reload, so here only the icon turning to `Save` confirms it. One earlier unsave in this window looked done and the post later showed as saved again; why is unknown. Check your first ones on your phone.
- A public rate-limit message stops the run at once, without a retry or a login try, and the link isn't marked. Other public errors are only printed. The logged-in try's errors follow the stop rules of `insta-login-download`.
- Once a post is marked in `status.csv`, downloaded, only unsaved or failed, every line of it is removed from `private_data/saved_posts_original.txt`, the file `insta-move-links` takes links from, if it's there. Other lines are kept. A rate-limited post, or one the run didn't reach, stays.
- `completed.csv` records `public` or `logged_in` for each post, depending on which try worked. A post that fails all three tries is marked `failed` in `status.csv` with the logged-in error, starting with `Logged in:`.
- There are 20 seconds after each handled post, then the right arrow. Every click and key press waits for the page to load, then 5 to 10 seconds. The window stays open while a post downloads.
- Rate-limit words are looked for in pop-ups, and the post window counts as one, so a caption containing them stops the run.
- Public and logged-in requests come from the same internet connection within seconds of each other.
- **The window walk hasn't run on real Instagram.** That the window's bookmark uses the `Remove` and `Save` labels, that the right arrow moves to the next saved post, and that an unsave doesn't make it skip one are untested. Only the offline checks cover it. A skipped post prints what the window showed instead.

### Unsaving

**`make insta-unsave` changes your account.** It opens up to 10 links; set `LIMIT=1`, another number, or `LIMIT=all`. Any non-empty `PREVIEW` value only lists the links, without Chrome or a login. A preview can't tell whether a post is still saved.

**Which links:** those in `private_data/saved-posts/instagram/links.txt`, then those in `status.csv` next to it, where downloaded links are moved, in file order, where the post has been downloaded, with or without a login, and no recorded file is empty. Files moved away don't matter. Posts the log shows as `unsaved`, `not_saved` or `skipped` aren't opened again, even if you save one again later. Without `downloads/vault.db`, or with a log line it can't read, it stops before opening Chrome. Your saved posts page isn't visited.

**For each link,** it opens the post's own page. Only if the page shows that post with exactly one `Remove` bookmark icon, and no recorded file is empty, it logs the attempt, clicks that button once, reloads and looks for `Save`. Nothing else on a post is clicked. Before opening, clicking and reloading, it waits for the page to finish loading, then a random 5 to 10 seconds: about 25 seconds a post plus loading. The login form's steps, and the first action after the 30 second login wait, are paced the same way. A page that doesn't finish loading in 30 seconds stops the run.

Results go to `private_data/saved-posts/instagram/unsave_log.jsonl`, one line each:

| Result | Meaning |
|---|---|
| `attempt` | About to click. Written to disk before the click. |
| `unsaved` | The reloaded page showed `Save`. |
| `not_saved` | It already showed `Save`. Nothing was clicked. |
| `skipped` | The page didn't clearly show this post as saved or not saved, which usually means the post is gone. The run moves on. Only `insta-saved-page-download` tries it again, if it comes across the post. |
| `unconfirmed` | The unsave couldn't be confirmed. It isn't clicked again and the run moves on. Check that post yourself. A later run opens it again. |

**Downloaded and unsaved in one place:** `private_data/saved-posts/instagram/status.csv`, the saved links status file, has two more columns, copied from the log:

| `status` | `unsave` | `unsave_at` | Meaning |
|---|---|---|---|
| `available` | `unsaved` | time | Downloaded, then unsaved by the app |
| `available` | `not_saved` | time | Downloaded; was already not saved |
| `available` | `skipped` | time | Downloaded; its page didn't look as expected, so it wasn't unsaved |
| `available` | blank | blank | Downloaded; no finished unsave recorded |
| `failed` | blank | blank | Download failed |

They're updated when an unsave run starts and ends, including a stopped run. If a run is killed, the next one fills them in. A downloaded post without a row gets one; a post never downloaded doesn't. The download command keeps these columns. A file the app doesn't understand stops the run before Chrome opens. `PREVIEW=1` changes nothing. Each change to this file waits for a lock (`.status.csv.lock` next to it), reads the file again and only then writes.

- "Downloaded" means `vault.db` has the post and no recorded file is empty. It doesn't show that they open or play, or that a carousel download has every item in the live post.
- Saving a post again may not restore its place or collections.
- A reload showing `Save` may not prove the unsave will last: check your first one again later.
- Pages must be in English. While the bookmark button is showing, rate-limit words are looked for only in pop-ups, so captions don't stop the run.
- **Test with `LIMIT=1` first,** check that post on your phone, then try 5 before `all`. The code doesn't enforce this.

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
username__datetime__postid.jpg          single picture (.webp if sent as WebP)
username__datetime__postid.mp4          single video
username__datetime__postid__01.jpg      carousel, item 1
username__datetime__postid__02.mp4      carousel, item 2
```

- `username` is the account handle or, if there isn't one, the display name. Spaces and most symbols are replaced or removed. If nothing usable is left, it's `unknown`.
- `datetime` is when the post was published, in UTC, such as `20260101-093000Z`. If it isn't available, it's left out: `username__postid.mp4`.
- The two-digit number is the item's position, and only carousels have it.
- `postid` is the ID from the link.

A post is saved completely or not at all. If any item fails, none of its files are saved.

### Picture checks

Pictures must be JPEG or WebP, at most 30 MB, and come over `https` from Instagram's or Facebook's image servers without a redirect. Each one is saved exactly as sent, as `.jpg` or `.webp`, never converted. It must decode and match the original size Instagram reports, so a crop or thumbnail is rejected. An Ultra HDR JPEG also holds a smaller gain map image; that is allowed. A WebP must be a single still picture, so an animated one is rejected.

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
src/saved_posts/
  cli.py               collect, download, saved page download and unsave commands
  unsave.py            which posts qualify, and the unsave log
  instagram/
    browser.py         temporary Chrome profile, waits and stop checks
    login.py           automatic login from your login file
    post.py            unsaving on a post's own page
    saved.py           login wait, reading saved links and logout
tests/test_core.py     public mode offline checks
tests/test_saved_posts.py  saved posts offline checks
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

- Saved posts mode has been tested offline, with real Chrome on a local page and in one Selenium check on real Instagram. That check collected links twice and moved through three posts. It didn't read the whole saved list. One real preview read 126 posts up to the scroll limit and found 5 that would be unsaved. You confirmed that the results looked right and the run didn't change your saved list.
- Link-by-link unsaving has passed offline checks and real Chrome on local copies of post pages. On real Instagram, one run with `LIMIT=1` logged in automatically, unsaved one post, saw `Save` after a reload and logged out. You checked it afterwards and it was unsaved. A later recheck hasn't been reported. A following run with `LIMIT=5` reported all five unsaved after reloads, logged out and updated the status file; you said the result looked good. `LIMIT=all` hasn't been tried. One earlier unsave through Chrome MCP, in the window over the saved grid, left the grid after a reload, but later runs listed that post as saved again. Why is unknown.
- Logout has been tested offline and with real Chrome against a local copy of the menu, including `Ctrl-C` and a closed terminal signal. The menu steps were checked once on real Instagram through Chrome MCP. The Selenium logout worked on real Instagram after one normal finish. `Ctrl-C` hasn't been tried there. A second `Ctrl-C` has only been tested offline. Automatic login failed in its one full real run, because the `Log in` click was blocked; login was finished by hand. The cause wasn't reproduced. The app now presses Enter instead. Enter and the 30 second wait showed no login error in two real unsave runs. **Opening the saved page after that wait, as `insta-collect` now does, hasn't run with a real login.** They passed offline checks and real Chrome on a local copy of the form. On Instagram's public login page, with Chrome offline and made-up details, Enter submitted the form once.
- `insta-login-download` has downloaded reels on real Instagram without unsaving, before the unsave step was added. **Downloading followed by unsaving has only passed offline checks.**
- The command line works. A local web page, planned for `127.0.0.1:5003`, isn't built yet.
- Real downloads have been tested with one single picture, carousels of 5 and 13 pictures, one Instagram reel and one Facebook reel.
- **A real carousel that mixes pictures and videos hasn't been tested.** It was only simulated by joining the data of a real picture and a real reel.
- All tested pictures were portrait. Square and landscape pictures, and picture order compared with the live post, haven't been checked.
- A real `/reels/` link and private posts haven't been tested. The saved links command has been run on five real links, not on a long list or one that hit a rate limit.
- Setup has been tested on only one Mac, which also had Homebrew's `yt-dlp` installed. It hasn't been tested on a clean machine.
