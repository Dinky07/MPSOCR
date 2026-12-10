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

## GPUs: who uses which card (889, 7 Dec 2026)
- RTX 4060 Ti (16 GB): Ollama (pinned, 17 Nov) and every PyTorch job from `/srv/ml/train-venv`.
  RTX 2070 Super (8 GB): the `mps-upright` (PaddleOCR) container only; Paddle keeps almost all 8 GB once it has run.
- `gpu_env.sh (889)`: `CUDA_VISIBLE_DEVICES=<the 4060 Ti's UUID>`. **Every launcher that runs PyTorch must source it**
  (done: `numbers_run.sh`, `numbers_pass_run.sh`, `numbers_all.sh`, `numbers_ab.sh`, `numbers_shadow_run.sh`; not yet:
  `ab_finish.sh`, `after_train.sh`, `jt_lora_run.sh`, `rjt_shadow_run.sh`, `training.py` finetune - add the line before
  running any of them). Without it Unsloth/PyTorch open both cards and fail on the full 2070 with
  "CUDA error: out of memory ... cuDevicePrimaryCtxRetain" (mps-numbers-weekly 6 Dec; nightly numbers pass 5 Dec).
- 890: `numbers_pass.py` does not record a failed model call on the order (it is passed again next run), stops when the
  first three calls all fail, exit code 1 and `"errors"` in the summary. A page pdftoppm cannot render (a JPG order)
  is still recorded as "not readable".
- Open (Dino to decide): the weekly numbers retrain no longer fits its weekend window - 14,183 training orders x 2 epochs
  ran out of time on 29 Nov (16.9 h limit) with the worker paused 21 h; last retrain that finished: 1 Nov (4,128 orders).
- 892: weekly numbers retrain PAUSED by Dino 7 Dec 2026 - flag /srv/ocr/scans/pipeline/flags/numbers_weekly_off (checked by numbers_weekly_start.sh). Remove the file to resume; do not remove it without his word. Starting mps-numbers-weekly by hand still works.

## Review of 10 Dec 2026: rules installed (909-910)
- Order dates: a PDF creation stamp before 2017 is never the scan date (`mps_jobs.PDF_STAMP_MIN_YEAR`). The Canon
  MF440's clock is 21 years slow and its stamps had started to pass the old "2005 or later" test: 2,110 order dates
  were moved to 2004-2006. The year-folder and NAS file-date rules stay (877 of 1,029 and 667 of 898 right against the
  buying register). The neighbouring-orders rule flags only; it no longer changes the date.
- **The buying register is the gold standard (Dino 10 Dec).** `po_autocheck.py --synced --register-wins [--apply]`
  writes the register's values onto orders already synced whose row agrees on supplier and line count; review checks
  do not block, and a different Job in the register wins when it is a Sage job. A row that disagrees on supplier or
  line count is left for a person: the order number may be misread.
- `po_date_repair.py [--apply]`: the reader's own date back where the scan stamp moved it into 2000-2009.
- **A synced sidecar changed on the box is not in SharePoint or SQL until it is sent again.** The PC sync only fills
  EMPTY library columns. The loop: `po_sp_plan.py --since <time>` (plan.csv in work/po_sp_update/) -> on the PC
  `Update-SyncedOrders.ps1 -Plan <plan.csv>` (check), then `-Apply` (columns overwritten, files renamed) ->
  `po_sp_plan.py --finish <results.csv>` (same renames here) -> on the PC `Sync-OcrOutput.ps1 -Reingest <Types>` (SQL;
  only sidecars changed since their last send go). Dino runs the PC steps.
- Delivery notes: the Sage invoice list comes from the PC (`SalesDocYears` in C:\MPS\ocr-sync\config.json; 10 since
  10 Dec 2026, was 6). "Not in Sage" on an old note means older than that list.
- `flags/process_off_OtherDocuments` and `flags/process_off_SalesQuotes` are back (910): those queues are filled by
  od_sort / route_sort and the dashboard, never read by the worker. The config notes said so; the flags were missing.
- Retired (910): the timers mps-tc-reread728, mps-po-feed, mps-tc-feed are stopped; their jobs finished in October and
  November. `sudo systemctl disable --now` keeps them off after a restart (C:\MPS\mps-frigate\retire-timers-910.sh).
- The run folder is writable through the `ocrshare` Samba account (force user dinoc, 9 Dec), not only by dinoc: that
  password can run scripts here as dinoc.
- Review data and method: scans/harvest/fp/review_908/ and the project doc "OCR pipeline top-down review - rules
  against the data (2026-12-10)". Not done yet from that review: the collector's "skipped as older than the cutoff"
  count on the dashboard, and the test-cert size rule (flange tables read into the size column).
