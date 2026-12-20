# AI front desk

An AI assistant for small businesses. It answers customers on the website, WhatsApp, Telegram and the phone, books visits at times that are really free, and calls a person when one is needed.

**[See the case page and try the live chat](https://aarseniev.github.io/ai-front-desk/)** · [Owner's panel with sample data](https://larkmoor-demo.denmarkeast.cloudapp.azure.com/demo.html)

![One booking seen by the customer, the system and the owner](site/assets/demo.gif)

This is a demo for a fictional dental clinic. Every name, phone number and visit in it is made up.

## What it does

- **Answers from your facts only.** Prices, hours and rules live in text files you can edit. If there is no answer, it says so and offers to ask the team.
- **Books real times.** It checks opening hours, breaks, holidays and Google Calendar. Customers can move or cancel with a booking code and their phone number.
- **Keeps every lead.** Name, contact and interest go to Google Sheets, and to HubSpot if you want.
- **Calls a person.** Complaints, billing and "I want to talk to a human" go to your team in Telegram with the whole chat.
- **Reminds people** 24 hours before a visit.
- **Shows the owner** all chats, upcoming visits, how many chats became bookings and the most common questions.

## How it works

```mermaid
flowchart LR
  W[Website chat] --> D
  A[WhatsApp] --> D
  T[Telegram] --> D
  P[Phone call] --> D
  D["Front desk server<br/>Claude, your facts, booking rules, limits"] --> DB[(Postgres)]
  D --> G[Google Calendar]
  D --> N[n8n]
  N --> S[Google Sheets, HubSpot]
  N --> H[Team alerts in Telegram]
  N --> R[Reminders]
  D --> O[Owner's panel]
```

Claude understands the message and picks the next step. Normal code checks prices, free times and permissions, so the AI cannot invent a free slot or cancel someone else's visit.

Every event is saved in the database first and sent to n8n after that. If n8n or Google is down, the event waits and is sent again.

## Results

Measured on December 20, 2026 with `claude-haiku-5-5`:

| | |
|---|---|
| Test chats passed | 64 of 64 (the first full run was 63 of 64, then I fixed the bug it found) |
| Time for a full answer | 1.9 s median, 3.2 s for 95% of answers |
| AI cost | $0.0003 per test chat, about $0.30 for 1,000 |

**How it was measured.** [`evals/cases.py`](evals/cases.py) has 64 written chats: questions, missing answers, bookings, changes, complaints, emergencies, tricks and four other languages. [`evals/run.py`](evals/run.py) sends them to the real Claude API and checks each one with plain code: the right facts in the answer, the right visit in the database, the right handoff. Time is counted from the message to the full answer on my own computer. The full log is in [`evals/results/latest.json`](evals/results/latest.json).

This is a test set that I wrote and also used to improve the assistant. It is not data from a real business, and real customers will ask things it does not cover.

Run it yourself (it costs about 2 cents): `python -m evals.run`

## Set it up in about 15 minutes

You need a server with Ubuntu and Docker (2 GB of memory or more), two domain names that point to it, open ports 80 and 443, and a [Claude API key](https://platform.claude.com).

1. Get the code and create the passwords.
   ```bash
   git clone https://github.com/Aarseniev/ai-front-desk.git /opt/ai-front-desk
   cd /opt/ai-front-desk
   bash deploy/setup.sh
   ```
2. Open `.env`. Fill in `APP_DOMAIN`, `N8N_DOMAIN`, `ANTHROPIC_API_KEY`, and the address of your website in `CORS_ORIGINS`. Put your own IP address in `N8N_ALLOWED_IPS`, so strangers cannot open n8n.
3. Start everything. The first start takes a few minutes.
   ```bash
   docker compose up -d --build
   ```
4. Open `https://N8N_DOMAIN` and create your owner account.
5. Load the workflows.
   ```bash
   bash deploy/n8n-import.sh
   ```
6. In n8n, open each workflow, fill in the **Settings** step and choose your Google, Telegram and email logins.
7. Put the chat on your website:
   ```html
   <script src="https://APP_DOMAIN/widget.js" defer></script>
   ```
8. Open `https://APP_DOMAIN/admin`. The password is `ADMIN_TOKEN` in `.env`.

Turn on daily backups with `crontab -e`: `15 3 * * * /opt/ai-front-desk/deploy/backup.sh`

### Make it yours

- [`config/business.toml`](config): services, prices, people, opening hours, holidays
- [`knowledge/`](knowledge): everything else the assistant may say

Restart with `docker compose restart app` after a change.

### Optional connections

| Connection | What to fill in |
|---|---|
| Google Calendar | `GOOGLE_CREDENTIALS_FILE`, `GOOGLE_CALENDARS`. Share each calendar with the service account. |
| Telegram | `TELEGRAM_BOT_TOKEN` from @BotFather, then point the bot's webhook to `https://APP_DOMAIN/webhook/telegram` with `TELEGRAM_WEBHOOK_SECRET` |
| WhatsApp | The four `WHATSAPP_` values from Meta. The webhook is `https://APP_DOMAIN/webhook/whatsapp`. Reminders need an approved message template. |
| Phone calls | `RETELL_API_KEY`, `RETELL_AGENT_ID`. The custom LLM address is `wss://APP_DOMAIN/voice/llm` |

## What it costs a client each month

| | |
|---|---|
| Claude, 1,000 chats like the test chats | about $0.30 |
| A small server for everything, with n8n | from about $10 |
| n8n (self-hosted), Google Sheets and Calendar, Telegram, website chat | $0 |
| WhatsApp | 1,000 service messages a month are free, then Meta charges per message |
| Phone calls with Retell | from $0.07 a minute |

Prices were checked in December 2026 and can change.

## Safety

- Limits per visitor per minute and per day, and a daily AI budget. When the budget is used up, the chat answers simple questions from your facts and shows your phone number.
- Webhooks from WhatsApp and Telegram are checked, and a message that arrives twice is answered once.
- Passwords and keys live only in `.env` on your server.
- Old chats can be deleted automatically (`RETENTION_DAYS`).

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest
```

GitHub Actions also starts the whole system with Docker, n8n and Postgres, and checks bookings, team alerts, reminders and what happens when Telegram is down.

**Not tested with real accounts yet:** Google Calendar, Google Sheets, HubSpot, WhatsApp, Telegram and Retell. Their code runs against simulated services in the tests.

The page font, Instrument Sans, is under the [SIL Open Font License](site/OFL.txt).
