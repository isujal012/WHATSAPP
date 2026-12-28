# WhatsApp Auto-Pickup (Render Free)

Auto-answers incoming WhatsApp Business Calling API calls only from pre-selected numbers (`ALLOWED_NUMBERS`), rejecting everyone else. Zero VPS, zero RDP, ₹0 on Render Free.

## Files
- `app.py` — FastAPI webhook + `aiortc` WebRTC auto-answer server (silence track keeps call connected)
- `Dockerfile` — Container build with `ffmpeg` and `libopus0`
- `render.yaml` — Render Free Blueprint (`plan: free`)
- `requirements.txt` — Python dependencies
- `.env.example` — Required and optional environment variables
- `test_app.py` — Unit tests for webhook verification, signature checks, call routing, and WebRTC lifecycle

## Deploy on Render (Free, no credit card)
1. Push these files to a GitHub repository.
2. In Render, click **New -> Web Service** (or **Blueprint**), connect the repo, choose **Docker** and **Free**.
3. Set these Environment Variables:
   - `VERIFY_TOKEN` — any random string
   - `WHATSAPP_TOKEN` — your Meta WhatsApp Cloud API access token
   - `ALLOWED_NUMBERS` — comma-separated numbers with country code, no `+` (e.g. `919811111111`)
   - `APP_SECRET` *(optional, recommended)* — your Meta App Secret to verify `X-Hub-Signature-256` on `POST /webhook`
4. In Meta Developer Console -> WhatsApp -> Configuration:
   - Callback URL: `https://<your-app>.onrender.com/webhook`
   - Verify token: same value as `VERIFY_TOKEN`
   - Subscribe to the **`calls`** webhook field.
5. (Recommended) Add a free uptime monitor hitting `https://<your-app>.onrender.com/health` every 10 minutes so Render Free doesn't sleep (15-min idle sleep causes a ~1-minute cold start).

## Running Tests Locally
```bash
python -m unittest -v test_app.py
```

## Important Limits
- **Calling eligibility:** Production Meta numbers require a 2,000/day messaging limit; Meta's free sandbox test number is exempt and works with up to 5 verified numbers.
- **Mobile app only:** User-initiated calls must be placed from WhatsApp mobile (iOS/Android), not WhatsApp Web or Desktop.
