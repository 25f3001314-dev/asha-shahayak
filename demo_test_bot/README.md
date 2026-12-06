# Local demo test bot

This standalone browser bot tests the ASHA Shahayak text flow without WhatsApp.
It also records a microphone voice note and sends it to the existing Sarvam
speech-to-text integration when `ASHA_SARVAM_API_KEY` is configured.

The bot is **off unless `ASHA_DEMO_ENABLED=true`**, and every request needs a signed-in
user (create one with `python -m asha_shahayak.cli create-user`; see the main README). A
signed-in ASHA can only see her own record; a MOIC or BCPM officer can look up any ID. It listens
on 127.0.0.1 only; do not expose it without a reverse proxy and TLS.

From the repository root:

```bash
ASHA_DEMO_ENABLED=true python -m demo_test_bot.main
```

Open <http://127.0.0.1:8010> locally, or open the forwarded port 8010 URL in
Codespaces, sign in, and try a text message such as:

```text
vaccination july count 3 amount 250
```

Text testing works without external credentials. Voice transcription requires
`ASHA_SARVAM_API_KEY`; credentials stay in the environment and are not stored
by this demo. The demo uses the shared `Settings` configuration and therefore the same
`ASHA_DATABASE_PATH` database as the production app when that variable is set.
