# Study-abroad lead funnel: landing page + Telegram bot

```
Instagram → landing page (site/) → Telegram bot (bot/) → lead in SQLite + message to you
                                 → WhatsApp (wa.me link with pre-filled text, answered by hand)
```

| Folder | What's inside |
|---|---|
| `bot/` | Telegram bot (aiogram 3, SQLite), `Dockerfile`, `railway.json`, `.env.example` |
| `site/` | Static landing page, favicon, link preview image (`og-image.png`), `_headers` |
| `tools/` | Source files for regenerating the preview image and icons (not deployed) |

---

## 1. Telegram bot

### What it does
- Asks 8 questions, saves the lead to SQLite (`leads.db`) and sends it to you right away with a 🔥/👍/❄️ label.
- **Survives restarts.** The questionnaire state is stored in the same SQLite file, so someone halfway through can continue after a redeploy.
- **Doesn't lose leads.** The lead is saved first, then sent to you. If Telegram fails to deliver it, the bot retries every 5 minutes until it succeeds. If saving fails, you still get the message, with a ⚠️ warning.
- **Tracks the source.** `t.me/<bot>?start=ig_reel_05` saves `ig_reel_05` with the lead. The site's buttons send `site`. If someone restarts with a plain `/start`, the bot keeps their earlier source.
- **Admin commands** (only work from `ADMIN_CHAT_ID`; everyone else gets the normal "send /start" reply):
  - `/leads`: last 10 leads
  - `/export`: all leads as a CSV file (opens in Excel / Google Sheets with Cyrillic intact)
  - `/stats`: today / last 7 days / total, plus counts by temperature, country and source. "Today" uses Bishkek time (UTC+6).
- **Privacy.** Phone numbers are never written to the logs. `*.db`, `*.csv` and `.env` are in `.gitignore`. A consent line appears in the phone question.

### Run locally
Use Python 3.12. Your system Python 3.15 is newer than aiogram supports.

```bash
cd bot
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in BOT_TOKEN etc.
set -a; source .env; set +a # load .env into the shell
python bot.py
```

Tip: in @BotFather, create a **second, test bot** and use its token locally. Only one process can read updates for a given token at a time. If you run your production token on your laptop, the server copy will show `Conflict` errors and stop receiving messages until your laptop copy stops.

### Find your ADMIN_CHAT_ID
Start the bot, send it `/myid`, put that number in `ADMIN_CHAT_ID`, and restart. You must send `/start` to the bot from your own account at least once, because Telegram won't let a bot message someone who has never written to it.

### Deploy: Google Cloud e2-micro (current setup, $0)
**Why.** The always-free e2-micro VM runs the bot non-stop and keeps `leads.db` on its disk. It runs the same Dockerfile, with no code changes. The trade-off is that you look after the server yourself.

**Free-tier settings** (anything else may cost money): region `us-west1` / `us-central1` / `us-east1`, machine `e2-micro`, disk **Standard persistent disk** up to 30 GB, no snapshot backups, HTTP/HTTPS firewall off. Set a $1 budget alert in Billing.

