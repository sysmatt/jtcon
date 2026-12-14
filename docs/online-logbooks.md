# Online logbooks

jtcon can work with your logbook on an online service:

- **Download** it, so confirmations on the service count towards your awards, and
  keep a dated backup copy every day.
- **Upload** each QSO you log in WSJT-X, as you log it.

jtcon supports [QRZ](https://www.qrz.com) (download and upload) and
[LoTW](https://lotw.arrl.org) (download).  The `sync` command and the background
refresh cover both.

## QRZ

### Setting up

You need your QRZ **Logbook API key**, from QRZ's
[Logbook API page](https://www.qrz.com/docs/logbook30/api).  Uploading needs a QRZ subscription that includes the Logbook API.

```toml
[inputs.qrz]
enabled = true                   # download the logbook
api_key = "XXXX-XXXX-XXXX-XXXX"

[actions.qrz]
upload = true                    # and send each QSO you log (off by default)
```

The key gives full access to your QRZ logbook, so keep the config file private.
Files jtcon creates (`--init-config`, `--edit-config`) are readable by you alone.
For a file you made some other way:

```bash
chmod 600 ~/.config/jtcon/config.toml
```

jtcon warns at startup if other users can read the file holding the key, and a
new profile made with `--edit-config --profile` doesn't copy the key.
`jtcon --show-config` shows the key as `****` plus its last four characters.

Instead of the config file, the key can come from the `QRZ_API_KEY` environment
variable, or from qrzlog's `~/.config/qrzlog/qrzlog.ini` if you use qrzlog.  jtcon
checks them in that order and says at startup which one it used.

The two halves are independent: you can download without uploading, or upload
without downloading.

### Downloads and confirmations

The first time, jtcon downloads your whole logbook in the background, showing a
tick for each batch:

```
[qrz] Downloading the full logbook ✓✓✓✓✓✓✓✓✓✓✓✓✓✓ done
[qrz] Full download: 3300 QSOs saved to qrz-2026-10-14.adif (keeping 5)
[adif] Reloaded 3300 QSOs (1684 duplicates merged) from 4 file(s).
```

After that:

- **Every 15 minutes** (`refresh_minutes`), jtcon fetches only what changed and says
  what it found, including which kind of confirmation came in and for which QSOs:

  ```
  [qrz] Updates: 1 new, 5 changed, 4 newly confirmed (3 LoTW, 1 QRZ)
  [qrz] Confirmed: VK3XY 20m (LoTW), JA1ZZ 40m (LoTW, QRZ), W5XX 20m (LoTW), DL1AB 15m (QRZ)
  ```

  The list stops after 20 QSOs.  When nothing changed it says nothing.
- **Once a day**, on the first refresh after midnight UTC, it downloads the whole
  logbook again.  That also catches QSOs you deleted on QRZ.
- **`sync`** at the `CMD>` prompt fetches changes now; `sync full` downloads the
  whole logbook again.

QRZ confirmations then count wherever a rule includes `qrz` in its `confirm` list:

```toml
[[wanted]]
rule    = "dxcc"
confirm = ["lotw", "qrz"]        # LoTW or QRZ

[[wanted]]
rule    = "was"
name    = "WAS-QRZ"              # QRZ's own WAS award
confirm = ["qrz"]
```

The `QRZ` column shows ⭐ for a station that has confirmed with you on QRZ.

### LoTW confirmations through QRZ

If your QRZ logbook is linked to your LoTW account, QRZ can export your QSOs to
LoTW and import the LoTW confirmations back into your QRZ logbook.  QRZ records each
confirmation in the QSO (`LOTW_QSL_RCVD = Y`), so it arrives with jtcon's next QRZ
download, and every rule counting `lotw` sees it.  That includes the default rules.
For DXCC and the zones this is enough.  For WAS and 5BWAS, also turn on
[LoTW](#lotw): only LoTW's own download says which state LoTW credits.

1. In your QRZ logbook, run the **LoTW export**, which sends your new QSOs to LoTW.
2. Then run the **LoTW import**, which brings LoTW's confirmations into your QRZ
   logbook.  These are two separate steps on QRZ.
3. Then let jtcon fetch them: wait for its next refresh (up to 15 minutes), or type
   `sync`.  jtcon reports what came in, and what it means for your awards:

   ```
   [qrz] Updates: 12 changed, 5 newly confirmed (LoTW)
   [qrz] Confirmed: VK3XY 20m (LoTW), W5XX 20m (LoTW), W5XX 40m (LoTW), K1AB 40m (LoTW), N2CD 20m (LoTW)
   [adif] Reloaded 3300 QSOs (1684 duplicates merged) from 4 file(s).
   [wanted] ✅ Now confirmed: DXCC VK · WAS TX · 5BWAS TX/20m
   ```

QRZ only gets LoTW confirmations when you run the import, so jtcon's LoTW
confirmations are as fresh as your last import on QRZ.

They are also a best guess for WAS and 5BWAS.  QRZ records only that LoTW
confirmed a QSO, not which state LoTW credited.  jtcon takes the state from the
FCC database, QRZ's `CNTY`, or QRZ's `STATE`, and these can disagree with LoTW:
- QRZ's `STATE` is sometimes simply wrong.
- QRZ gives portables like W1AW/4 their home state.
- A station that has moved since the QSO is in the FCC database under its new state.
- LoTW gives no credit at all when the other station's LoTW location has no state.

Checked against one LoTW account, QRZ alone got several 5-Band WAS cells wrong.
With [LoTW's own download](#lotw) on as well, every cell matched LoTW.

The QRZ download is just another log.  The same QSO in your WSJT-X log and in
the download is counted once, with the confirmations from both.

### Your backups

Each day's download is kept as a plain ADIF file you can import anywhere, in
`~/.local/share/jtcon/qrz/` (`dir`):

```
qrz-2026-10-14.adif             the full download, never changed afterwards
qrz-2026-10-14-updates.adif     the changes fetched during that day
```

jtcon keeps the newest 5 days (`keep`).  Dates are UTC.

If QRZ can't be reached, jtcon carries on with the newest copy it has and tells
you how old it is:
`[qrz] Can't reach QRZ: … — using qrz-2026-10-12.adif (2 days old)`.

### Uploads

With `upload = true`, each QSO WSJT-X logs goes to your QRZ logbook straight away:

```
[qrz] ▲ VK3XY uploaded to QRZ (logid 1514479670)
[qrz] W1ABC is already in QRZ (duplicate)
[qrz] Upload of K5TX failed: <QRZ's reason>
```

If QRZ can't be reached, nothing is lost:

```
[qrz] Upload of VK3XY failed: <reason> — saved, will retry at the next sync
```

The QSO is saved in `pending-uploads.adif` in the same folder, and sent:

- at the next refresh, or when you type `sync`;
- once more when you quit, waiting a few seconds at most;
- when jtcon next starts, if it still hasn't gone through.

Sending a QSO twice is harmless: QRZ recognises the duplicate.  A QSO that QRZ
refuses outright (bad data, say) isn't retried, because sending it again won't
change the answer; jtcon shows QRZ's reason instead.

## LoTW

jtcon downloads your LoTW QSLs with their details.  Each QSL comes with the
confirming station's location as their LoTW station location gives it, and the
state there is the one LoTW credits for WAS.  jtcon uses it in place of any other
state for that QSO.  Without it, a QSO's state comes from the FCC database or
your logs, which can be wrong; see
[Wanted rules](wanted-rules.md#award-rules).

```toml
[inputs.lotw]
enabled  = true
username = "N0CALL"             # your LoTW login
password = "secret"
```

The username and password can come from the `LOTW_USERNAME` and `LOTW_PASSWORD`
environment variables instead.  If the password is in the config file, keep the
file private (`chmod 600 ~/.config/jtcon/config.toml`); jtcon warns if other
users can read it.  `--show-config` shows the password as `****`, and a new
profile doesn't copy it.

The first start downloads all your QSLs in the background; LoTW can take a
minute or two.  After that, jtcon asks every hour (`refresh_minutes`) for the
QSLs that arrived since the newest one it has, and `sync` asks straight away:

```
[lotw] Full download: 1530 QSLs saved to lotw-qsls.adif
[lotw] 2 new QSLs
[lotw] New QSLs: WM5S 10m (MS), VK3XY 20m
[wanted] ✅ Now confirmed: 5BWAS MS/10m
```

`sync full` downloads everything again.  The QSLs are kept in
`~/.local/share/jtcon/lotw/lotw-qsls.adif` (`dir`), so they count even when LoTW
can't be reached, and `--list-missing` uses them.

What the QSLs change:
- A QSO LoTW confirmed is in the state LoTW gives, even where QRZ or the FCC
  database says otherwise.
- It's in the DXCC entity LoTW credits, and in LoTW's CQ and ITU zones, even
  where the callsign suggests otherwise.  TO3E, for example, was a Martinique
  operation that cty.dat puts in France.  LoTW gives the entity as an ADIF
  number, which `cty.csv` (downloaded beside `cty.dat`) turns into an entity.
- A QSL whose station location has no US state gives no WAS or 5BWAS credit,
  just as on LoTW: the QSO counts as worked (❓), not confirmed.  QRZ's copy of
  that confirmation would otherwise have counted.
- A QSL for a QSO that isn't in any of your other logs still counts.

### Getting your QSOs to LoTW

jtcon doesn't upload to LoTW.  Uploads have to be signed with your LoTW
certificate, which is TQSL's job.  If your QRZ logbook is linked to LoTW, QRZ
does that for you, and this config covers the whole round trip without TQSL:

```toml
[inputs.qrz]
enabled = true
api_key = "XXXX-XXXX-XXXX-XXXX"

[actions.qrz]
upload  = true                  # 1. each QSO you log goes to QRZ

[inputs.lotw]                   # 3. LoTW's QSLs come back, with their states
enabled  = true
username = "N0CALL"
password = "secret"
```

Step 2 is QRZ's: its LoTW export sends your QSOs on to LoTW, signed with the
certificate you gave QRZ (see [LoTW confirmations through QRZ](#lotw-confirmations-through-qrz)).
If you upload with TQSL instead, or another logger does, `[inputs.lotw]` works
the same.

### If you used qrzlog with v2

jtcon v2 couldn't talk to QRZ, so a common setup ran qrzlog from
`--adif-change-script` to upload, and loaded qrzlog's download as an extra ADIF
file.  jtcon now does both itself.  Once you're happy with it:

- remove qrzlog's download file from `adif` under `[inputs]`;
- stop uploading from your `on_log_reload` script.

Until then nothing breaks: duplicate QSOs are merged, and QRZ ignores duplicate
uploads.
