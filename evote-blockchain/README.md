## eVote Blockchain (working demo)

Implements the flow in your notebook:

- Login with **Email / Phone**
- **OTP generated**
- Main site → **Present election → University → College selection**
- Generates a **shareable voting link** containing `username + collegeId`
- Voting link opens (works in any browser, redirects through OTP login)
- Vote is converted into a **block** and saved into a **database**
- Blocks link together to form a **blockchain ledger**

### Tech

- Backend: **Python + Flask**
- Database: **SQLite** (file `evote.sqlite3`)
- Blockchain: hash-linked `blocks` table (each row references previous hash)

### Run (Windows)

From this folder:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py app.py
```

Then open `http://127.0.0.1:5000`.

### Notes

- OTP is shown on the OTP page in dev mode.
  - To hide it: set environment variable `EVOTE_DEV_SHOW_OTP=0`
- Voting link is **valid for 1 minute** and **works only once** (config: `EVOTE_LINK_MAX_AGE_SECONDS`, default `60`).
- To actually send OTP to email (SMTP), set:
  - `SMTP_HOST`, `SMTP_FROM`
  - optional: `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_TLS`
- To actually send OTP to phone (SMS), pick one:
  - Twilio (default): set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM`
  - Fast2SMS: set `SMS_MODE=fast2sms`, `FAST2SMS_API_KEY`, `FAST2SMS_SENDER_ID`
- DB location can be changed with `EVOTE_DB_PATH`.