**First install** (in the VM's browser SSH window):
```bash
sudo apt-get update && sudo apt-get install -y docker.io git
sudo systemctl enable --now docker
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519 && cat ~/.ssh/id_ed25519.pub
# → GitHub repo → Settings → Deploy keys → add it (read-only)
ssh-keyscan github.com >> ~/.ssh/known_hosts
git clone git@github.com:Aktanbekov/LandingBot.git
cd LandingBot/bot
nano .env   # BOT_TOKEN, ADMIN_CHAT_ID, WHATSAPP_LINK, CONSULTANT_NAME, and DB_PATH=/data/leads.db
chmod +x deploy.sh && ./deploy.sh
```

**Update after a `git push`:**
```bash
~/LandingBot/bot/deploy.sh
```
It pulls the code, rebuilds, restarts, and prints the last log lines. Leads live in `/opt/alto-bot-data` on the VM and survive updates and reboots. The container runs with `--restart unless-stopped`.

**Useful commands on the VM:** `sudo docker logs -f alto-bot` (live log), `sudo docker restart alto-bot`, and `sudo cp /opt/alto-bot-data/leads.db ~/backup.db`.

**Acceptance test:**
1. Open `t.me/<bot>?start=test_deploy` and fill in the questionnaire. The lead should reach you within seconds, showing `Источник: test_deploy`.
2. Start again, stop at question 4, and run `sudo docker restart alto-bot`. Then continue. The bot should pick up where you stopped.
3. Run `/leads`, `/stats` and `/export` from your account; all three should work. Ask a friend to try `/leads`; they should only see the default reply.

**Backups:** run `/export` once a week and keep the CSV somewhere private.

### Alternative: Railway (~$5/month, no server to manage)
Deploy the GitHub repo with Root Directory `bot` and config file path `/bot/railway.json`. Set the env vars and attach a volume at `/data`. Only one copy of the bot can run per token, so stop the VM container first (`sudo docker rm -f alto-bot`).

### Change bot texts
Everything is in `bot/bot.py` in the `тексты` section (`T_WELCOME`, `T_NAME`, … `t_done`). Edit, commit, push, and Railway redeploys automatically.

For answer options (`ROLE`, `STAGE`, `COUNTRY`, …), each item is `(code, text)`. **Change the text freely, but don't change the code.** Codes are what's stored in the database, so changing one would split your stats. To add an option, add a new code.

The lead temperature rule is in `lead_temperature()`.

---

## 2. Landing page

### Placeholders to replace
Search `site/index.html` for `YOUR_`, `996XXXXXXXXX`, `UMAMI_WEBSITE_ID` and `[`. The comment at the top of `<head>` lists them all. Placeholders that people can see (photo, student cards, `[ФИО]`, `[Телефон]`) keep their dashed / bracket style until real content exists. Never fill them with invented content.

### Analytics (Umami)
**Why Umami.** The free cloud tier is enough, it sets no cookies (so no consent banner), and the script is about 2 KB. GA4 is free too, but it's heavier on a cheap phone and uses cookies. Plausible works well but is paid.

1. Sign up at cloud.umami.is → Add website → your domain.
2. Copy the Website ID into `data-website-id="…"` in `site/index.html`, and put your domain in `data-domains`. That way, opening the file on your laptop isn't counted.
3. Button clicks appear under **Events**:
   - `telegram-click` and `whatsapp-click`, each with a `location` property (`header` / `hero` / `final`) showing which button was used.

**Instagram attribution:** put UTM tags on your links, e.g. `https://YOUR_DOMAIN/?utm_source=instagram&utm_content=reel_05`. Umami reports them automatically. For a Story link sticker that goes straight to the bot, use `t.me/<bot>?start=ig_story_05`.

### Deploy (recommended: Cloudflare Pages, free)
**Why Cloudflare Pages.** It's free, serves the page from servers close to Kyrgyzstan, and is easiest if your domain's DNS is also on Cloudflare.

1. Cloudflare dashboard → Workers & Pages → Create → Pages → **Connect to Git** (same repo).
   - Build command: *(empty)*
   - Build output directory: `site`
2. Project → **Custom domains** → add your domain.
3. Check it on your phone, and check the link preview by pasting the URL into Telegram's "Saved Messages". Telegram caches previews; if an old one sticks, send the URL to @WebpageBot to refresh it.

### Preview image and icons
`site/og-image.png` is generated from `tools/og-image.html` (currently the working name). After changing that file:

```bash
CH="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
"$CH" --headless --hide-scrollbars --virtual-time-budget=5000 --window-size=1200,630 \
  --screenshot="$PWD/site/og-image.png" "file://$PWD/tools/og-image.html"
```

The favicon is `site/favicon.svg`. PNG versions: render `tools/icon.html` at 512×512 the same way, then
`sips -z 180 180 icon-512.png --out site/apple-touch-icon.png` and `sips -z 32 32 icon-512.png --out site/favicon-32.png`.

### Kyrgyz version (later)
The site already uses absolute paths (`/favicon.svg`, `/og-image.png`), so a copy in a subfolder works as is:

1. Copy `site/index.html` → `site/ky/index.html`, set `<html lang="ky">` and `og:locale` to `ky_KG`, and translate the text.
2. Change the Telegram links to `?start=site_ky` so `/stats` shows which language brought the lead.
3. Set `canonical` / `og:url` to `https://YOUR_DOMAIN/ky/` and uncomment the `hreflang` pair in **both** files.
4. Add a small "Кыргызча / Русский" link in the header of both pages.
