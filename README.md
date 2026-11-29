# LINE Collector: Stage 1

Saves everything posted in the department LINE groups into a database: text, photos and who sent them. No AI, no reports, no API key needed. Those come later as separate steps that read from this database.

![Overview](architecture.png)

## What it does

- **Receives every message** LINE pushes to the webhook, and rejects anything without LINE's signature.
- **Registers each group** the first time the bot sees it, with the group's name from LINE. One group = one department.
- **Records who posted:** looks up each sender's LINE display name once.
- **Saves every message as sent:** text as-is; photos downloaded straight away (LINE deletes them after a while); stickers, files, videos noted by type.
- **Never saves a message twice,** even when LINE re-delivers it.
- **Stays silent:** the bot never posts in the group.

## Files

| File | Purpose |
|---|---|
| `main.py` | The collector (webhook) |
| `show_collected.py` | Prints the groups, recent messages and photo check, no SQL tool needed |
| `simulate_line.py` | Sends fake text messages for testing without LINE |
| `import_line_export.py` | Loads a LINE chat export (.txt) into the same tables |
| `storage_report.py` | Photos and MB per day, per group, yearly projection, free disk space |
| `.env.example` | Settings template |
| `requirements.txt` | Python packages |

## Database tables (created automatically on first start)

| Table | One row per | Key columns |
|---|---|---|
| `line_groups` | LINE group | `group_id`, `group_name`, **`department`** (you fill this in), `context` (for the AI step later) |
| `line_users` | sender | `user_id`, `display_name` |
| `line_raw_messages` | message | `line_message_id`, `received_at` (UTC), `line_group_id`, `line_user_id`, `message_type`, `message_text`, `media_path`, `media_bytes`, `source` (`webhook` or `export`) |

Link a message to its department: `line_raw_messages.line_group_id = line_groups.group_id`.

---

## Step 1: test on your laptop without LINE

```powershell
cd line-collector-stage1
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env
```

In `.env`, set `LINE_CHANNEL_SECRET` to anything for now (e.g. `test`). Keep `DATABASE_URL=sqlite:///sandbox.db`.

```powershell
.venv\Scripts\python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

In a second terminal:

```powershell
.venv\Scripts\python simulate_line.py
.venv\Scripts\python simulate_line.py --group Cweave "ทอ5 ผ้าขาด 30 ม."
.venv\Scripts\python show_collected.py
```

You should see the messages with correct Thai text. Photos can't be simulated; test them in step 2.

### Load a real chat export

Test with real messages, and keep the history from before the bot joined:

```powershell
.venv\Scripts\python import_line_export.py chat.txt --group-name "Weaving QC" --dry-run --csv parsed.csv
.venv\Scripts\python import_line_export.py chat.txt --group-name "Weaving QC"
.venv\Scripts\python show_collected.py
```

- `--dry-run` only parses and prints a summary; `--csv` saves the parsed messages for Excel.
- Export it from the LINE app: group → Settings → Export chat history.
- Exports contain no photo files (only the word "รูป"), and no LINE user IDs: senders are stored by display name.
- Importing the same file twice adds nothing new.
- The export doesn't separate the sender's name from the message, so names are learned from photo and sticker lines. Check the "senders guessed" list in the summary; fix one with `--sender "Full Name"`.
- When the bot later joins that group, re-import with `--group-id C...` (its real LINE group ID) to put old and new messages under the same group.

## Step 2: test with real LINE

**Create the bot**

A bot has two parts: the **LINE Official Account** (the bot people add to groups) and its **Messaging API channel** (the secret, token and webhook your code uses). One bot serves every department group; the code tells groups apart by their group ID. Messaging API channels can no longer be created directly in the Developers Console; they are created from the Official Account.

1. **Create a LINE Official Account** at manager.line.biz (e.g. "TFP Report Bot"). Use a company account if possible.
2. In LINE Official Account Manager: **Settings → Messaging API → Enable Messaging API**. Choose or create a **Provider** (e.g. "TFP"). The provider can't be changed later, so use a company name.
3. **Channel secret:** developers.line.biz/console → your provider → the channel → **Basic settings** tab → **Channel secret**.
4. **Channel access token:** same channel → **Messaging API** tab → **Channel access token (long-lived)** → **Issue**.
5. Put both in `.env`, nowhere else (not in chats, email or git). If one leaks, reissue it on the same tab.
6. In LINE Official Account Manager → **Settings → Response settings**: Chat **off**, Greeting message **off**, Auto-response **off**, Webhooks **on**. Turn **on** "Allow bot to join group chats" (under Account settings / Feature toggles in newer versions).

**Make the webhook reachable** (with the collector running):

```powershell
tailscale funnel --bg 8000
tailscale funnel status        # shows https://<machine>.<tailnet>.ts.net
```

In the LINE console (Messaging API tab): Webhook URL `https://<your-url>/webhook` → **Verify** → turn on **Use webhook**.

**Test in a group**
1. Make a LINE group with yourself and a colleague; add the bot.
2. Send a few text reports, 1–2 defect photos and a sticker.
3. Run `show_collected.py`.

**Stage 1 passes when:**
- [ ] The group appears with its LINE name
- [ ] Every text message is there, exactly as typed, Thai intact
- [ ] Senders' display names are shown
- [ ] Every photo shows ✓ and opens from the `images` folder
- [ ] The bot posted nothing in the group

**If something fails**
- *Verify fails:* the collector or the funnel isn't running, or the URL doesn't end in `/webhook`.
- *Nothing arrives:* "Use webhook" is off, or auto-reply is still on.
- *Photo shows DOWNLOAD FAILED / names missing:* the access token in `.env` is missing or wrong.

## Step 3: set departments

Once the real department groups are connected:

```sql
UPDATE line_groups SET department = N'เครื่องทอ' WHERE group_name = N'<group name>';
```

## Moving to the Windows Server

Same code; change `.env`:
- `DATABASE_URL` → the SQL Server `line_sandbox` database first, production later
- `IMAGE_DIR` → e.g. `C:/apps/line-collector/images`

Run it as a Windows service with NSSM, and give the webhook a permanent public URL (Cloudflare Tunnel with a company domain, or Tailscale Funnel). Keep the server from sleeping, and back up both the database and the photos folder.

## Photo storage

Photos are saved as `IMAGE_DIR/<YYYY-MM>/<DD>/<group>_<messageId>.jpg`, and each file's size is recorded in `media_bytes`.

1. **Put `IMAGE_DIR` on a data disk or NAS**, not the server's system drive.
2. **Measure for 1–2 weeks** with `python storage_report.py`. It shows photos and MB per day, per group, a yearly projection and how long the free space lasts.
3. **If it's too much,** set `IMAGE_MAX_SIDE=1600` in `.env` (and `pip install pillow`), then restart. New photos are resized to at most 1600 px and recompressed; photos already saved are not touched. In testing this cut a 2 MB photo to about 0.5 MB.
4. **Back up** the database and the photos folder together.

A retention rule (keep defect photos, thin out routine ones) comes with stage 2, once photos can be linked to defects.

## Next stages (not in this version)

2. **AI extraction:** a separate job reads new rows from `line_raw_messages` and writes structured reports (type, machine, quantity, defect).
3. **Daily summary and email.**

Because stage 1 keeps every message exactly as sent, the later stages can process everything collected from day one.
