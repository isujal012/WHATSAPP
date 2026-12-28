# WhatsApp Auto-Pickup & Song Player (Render Free)

Automatically answers incoming **WhatsApp Business Calling API** voice calls from allowed numbers (`ALLOWED_NUMBERS` or `*` for everyone), rejects unauthorized callers, and plays a looping audio track (`song.mp3` or `AUDIO_URL`) over WebRTC—hosted for **₹0** on Render Free with zero local PC required.

---

## Project Structure

- [app.py](app.py) — FastAPI webhook server + `aiortc` WebRTC peer connection & looping `AudioFileTrack` (`av` / `ffmpeg`) with `SilenceTrack` fallback
- [Dockerfile](Dockerfile) — `python:3.11-slim-bookworm` container with `ffmpeg`, `libopus0`, `libvpx7`
- [render.yaml](render.yaml) — Render Free Docker Blueprint (`plan: free`, `/health` check)
- [requirements.txt](requirements.txt) — Python dependencies (`fastapi`, `uvicorn`, `httpx`, `aiortc`, `av`, `numpy`)
- [test_app.py](test_app.py) — Unit tests for webhooks, signature verification, allowlist matching, race conditions, and audio fallback
- [.github/workflows/keep-alive.yml](.github/workflows/keep-alive.yml) — GitHub Actions cron that pings `/health` every 10 minutes so Render Free stays awake
- [.env.example](.env.example) — Environment variable template

---

## How to Build & Deploy This Again (Step-by-Step)

### 1. Prepare Your Audio (Optional)
- **Option A (Repo file):** Place an `.mp3` or `.wav` file named `song.mp3` in the project root.
- **Option B (URL):** Host an `.mp3`/`.wav` file at a direct HTTPS URL and set `AUDIO_URL` in Render Environment Variables.
- If neither is provided, the service falls back to `SilenceTrack` so calls still connect cleanly.

### 2. Push Code to GitHub
1. Create a new GitHub repository.
2. Push all files (`.gitignore` automatically excludes `.env`):
   ```bash
   git init
   git branch -M main
   git add .
   git commit -m "Initial WhatsApp auto-pickup service"
   git remote add origin https://github.com/<your-username>/<your-repo>.git
   git push -u origin main
   ```

### 3. Deploy on Render (Free Tier)
1. Sign in to [render.com](https://render.com) with GitHub.
2. Click **New -> Blueprint** -> select your repository.
3. Set the Environment Variables when prompted (or later under **Service -> Environment**):
   - `VERIFY_TOKEN`: Any random secret string (must match Meta Webhook Verify Token)
   - `WHATSAPP_TOKEN`: Your Meta Cloud API access token (see Step 4)
   - `ALLOWED_NUMBERS`: Comma-separated digits with country code, no `+` (e.g. `918239900206,918905823990`), or `*` to allow all callers
   - `APP_SECRET` *(optional, recommended)*: Meta App Secret to verify `X-Hub-Signature-256`
   - `AUDIO_URL` *(optional)*: Direct `.mp3`/`.wav` URL (leave unset to use `song.mp3`)
4. Wait for deploy to finish and verify `https://<your-app>.onrender.com/health` returns `{"ok":true,"active_calls":0}`.

### 4. Get a Permanent Meta `WHATSAPP_TOKEN`
1. Open **Meta Business Settings** (`business.facebook.com/settings`) -> **Users -> System users** -> **Add** (Admin role).
2. Click **Assign Assets**:
   - **Apps** -> select your Meta App -> enable **Manage app (Full control)**. *(If missing, first add your App ID under **Accounts -> Apps**.)*
   - **WhatsApp accounts** -> select your WhatsApp Business Account -> enable **Full control**.
3. Click **Generate new token** -> select your App -> set expiration to **Never** -> check **`whatsapp_business_messaging`** and **`whatsapp_business_management`** -> copy the token into Render's `WHATSAPP_TOKEN`.

### 5. Configure Meta Webhook & Enable Calling
1. In **Meta Developer Console -> Your App -> WhatsApp -> Configuration -> Webhook -> Edit**:
   - **Callback URL**: `https://<your-app>.onrender.com/webhook`
   - **Verify token**: exact same `VERIFY_TOKEN` set in Render
   - Click **Verify and save**, then subscribe to **`calls`** (API v21.0+ / v27.0).
2. Enable Calling on your Phone Number ID (`<PHONE_NUMBER_ID>` from **WhatsApp -> API Setup**):
   ```bash
   curl -X POST "https://graph.facebook.com/v24.0/<PHONE_NUMBER_ID>/settings" \
     -H "Authorization: Bearer <WHATSAPP_TOKEN>" \
     -H "Content-Type: application/json" \
     -d '{"calling":{"status":"ENABLED","call_icon_visibility":"DEFAULT"}}'
   ```
   *(You should receive `{"success":true}`. Restart WhatsApp on your phone to see the Voice Call icon.)*

### 6. Keep Render Free Awake
The included [keep-alive.yml](.github/workflows/keep-alive.yml) pings `/health` every 10 minutes.
- If your Render URL is not `https://whatsapp-auto-pickup.onrender.com`, add a repository variable **`RENDER_HEALTH_URL`** (`https://<your-app>.onrender.com/health`) in **GitHub -> Settings -> Secrets and variables -> Actions -> Variables**.

---

## Testing & Troubleshooting

### Test a Call
- **Sandbox Test Number:** Add your personal mobile number under **API Setup -> "To" -> Manage phone number list** (do **not** use "Add phone number", which is only for business sender numbers), click **Send message** to open the chat on your phone, then place a **WhatsApp Mobile (iOS/Android)** voice call from that chat.
- **Note:** WhatsApp Web/Desktop calls are not supported by Meta's Calling API; production numbers require a 2,000/day messaging limit (sandbox test numbers are exempt).

### Local Development & Unit Tests
```bash
# Run unit tests
python -m unittest -v test_app.py

# Run locally with Docker
docker build -t whatsapp-auto-pickup .
docker run --rm -p 8000:8000 --env-file .env whatsapp-auto-pickup
```
