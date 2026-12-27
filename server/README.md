# KeyPresser server - setup

One small Flask app. It shows all your PCs, lets you control KeyPresser on them,
and gives a ⚡ Live view (screen + remote keyboard).

## 1. Install (on your server)
```bash
pip install flask waitress
mkdir kp-server && cd kp-server        # put server.py here
export KP_ADMIN_PASSWORD='choose-a-strong-password'   # Windows: set KP_ADMIN_PASSWORD=...
python server.py --port 5055
```
Data (PCs, tokens, login key) is saved in `data/` next to `server.py`.

## 2. Put it behind https (important)
Use nginx (or Caddy) in front, so the address is `https://kp.yourdomain.com`.
nginx example:
```nginx
server {
    server_name kp.yourdomain.com;
    client_max_body_size 5m;
    location / {
        proxy_pass http://127.0.0.1:5055;
        proxy_set_header Host $host;
        proxy_read_timeout 60s;      # live mode keeps requests open ~10-25 s
        proxy_buffering off;         # needed for the 10-30 pictures/s stream
    }
}
```
Then get a free certificate: `sudo certbot --nginx -d kp.yourdomain.com`.
Run `server.py` as a service (systemd) so it starts after reboot.

### Apache instead of nginx
```apache
<VirtualHost *:80>
    ServerName kp.yourdomain.com
    ProxyPreserveHost On
    ProxyTimeout 90
    ProxyPass        / http://127.0.0.1:5055/ timeout=90 flushpackets=on
    ProxyPassReverse / http://127.0.0.1:5055/
</VirtualHost>
```
`flushpackets=on` sends each live picture straight on (needed for 10-30 pictures/s).

## 3. Add a PC
Open `https://kp.yourdomain.com`, log in, type a name (e.g. `PC-1`) → **➕ Add PC**.
Copy the token it shows. (Or on the server: `python server.py --add-pc PC-1`.)

## 4. Connect KeyPresser on that PC
KeyPresser → **☁** button (top) →
- Server address: `https://kp.yourdomain.com`
- Token: paste
- ✔ **Connected**
- (optional) ✔ **Allow remote keyboard & click** - only if you want to type/click from ⚡ Live
- **✔ Test connection** → OK

The ☁ button turns green **☁ ✔** when connected, red **⚡ LIVE** when someone watches live.

## 5. Use it
- **Home page:** every PC with 🟢 running / 🟡 paused / ⚪ stopped / 🔴 offline.
- **Click a PC:** status, step, variables, last read, log, and buttons:
  Start · Stop · Pause · Resume · Restart project · Skip step · Next loop · Go to step ·
  Restart app · Open project & start · Set variable.
- **⚡ Live:** commands arrive in under a second, screen picture every 1-2 s
  (or only when it changes), remote keyboard (key bar, any combo, type text),
  tap the picture to click (if allowed on that PC). Live turns off by itself
  5 minutes after you close the page.

- **🧩 Smart live (30 / 15 / 10 per second):** the PC sends one full picture,
  then only the 64×64 squares that changed (packed into one small JPEG) and a
  full picture again every 10 s. Much less internet on screens that mostly
  stay the same. The old modes are still there.
- **🔗 Guest link** (PC page): a view-only link to the live screen for 10 min,
  30 min, 1 h, 1 day, 7 days or any minutes. No keyboard, mouse or files. It
  ends by itself; delete it any time in the same dialog. 🔗N on the home page =
  active links.
- **🔐 Signed connections:** KeyPresser 2.0.85+ signs every request with its
  token (HMAC-SHA256 with time + random nonce + body hash); the token is never
  sent, copied requests are refused, changed pictures are refused. Home page:
  tick **Only signed KeyPresser apps can connect** once every PC is updated
  (old ones show ⚠ old app).
- **Pictures only while watched:** a PC sends pictures only while a dashboard
  or guest page is open (they stop 15 s after you close it or switch tabs);
  otherwise it only says hello every 15 s.
- **⛶ Full screen:** live picture with ⌨ keyboard and 🖱 mouse (tap, double tap,
  long press = right click, scroll), a key bar for phones, 📱 type box.
- **📝 Files:** open `keypresser_settings.json` or any `projects/<name>.json` of
  that PC in a code editor (find / replace, go to line, copy all, format, check
  JSON, download, open a file from your computer). 💾 Save to PC checks the JSON,
  keeps the old file as `.bak`, and restarts KeyPresser if that file is in use.
- **🧩 Steps** (in 📝 Files and 📚 Library, next to 📝 JSON): see a project like
  in the app - sequence tabs, numbered steps, groups with sub-steps - and edit
  each step in a form: Find keywords (a | b | c), Gmail search (account,
  folder, tab, unread…, words / domains), Read, Count, Key, Paste, Set var,
  If, AI, waits, what happens next. Move ▲▼, copy, delete, add steps and
  sequences, project variables. Steps with a missing keyword / variable are
  shown before you can save.
- **📚 Library** (home page): JSON files kept on the server. ⬆ Upload several
  at once, ➕ New, edit, then **📤 Send to PCs** - tick one or many PCs and put
  it there as a project (`projects/<name>.json`) or as `keypresser_settings.json`
  (each PC keeps its own server connection and Gemini key). Offline PCs get it
  when they come online. On a PC's 📝 Files page, **📚 Copy to library** keeps a
  copy of that PC's file, and ➕ New makes a new project right on that PC.
- **🗑 Delete PC** (on each PC card and PC page): asks for the delete code
  (default `8989`, change it with `KP_DELETE_CODE=...` in the service file).
  The PC's token stops working at once.
- **⬆ Update app:** the PC downloads the newest KeyPresser and restarts.
- **⬆ Update server** (home page, top right - shows when GitHub has a newer
  server.py): downloads it, checks it, keeps the old one as `data/server.py.bak`
  and restarts the server. PCs reconnect by themselves.

Without Live, each PC checks in every 15 seconds (tiny messages), so commands
arrive within ~15 s.

## Safety
- Keep `KP_ADMIN_PASSWORD` strong, use https.
- Each PC has its own token. Delete a PC on the server = that token stops working.
- Remote keyboard/click is **off** unless allowed on the PC itself.
- The server can only send the fixed list of commands above - nothing else runs.
  Files: only `keypresser_settings.json` and `projects/*.json` can be read or
  written (saved keys and tokens in the settings stay encrypted for that PC).
