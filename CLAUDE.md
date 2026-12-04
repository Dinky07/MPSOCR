# OCR pipeline on mps-frigate

<!-- claude-box-rules:start -->
## Claude Code on this box: house rules (25 Nov 2026)

Claude Code runs here as dinoc, started with `claude remote-control` in /srv/ocr/pipeline, and Dino approves its
commands from the Claude app. The cloud "MPS Business Database" chat also changes this box, through the runner
(`_src/run/NNN-*.sh`, logs in `_src/run/done/`). The same rules hold for both.

### Secrets
- Never read, print, copy or pass on a secret: the `/etc/mps-*.cred` files, `sqlpass.dat`, the Label Studio token,
  the dashboard password hash, `~/.claude/.credentials.json`, SSH keys, git credentials.
- `~/.claude/settings.json` blocks them from the file tools and from `cat`/`head`/`tail`, and makes `grep` ask.
  Don't work around it: no recursive grep over config folders, no script that dumps a config or the environment.
- To check a secret is in place, test the file (`test -s <file>`) or count the key (`grep -c '"<key>"' <file>`);
  never show the value. Passwords are typed by Dino, never by Claude.

### Every change to a live file (code, config, compose files, units and timers, models)
1. Look first: no script waiting in `_src/run/` that touches the same file, and no PAUSE held by someone else
   (training, a test, a runner script). Never remove a PAUSE you didn't create.
2. `md5sum` the file and note it.
3. Back it up beside itself: `cp -p <file> <file>.bak-cc<yyyymmdd-HHMM>`.
4. Change it, then check it: `python3 -m py_compile` (Python), `bash -n` (shell), `docker compose config -q` (compose).
5. If running services use it: pause the workers and wait until idle, restart only what needs it
   (`sudo -n systemctl restart <unit>`), and watch for 2-3 minutes (`journalctl -u <unit> --since "3 min ago"`, the
   dashboard). On any error put the `.bak` back, restart, and say so. The newest scripts in `_src/run/done/` are the
   template for pause, idle, restart, watch and rollback.
6. `md5sum` again, then commit just those files: `git add <files> && git commit -m "<what and why>"`.
   One change, one commit. Report the old md5, new md5, backup name and commit to Dino. Keep the `.bak`.

### Never without Dino's explicit yes for that exact step
- Deleting anything: move it to a `_moved/<date>/` subfolder instead.
- SharePoint or SQL loads, or any `-Apply` against them: Dino runs those.
- Anything that can't be undone: disks and mounts, users and sudoers, firewall, `apt` upgrades, `docker system prune`,
  removing images or models, git push, branch changes, history rewrites.
- Starting training or loading another GPU model while a PAUSE is held or a test is running (16 GB RAM, tight).
<!-- claude-box-rules:end -->

## Intake convert step (881-882, 4 Dec 2026)
- `intake_convert.py`, called from `worker.py next_ready()`: a file in `in/<Type>` that is not PDF/JPG/PNG but is
  `.xls .xlsx .xlsm .ods .doc .docx .rtf .odt` or `.msg .eml` is converted in the queue scan instead of failing.
  - Office file -> PDF with LibreOffice (`soffice --headless`, spreadsheets one page per sheet); the original is kept in
    `done/<Type>/<yyyy-mm>/converted/`. **LibreOffice is not installed yet** (Dino: `sudo apt install
    --no-install-recommends libreoffice-calc libreoffice-writer`); until then these fail with that sentence in the note
    and "Retry" on the dashboard converts them once it is there.
  - Email -> its PDF / scan / Office attachments are queued in the same `in/<Type>` (signature pictures: images under
    50 KB or named imageNNN are left out; attachments of a forwarded email inside are taken too). The email itself goes
    to `deleted/<Type>/` (Dino: "discard the email"). An email with nothing readable fails with a note.
  - The collector's `_meta/<name>.json` note (source_folder) is carried to each result with `converted_from`; the
    source's own note is kept beside the kept source as `<name>.meta.json`.
  - Every conversion is a line in `reports/intake_convert.jsonl`. The file is claimed by rename into `work/intake/`,
    so the two workers never convert the same file.
  - The NAS collector still collects PDF/JPG/PNG only (on purpose: spreadsheets in the order folders are not orders).
- Same day: `po_reader.tidy` drops lines the model returned as plain text (check line on the order);
  `pop_reader.ocr_pages` reads a photo directly (no pdftoppm on a JPG).
- 886: `ws_reader.read_model` - Ollama HTTP 500 "prediction aborted, token repeat limit reached" (the model loops on a
  page shown with the worked examples) -> the page is read once more without them; the sheet gets a check line.
- Error notes and junk are never deleted: `deleted/_error_notes/<date>/<Type>/`, `deleted/<Type>/`.
