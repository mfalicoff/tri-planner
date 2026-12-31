# Self-hosting Tri Planner

Tri Planner is one container with one SQLite file. This guide covers running it on a home server with Docker
Compose or Podman, the server secret, connecting Garmin, intervals.icu and Apple Health, what leaves the server,
and backing up, restoring and upgrading.

One instance is for one athlete. Every data source is optional: with none, Tri Planner is still a complete
planner.

- [Run it](#run-it)
- [The server secret: `TRI_PLANNER_SECRET_KEY`](#the-server-secret-tri_planner_secret_key)
- [First run and signing in](#first-run-and-signing-in)
- [Signing in with your identity provider (OpenID Connect)](#signing-in-with-your-identity-provider-openid-connect)
- [Reaching it from your phone](#reaching-it-from-your-phone)
- [Garmin](#garmin)
- [Workouts on the watch: intervals.icu or FIT files](#workouts-on-the-watch-intervalsicu-or-fit-files)
- [Notifications on your phone](#notifications-on-your-phone)
- [Apple Health, through Health Auto Export](#apple-health-through-health-auto-export)
- [MacroFactor and other strength logs](#macrofactor-and-other-strength-logs)
- [Weather, and what leaves the server](#weather-and-what-leaves-the-server)
- [Where data lives](#where-data-lives)
- [Back up and restore](#back-up-and-restore)
- [Upgrade](#upgrade)
- [Settings reference](#settings-reference)
- [Troubleshooting](#troubleshooting)

## Run it

You need Docker with Compose, or Podman with a Compose provider, and a copy of this repository.

```bash
git clone https://github.com/mfalicoff/tri-planner.git
cd tri-planner

# The server secret (see the next section). The container user (uid 10001) must be able to read it.
mkdir -p secrets
openssl rand -base64 48 > secrets/secret.key
sudo chown 10001 secrets/secret.key && sudo chmod 400 secrets/secret.key
# Rootless Podman instead:
#   podman unshare chown 10001 secrets/secret.key && podman unshare chmod 400 secrets/secret.key

docker compose up -d --build     # builds the image from this checkout
```

Open `http://<server>:8000`. The first page is the setup (see [First run](#first-run-and-signing-in)).

- `TRI_PLANNER_PUBLISH=8080 docker compose up -d` serves on another host port. The container always listens on
  8000.
- The container runs as a non-root user (`tri`, uid 10001) and reports its health from `/healthz`.
- With Podman, build with `podman build --format docker -t ghcr.io/mfalicoff/tri-planner:latest .` so the
  image keeps its health check, then `docker compose up -d`.

Every push to `master` also publishes `ghcr.io/mfalicoff/tri-planner:latest` (and a `sha-<commit>` tag). Pulling
it needs read access to the package (`docker login ghcr.io` with a GitHub token that has `read:packages`). If you
have it, `docker compose pull && docker compose up -d` uses the published image instead of building.

### Without containers (Nix or uv)

For development, or to try it without Docker:

```bash
nix develop                      # Python 3.12, uv and Chromium; runs uv sync. Or install uv and run uv sync.
export TRI_PLANNER_SECRET_KEY="$(openssl rand -base64 48)"   # keep it: see the next section
uv run tri-planner               # http://127.0.0.1:8000
```

`TRI_PLANNER_DB` sets the SQLite file (default `data/tri-planner.db`) and `TRI_PLANNER_HOST` and
`TRI_PLANNER_PORT` where it listens (default `127.0.0.1:8000`).

`uv run tri-planner` also reads these from a `.env` file in the folder it runs in: copy `.env.example` to `.env`
(git-ignored) and fill it in. Variables already set in the shell win over the file.

## The server secret: `TRI_PLANNER_SECRET_KEY`

The Garmin and intervals.icu API keys you paste in Settings are encrypted before they are stored. The key that
encrypts them is the server secret, which the database never holds. A copy of the database without the secret
doesn't reveal your API keys.

**Generate it** once, with at least 32 characters:

```bash
openssl rand -base64 48
```

**Give it to the app** in one of two ways:

- `TRI_PLANNER_SECRET_KEY_FILE`: a file that holds it. `compose.yaml` mounts `./secrets` read-only at
  `/run/secrets/tri-planner` and reads `secret.key` from there. The file must be readable by uid 10001 (see
  [Run it](#run-it)). Surrounding whitespace, such as the trailing newline `openssl` writes, is ignored.
- `TRI_PLANNER_SECRET_KEY`: the value itself, in an environment variable. It wins over the file.

Without a secret, everything works except saving an API key: the key fields in **Settings → Connections** say
"Set TRI_PLANNER_SECRET_KEY on the server to save a key".

**Keep it** somewhere other than your database backups, for example in a password manager. Backups of the
database and of the secret should not sit together, or the encryption protects nothing.

**If it is lost or changed**, nothing else is lost: the plan, settings, synced history, the password and the
Health Auto Export token don't use it. Only the saved Garmin and intervals.icu keys become unreadable:

- Garmin sync and sending workouts stop. Each shows **Failing** in **Settings → Connections** with "A saved
  secret can't be read: TRI_PLANNER_SECRET_KEY has changed since it was saved." The Garmin banner says the sync
  has failed; the plan itself is fine.
- To recover, set the new secret, restart the app, and paste both keys again in Settings. If you don't have the
  Garmin key anymore, create a new one in Garmin Connect.

Changing the secret on purpose (rotating it) works the same way: set the new one, restart, paste the keys again.

## First run and signing in

A new instance opens on a short setup: race, start and hours, sports and strength (and running limited after an
injury, if it is), weekly routine, facilities and their opening hours (by day for a place open some days only) with
the hours the trainer and treadmill at home can be used, whether the gym has indoor bikes or treadmills, how far each place is from home, other activities, and location and units. Nothing is saved until the last step, where you
check the plan, choose a password (at least 12 characters) and create the plan. Until a password exists, the setup
is open to anyone who can reach the app, so **finish it before you expose the app** to the internet. Settings
can run the setup again later; answers you don't change stay.

Every page, form and API call needs you to sign in. Only `/healthz`, the sign-in page and the Health Auto Export
endpoint (which checks its own token) are open. A browser stays signed in for 30 days.

To set or change the password from the server (this signs every browser out):

```bash
docker compose exec tri-planner tri-planner set-password          # asks twice
echo "$PASSWORD" | docker compose exec -T tri-planner tri-planner set-password --stdin
uv run tri-planner set-password                                   # without containers
```

Session cookies are signed with `session.key`, created next to the database on first start (`/data/session.key`
in the container; `TRI_PLANNER_SESSION_KEY_FILE` names another file). If it is lost, a new one is created and
browsers sign in again; nothing else changes.

If an identity proxy (Authelia, Authentik, oauth2-proxy and the like) already signs you in, set
`TRI_PLANNER_TRUSTED_USER_HEADER` to the header it sets, for example `Remote-User`. Any request with that header is
signed in, so use it only when the app can be reached through that proxy alone and the proxy strips the header
from incoming requests.

The app can also sign you in with such a provider itself, without a proxy in front: see the next section.

## Signing in with your identity provider (OpenID Connect)

Optional, and off until you set it up on the server. The sign-in page then has a **Sign in with …** button next to the
password, for a provider you run (Authelia, Authentik, Keycloak, Pocket ID) or Google.

**One instance is still one athlete's plan.** Everyone on the list opens the same plan, with the same health data and the
same settings, and can change all of it. List only yourself, and people you would give the password to.

You need the app on an `https://` address, and at the provider a client (a "web application", confidential, with a
secret) whose redirect address, often called callback URL, is exactly:

```text
https://tri.example.com/sign-in/sso/callback
```

Then set, in the container's environment:

```yaml
    environment:
      TRI_PLANNER_PUBLIC_URL: https://tri.example.com
      TRI_PLANNER_OIDC_ISSUER: https://id.example.com
      TRI_PLANNER_OIDC_CLIENT_ID: the-client-id
      TRI_PLANNER_OIDC_CLIENT_SECRET_FILE: /run/secrets/tri-planner/oidc.secret
      TRI_PLANNER_OIDC_NAME: Pocket ID
      TRI_PLANNER_OIDC_ALLOWED_SUBJECTS: 5f0c1b9e-0000-0000-0000-000000000000
```

The secret file sits next to `secret.key`, readable by uid 10001 as in [Run it](#run-it). Restart the app after a change.

**Who gets in** is the list, not whoever has an account at the provider. An empty list lets nobody in: the button stays
away, and the sign-in page and the log say why.

- `TRI_PLANNER_OIDC_ALLOWED_SUBJECTS`: the provider's IDs for people (the `sub` claim), separated by commas. The better
  choice: an ID never changes and is never given to someone else. When someone who isn't listed signs in, the page that
  refuses them shows them their own ID (never anyone else's), to copy here.
- `TRI_PLANNER_OIDC_ALLOWED_EMAILS`: email addresses, separated by commas. One counts only when the provider puts it in
  the ID token and says there that it is verified (`email_verified`). Some, such as Authelia, leave it out by default:
  list the ID instead.

**Pocket ID**, as an example of one you run: choose **Add client**, enter the address above under **Callback URLs**, and
create a client secret. The issuer is Pocket ID's own address, such as `https://id.example.com`.

**Google**: in the Google Cloud Console, create an OAuth client of type "Web application" with the redirect address above
as an authorized redirect URI. Google takes only `https://` addresses there, and no bare IP address.

```yaml
      TRI_PLANNER_OIDC_ISSUER: https://accounts.google.com
      TRI_PLANNER_OIDC_NAME: Google
      TRI_PLANNER_OIDC_ALLOWED_EMAILS: you@example.com
```

Anyone can have a Google account, so the list is all that keeps strangers out. Google itself advises against telling people
apart by email address: once you know your ID, list it instead of the address.

For another provider, the issuer is the `issuer` value at `<issuer>/.well-known/openid-configuration`, to the letter,
including a slash at the end if it has one. If your provider's certificate comes from your own authority, point
`REQUESTS_CA_BUNDLE` at a file with that authority's certificate **and** the public ones; the Garmin and intervals.icu
connections use the same file.

**The password** stays as the way in when the provider is down. To turn it off, set `TRI_PLANNER_PASSWORD_SIGN_IN: "0"`.
That counts only while the provider is set up properly. `tri-planner set-password` keeps working; to sign in with the
password again, remove the setting and restart.

**A new instance** with these settings isn't open to whoever finds it first: the setup waits until someone on the list has
signed in. It still asks for a password at the end, unless password sign-in is off. If the settings are wrong, it stays
closed too: fix them, or run `tri-planner set-password`.

**Sessions** last 30 days, as with the password. Changing either list, the issuer or the client ID, or turning this off, signs
out everyone who came in through the provider once the app restarts, and a new password signs everyone out. Disabling an account at
the provider doesn't end a session here: take it off the list as well. **Sign out** ends the session here, not the one at the provider.

The app keeps nothing from the provider: no name, address, ID or token, in the database or the log.

## Reaching it from your phone

You'll use Tri Planner from a phone's browser, and Health Auto Export posts to it from the iPhone. Two common ways:

- **Home network only.** `http://<server's address>:8000` works while the phone is on the same network. Health
  Auto Export then only delivers at home.
- **A tunnel or reverse proxy with HTTPS**, such as Tailscale (the phone runs the Tailscale app), Cloudflare
  Tunnel, or Caddy or nginx with a certificate. This works away from home.

Behind a reverse proxy, pass the original `Host` (or `X-Forwarded-Host`) and set `X-Forwarded-Proto: https`. The
app uses them to mark the session cookie secure, to check that forms come from its own site, and to show the
Health Auto Export URL and the calendar link in Settings. If an access gate sits in front (Cloudflare Access, an identity proxy), let
`POST /api/health` through it: Health Auto Export can't sign in, and the endpoint checks its own token.

## Garmin

Garmin sync is optional. It brings activities (with their FIT files, for training load and planned-against-done)
and daily HRV, sleep, resting heart rate and body battery (for readiness), with stress, steps, SpO2 and VO2 max per
sport for the Health page. A metric your watch doesn't record is simply absent.

1. Set the [server secret](#the-server-secret-tri_planner_secret_key) first.
2. In Garmin Connect, create a Personal API key (under Personal API) and copy it.
3. In Tri Planner, open **Settings → Connections → Garmin**, paste the key and press **Save key**. If Garmin
   Connect shows an expiry date next to the key and the key doesn't carry one itself, enter it under **Key expires
   on**.

![Settings, Connections (formerly Data sources): Garmin connected, workouts sent through intervals.icu, Health Auto Export receiving](images/data-sources.png)

From then on only the key's last 4 characters show. The first sync goes back 8 weeks; the plan then starts from the training that history shows (as Settings → Hours
and sports says), unless you set your own figure there. Connected after the plan's first week, the finished weeks
stay as they were and the weeks still to plan start from that history. After that the app syncs every hour. **Settings → Connections → Sync status** lists each background job's last and next run, with **Run now**.

**Resting heart rate** comes with Garmin's daily summaries. For a day they have none, the app asks for that day's heart
rate instead, and leaves the day empty if that has none either. An instance that synced before without getting any
fills in the last 8 weeks once, at most 20 single days an hour, and works readiness and training load out again;
past weeks stay as planned. If the log says "Garmin's answers had no resting heart rate the app can read" (at most
once a day), either the watch doesn't record it or Garmin renamed the field: the line lists the names of the fields
Garmin sent, never their values, so it can go in a bug report.

**When the key expires.** Two weeks before, a banner on every page says when, with **Remind me in 3 days**, and
the Garmin row shows **Key expires soon**. Create a new key in Garmin Connect and paste it over the old one;
syncing works as usual until the day it expires. After that, or if the key is revoked, or not yet registered and
active in Garmin's developer portal, the sync fails with "Garmin refused the key (401)", Garmin shows **Failing** in
Settings, the Sync status row gives the same reason and a banner says since when. Today's activities and
readiness are missing until a new key is saved; the plan keeps working.

**Disconnecting.** **Disconnect**, under the saved key, forgets the encrypted key and stops the hourly sync (Sync
status says "Stopped: not connected"). What was already synced, and the sync history, stay. Paste a key again to
reconnect.

**The same activity twice.** When two devices record one session (the watch and a phone app, a head unit and a
virtual-ride app), the activities of one sport that overlap count once: the one with power, then heart rate, then the
longer. A triathlon or brick recorded as a multisport activity counts as its swim, ride and run legs when those were
synced too. Done hours, training load and the starting fitness all count it that way.

Garmin's Personal API only reads, so planned workouts reach the watch another way (next section).

## Workouts on the watch: intervals.icu or FIT files

Planned swim, bike and run sessions can go to the Garmin watch, with their steps and targets in your watts, paces
or heart rate. Strength and other activities are not sent. Pick one way under **Settings → Connections → Workouts on the
watch**:

- **intervals.icu** (automatic). In intervals.icu, connect your Garmin account with planned workouts uploaded, then
  copy the API key from Settings, Developer settings. Choose **intervals.icu** in Tri Planner, paste the key and
  press **Save**. The key is encrypted with the server secret like the Garmin key. The app sends the next 7 days
  every day at 6:00 and after every re-plan or change of thresholds, updating workouts the plan moved and removing
  ones it dropped; past days are never touched. Each session's page shows whether its workout was sent, with **Send now**.
- **FIT files only.** Nothing is sent anywhere. Each swim, bike and run session's page has **Download FIT file**,
  a workout file to copy to the watch's `GARMIN/NewFiles` folder over USB. (Garmin Connect's own import only takes
  finished activities, not workouts.)

The FIT download works in both modes.

**Send to Garmin Connect** (optional, by hand). Under the same page's **Send to Garmin Connect button**, sign in with
your Garmin email and password, and the verification code if Garmin asks for one. Each swim, bike and run session's
page then has a button that puts its workout on your Garmin Connect calendar on its day, from where it syncs to the
watch.

- It uses the unofficial API of Garmin's own apps (the `garminconnect` library), since Garmin offers no official way
  for one athlete to send workouts. It can stop working at any time; the FIT download stays as the way out.
- The password is used once and never stored. Garmin's sign-in token is stored encrypted with the server secret. It
  gives access to your Garmin account, so **Sign out** when you stop using it.
- Nothing is sent until you press the button, and a workout you sent isn't updated by itself when the plan changes:
  send it again, which updates the copy already there. **Sign out** leaves sent workouts on Garmin Connect.
- With intervals.icu on as well, the watch gets both copies of a workout.

**Open water** (**Settings → Facilities and equipment**) is optional: give the hours, travel and season, and the wind and
cold that send the swim to the pool. It also needs your town under **Location and units**, for daylight. One easy swim a
week in Build and Peak then goes there. These swims are by time and effort and aren't sent to the watch: start an
open-water swim on it yourself, and it still counts as the planned one once it syncs. The app doesn't know the water's
temperature, currents or quality.

Set your **Pool length** under **Settings → Facilities and equipment** (25 m to start with; metres or yards). Swims are
then written in whole lengths of it, and the watch is told the length where the format allows it:

- The FIT file holds the pool's length and whether it is in metres or yards.
- intervals.icu gets a `pool length: 50m` line at the end of the workout, which it passes on to Garmin. Without one it
  takes 25 m, so a 25 m pool has no line. Its developer describes this line for metres and yards. In a yard pool, people
  have reported Garmin watches showing the intervals converted to metres (500 yd as 457 m) and counting one length short
  on a long one.
- Neither has been tried on a real watch with Tri Planner yet, so check the first swim you send. A length with decimals
  (33.33 m) may not get through intervals.icu: one person reported that 33.3 yd didn't reach their COROS watch.
- **Send to Garmin Connect** doesn't send the pool's length yet, only distances in whole lengths of it.

A new pool length reaches workouts already sent to intervals.icu at the next daily send, or with **Send now**.

Switching from intervals.icu to **FIT files only** removes the workouts the app sent for today on from the
intervals.icu calendar (and so the watch), since nothing would keep them up to date any more; past days stay. The
saved notice says how many it removed, or which couldn't be removed and why, so you can delete them in intervals.icu.
The key stays saved for switching back. **Disconnect**, under the saved key, does the same and also forgets the key.

## Apple Calendar: your training as a calendar subscription

Your planned swim, bike, run and strength sessions (bricks, tests and commute legs too) can show in Apple Calendar.
Other activities (hockey, your own activities, a club ride that counts as a ride) are never in it. It is off until
you turn it on.

1. Open **Settings → Connections → Calendar** and press **Turn on calendar link**. The link needs the server secret
   (`TRI_PLANNER_SECRET_KEY`): the token in it is stored encrypted with it, like the Garmin key, so Settings can
   show the link again.
2. On the iPhone or Mac, press **Add to Calendar** (it opens the `webcal://…/cal/<token>.ics` link and Calendar
   offers to subscribe), or **Copy** it and add it in Calendar as a new subscribed calendar.

To give events a location, add your places (a work gym, your regular gym, a pool, a route) under **Settings →
Facilities and equipment → Saved places**, with an address if you want one, and tick what each is the usual place
for. Pick another for a single session on that session's page. The addresses go into the calendar feed.

The calendar holds the last 2 weeks and every week left in the season, one event per session (one per part for a
session on the commute), in UTC, so a day on a trip in another time zone is at the trip's times. It asks calendars to
refresh about every hour; a moved session moves and a dropped one disappears at the next refresh. Apple Calendar on a
Mac lets you pick the refresh interval when you subscribe. **Regenerate link** stops the old link at once (subscribe
again with the new one); **Turn off** stops it and forgets the token. A calendar that was subscribed keeps its last
events until you remove the subscription.

**Keep `/cal/` off the internet.** Apple Calendar fetches the subscription from the phone or Mac itself, so the link
only has to work where they reach the app: your home network, or a VPN such as Tailscale. Google Calendar and
Outlook.com fetch from their own servers on the internet and can't use it. To keep it that way, the link only
answers private addresses while **Only answer from your home network or VPN** is on, which it is by default: home
networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), the machine itself, IPv6 local addresses, and
Tailscale's `100.64.0.0/10`. Anything else, like a wrong or missing token, gets a bare `404`. Requests are also
rate-limited per address.

The check sees the address of whatever connects to the app. Behind a reverse proxy, that is the proxy:

- Name the proxy in `TRI_PLANNER_TRUSTED_PROXIES` (addresses or networks, comma-separated, for example
  `172.18.0.0/16` for the Compose network or `127.0.0.1`), and have it set `X-Forwarded-For`. The app then reads
  the client's address from that header, and only from those proxies.
- A request that carries `X-Forwarded-For`, `Forwarded` or `X-Real-IP` from a proxy that isn't named is refused
  while the check is on: its real client can't be known.
- If the proxy also faces the internet, don't route `/cal/` through it at all (in Caddy, `respond /cal/* 404`; in
  nginx, `location /cal/ { return 404; }`), and reach the calendar on the home address or the VPN instead. A proxy
  that strips forwarding headers and isn't named would make every request look like it comes from the proxy, a
  private address.
- Docker's published ports usually keep the client's address. Docker's userland proxy (used for IPv6 without
  `ip6tables`, or when turned on) shows every client as the Docker gateway, a private address, so don't publish the
  port to the internet.

Turn the check off only if you understand the above and want the link reachable from outside: the token (256
random bits) is then all that protects your plan.

## Your own calendars: plan around work, matches and evenings out

Give the app the private link of a calendar and the week is planned around its events. It only reads: nothing in your
calendar ever changes, and no sign-in to Google, Apple or Microsoft is involved. It needs the server secret
(`TRI_PLANNER_SECRET_KEY`), as the link is stored encrypted with it.

1. Get the calendar's link:
   - **Google Calendar**, on a computer: Settings, pick the calendar on the left, **Integrate calendar**, then copy the
     **Secret address in iCal format** (not the public address). **Reset** there makes a new link and
     stops the old one. A work or school administrator may have turned it off.
   - **iCloud**: in Calendar, share the calendar, turn on **Public Calendar** and copy the link (it starts with
     `webcal://`). Anyone who has the link can read that calendar.
   - **Outlook** on the web: Settings, **Calendar**, **Shared calendars**, **Publish a calendar**, pick the calendar and
     how much it shows (titles need more than "when I'm busy"), then copy the **ICS** link. A work or school account
     may have it turned off.
   - Any other calendar that gives an `https://`, `http://` or `webcal://` link to an `.ics` file.
2. Paste it under **Settings → Connections → Your calendars**, name it and say what its events are: **Busy** (nothing
   planned then), one of your Other activities, another activity (with its intensity, whether it loads the legs and
   what it counts as) or **Ignored**. Once added, exceptions by event name can say otherwise ("hockey" in a work
   calendar). All-day events and events marked free are left out unless you count them.

**How fresh it is.** The app reads each calendar every hour, and at once with **Read now**. The service decides how
often it updates the copy behind the link, and none of the three says how often in its help pages, so a change you
just made may not be there yet, even after Read now. A change re-plans only the weeks it
touches, moves as little as it can and is listed under Changes the app made. Finished days never change.

**An event you're not going to.** **Hide** it on the Week page (its "…"): it no longer counts, and stays in your
calendar. A repeating event is hidden once, or every time. "1 hidden event" under the week lists it, with **Show
again**. It stays hidden if its title or time changes, and if it moves to another day, where the list says so.

**While you're ill or injured.** Activities from your calendar come off with the training, as your other activities do,
and busy times stay. They are back if you undo the days off.

**What is kept.** Each event's time, title, whether it is busy or free, and the calendar's own id for it, from this
week to the season's end. No description, place, guests or anything else. The titles are in your database, your export and
the Week page, never in the app's own calendar link nor sent anywhere. **Remove** deletes the link and the events;
weeks that are over keep what they were planned around. The app's own calendar link, subscribed in the calendar you
add, is recognised and left out.

**A calendar on your home network.** The app refuses links that lead to a private address (your router, another
service on the server), checked again on every redirect. If you host your calendar yourself, name its address or
network on the server: `TRI_PLANNER_CALENDAR_NETWORKS=192.168.1.20/32`. With it, whoever is signed in can make the app
read web pages at those addresses, so keep it to the calendar's own.

A file over 10 MB or with too many events is refused, and so is one that takes over 25 seconds to arrive. If a calendar
can't be read, its last events are kept, and Settings → Connections says why.

## Notifications on your phone

The app plans again every evening and after each sync. With notifications on, a message on your phone says so when it
matters: a session of the next 7 days the app moved, made easy or dropped, and why; low readiness on a day with a hard
session, with what the plan did about it; and a sync that keeps failing (for 6 hours, then once more when it works
again) or a Garmin key about to expire. They are off until you turn them on, and each kind has its own switch. What you
change yourself is never told.

Messages go through [ntfy](https://ntfy.sh), a free app for iPhone and Android with a public server, or
[your own](https://docs.ntfy.sh/install/). It needs the server secret (`TRI_PLANNER_SECRET_KEY`), as the topic and the
token are stored encrypted with it.

1. Install the ntfy app on your phone.
2. Open **Settings → Connections → Notifications**. A long random **topic** is filled in: subscribe to it in the ntfy
   app (**+**, then the topic, and your server's address if it isn't ntfy.sh) before you save. Afterwards only its last
   4 characters show.
3. Pick what to be told about and the quiet hours, give your server's address and an **access token** if it asks for
   one, and press **Turn on notifications**.
4. Press **Send a test**.

**Who can read them.** The messages aren't encrypted for you alone: the server they pass through can read them. On
ntfy.sh anyone who knows the topic can too, so the topic works like a password: keep the random one, and share it with
nobody. ntfy.sh keeps a message for 12 hours, and hands it to Google's or Apple's push service to reach your phone
([its privacy policy](https://docs.ntfy.sh/privacy/)). For messages only you can read, run your own ntfy server with
access control, and give the app a token that can only write to the topic. On an iPhone your own server needs
[`upstream-base-url`](https://docs.ntfy.sh/config/#ios-instant-notifications) for messages to arrive at once; ntfy.sh
then gets a message's ID and a hash of the topic's address, not its text.

**What is in one.** The session's name, its day and time before and after, and why ("Heavy snow forecast 8:00–9:00",
"Your calendar changed", "Readiness is red"). For example:

> **Low readiness today**
> Readiness is red. Bike intervals became an easy ride, today 17:30.
> Undo is on the Week page, under Changes the app made.

Never your heart rate, HRV, sleep, weight, what you eat, places or the names of events in your calendar.

**The link in a message.** Set `TRI_PLANNER_PUBLIC_URL` to this site's address, as your phone opens it
(`https://tri.example.com`, or `http://192.168.1.10:8000` on your home network), and tapping a message opens the
page with the change, and its Undo when it has one. The address is then in each message. Without it, messages have no link.

**Quiet hours** (22:00 to 7:00 unless you change them) are on your clock, a trip's while you are away. What comes up in
them arrives afterwards in one message, and only what still matters: a session put back, done or over is left out.

**Which addresses.** Unlike a calendar's link, the server may be on a private network, since one at home is the private
way to do this. So whoever is signed in can make the app send a message to an address on your network; the page never
shows what came back, only whether it worked. Plain `http://` is only for private addresses: over the internet it has
to be `https://`, with a certificate the app trusts. Redirects aren't followed, and an address that is
link-local (where cloud servers keep their credentials) is refused.

**When a message can't be sent**, the page says why. It is tried again after 5 minutes, 30 minutes and 2 hours, then
given up, and never holds up a sync or a plan. If the server got it but didn't answer, it isn't sent again, so you
don't get it twice.

**Turn off** forgets the topic, the token and anything waiting. Changing the server's address forgets the token too.

## An agent: ask about your training, and change the plan in a conversation

An agent such as [Claude Code](https://claude.com/claude-code) can read how training is going and, if you allow it,
change the plan with you. It connects to the app over [MCP](https://modelcontextprotocol.io/) (Streamable HTTP) at
`/mcp`. This is off until you make a token.

**What an agent reads goes to the company that runs its model**, under your agreement with them: the season and race,
your sessions and other activities, what you did of them, training load and each morning's readiness. It isn't given
heart rate, sleep, weight, food, routes or places, nor the names of recorded activities, and an event from your own
calendars is only busy time. It can never read keys or passwords, change how you sign in or who may connect, change your
settings, or delete anything.

1. Open **Settings → Connections → Agents** and press **Create token**, for one of:
   - **Read only**: the season, each week and why it is as it is, each sport against its plan, load and readiness.
   - **Read and change**: that, and it can move a session, add one, give a sport priority for some weeks and take days
     off while you are ill or injured.
2. Copy the token now: afterwards only its last 4 characters show. Only its hash is stored.
3. Give the agent the address on that page and the token. For Claude Code:

   ```bash
   claude mcp add --transport http tri-planner http://<server>:8000/mcp --header "Authorization: Bearer <token>"
   ```

   Another agent needs to send the header `Authorization: Bearer <token>`. Signing in through a browser (OAuth) isn't
   supported, and an agent that connects from its maker's servers can't reach an address on your home network.

**A change takes two steps.** The agent proposes it and gets each week before and after, with nothing stored; then it
applies exactly that. The rules of the plan hold as they do in the app, and a change that breaks one is refused with the
reason. A proposal lasts 30 minutes and is refused once the plan has changed since. The app can't check that the agent
asked you in between, so keep your agent's own question before `apply_change` on. A change made this way says "Asked for
through an agent" on the Week page and has Undo there.

**Keep `/mcp` off the internet.** Like the calendar link, it only answers private addresses and Tailscale's while **Only
answer from your home network or VPN** is on, which it is by default; anything else gets a bare `404`. What that section
says about [reverse proxies and Docker](#apple-calendar-your-training-as-a-calendar-subscription) holds here too: name
the proxy in `TRI_PLANNER_TRUSTED_PROXIES`, and don't route `/mcp` through one that faces the internet. If an access gate
sits in front, let `POST /mcp` through it. Over plain `http://` anyone on the same network could read the token, so use
HTTPS or a VPN on a network you share.

**Revoke** stops a token at once. The page shows when each was last used and the last change made with it. Too many
requests with a wrong token are refused for a while.

## Apple Health, through Health Auto Export

[Health Auto Export](https://help.healthyapps.dev/en/health-auto-export/automations/rest-api) is an iPhone app
that posts Apple Health data to a URL. Tri Planner uses it for daily calories, carbohydrate, protein, fat and body
weight (from MacroFactor or any app that writes them to Apple Health). It is optional.

1. In Tri Planner, open **Settings → Connections → Apple Health**. Copy the **URL** (`https://<your
   host>/api/health`) and press **Create token**. Copy the token now: it shows for a few minutes, and afterwards
   only its last 4 characters. A double-click or a reload doesn't make another token: the one shown is the one in
   force.
2. In Health Auto Export, add a **REST API** automation:
   - URL: the one you copied. It must be reachable from the phone (see
     [Reaching it from your phone](#reaching-it-from-your-phone));
   - export format JSON, data type Health Metrics;
   - metrics: Dietary Energy, Carbohydrates, Protein, Total Fat, and Weight & Body Mass (others are ignored);
   - header `Authorization` with the value `Bearer `, a space, then the token;
   - Summarize Data on, Time Grouping by day, so each request carries whole days;
   - run it every hour or so. Posting a day again replaces that day's values for the metrics sent, so overlapping
     exports are harmless.
3. Once data arrives, the row shows **Receiving** and "Last data" with the time.

iOS lets apps read Health data only while the phone is unlocked, so exports arrive when you use the phone.
Kilojoules, pounds and milligrams are converted. A wrong or missing token gets `401`. Values no person can have
(a body weight outside the 20–300 kg Settings accepts, negative or absurd calories and macros) and days after today
are skipped, and the answer counts them: `{"days": 3, "skipped": 1}`. **New token** stops the
old one; only the token's SHA-256 hash is stored, so the server secret isn't involved.

## MacroFactor and other strength logs

Under **Settings → Connections → MacroFactor**, upload MacroFactor's `.xlsx` data export: strength
workouts with their sets (matched to the day's planned strength session, and counted toward training load whether
planned or not), leg sets and volume per day from the muscle-group sheets, and each day's expenditure estimate,
trend weight, scale weight, intake and steps. Importing an export that overlaps an earlier one replaces the
overlapping days. Units come from the column headers and are stored in metric; warm-up sets don't count. Values
no person can have, and days after today, are skipped, and the import says how many.

When a day has values from both MacroFactor and Apple Health, MacroFactor's are used and the day is counted once.
When a watch also recorded the workout, the watch's activity is kept for matching and load, and the import's sets
stay with it.

Lifts from another app can be uploaded as a CSV with a header row: `date` (YYYY-MM-DD) and `exercise`, and
optionally `sets`, `reps`, `weight (kg)` or `weight (lb)`, `workout` and `duration` (minutes). Without a duration a
workout counts 3 minutes a set.

## How a session felt

On a done session's page, or on the page of an activity that wasn't planned, you can add an effort out of 10 and a
note of up to 280 characters.

If you rate the workout on your Garmin watch when it ends, that rating is used and shown as "From your watch", with
nothing to type. It is in the activity's FIT file, so activities synced before are read too, in the background after
the update. The watch asks for it when
[Self Evaluation](https://www8.garmin.com/manuals/webhelp/fenix6-6ssport/EN-US/GUID-743C403F-B72D-4929-8FB8-D2178FA6FB11.html)
is on, on most watches in each activity's settings: **Always**, or **Workouts Only**. It may be off. Give the rating
before you save: users report that one changed later in Garmin Connect isn't in the file. An effort you type in Tri
Planner wins over the watch's, through syncs too, until you take it back. So does one you pick when
logging a session by hand, once the activity syncs; the effort of "Done as planned", or one the form filled in and you
left as it was, gives way to the watch's. Only the effort is read, not how you felt.

What you type is kept with the activity (the `activity_feels` table) or with a session logged by hand
(`session_logs`). It is in the export, and an activity's is deleted with the synced data. Notes are never logged, sent
to another service or put in the calendar.

## Weather, and what leaves the server

The weather forecast comes from [Open-Meteo](https://open-meteo.com/), with no key and no account. It moves
outdoor rides and runs away from rain, storms, strong wind, snow, cold, freezing rain and heat, and at 6 pm re-plans the
next 3 days if the forecast for a planned outdoor session got worse. With a place for the race in Settings → Race, race
day's forecast there is used in the race estimate and on the race-day plan from 7 days before.

Each synced outdoor swim, ride or run keeps the weather of the hours it was done in (temperature, "feels like", wind,
rain and snow), shown in the session page's Planned and done. It comes from the same forecasts, so nothing more is
sent. Activities indoors, on days away from home or in another time zone keep none, nor do those from before a place
was set. It is stored in the database (the `activity_weather` table, in the export) and deleted with the synced data.

Everything the server sends out:

| To | What | When |
| --- | --- | --- |
| Open-Meteo geocoding | The town or city name you typed | Once, when you save it in the setup or Settings (your place, and the race's if you give one) |
| Open-Meteo forecast | That place's coordinates (4 decimals), the weather fields wanted and the number of days | Every 3 hours, once a place is set |
| Open-Meteo forecast, for the race | The race's place's coordinates (4 decimals), the race's date and the weather fields wanted | Every 3 hours in the last 7 days before the race, once the race has a place |
| Your calendars' servers | A request for the private link you gave, and nothing about you or the plan | Every hour, once you add a calendar |
| Garmin | Your Personal API key, to read your own data | Every hour, once a key is saved |
| Garmin Connect (unofficial API) | Your Garmin email, password and verification code; then a session's workout | When you sign in under Settings; when you press Send to Garmin Connect |
| Your identity provider | The client's ID and secret, and the code from your sign-in | When someone signs in with it, only if you set one up |
| Your ntfy server (ntfy.sh unless you change it) | The topic, your access token, and each message: a session's name, day, time and why it changed, or which sync fails; and this site's address if `TRI_PLANNER_PUBLIC_URL` is set | When there is something to tell, only with notifications on; and for each test |
| Your agent, and the company that runs its model | The season, your weeks, what you did, training load and readiness | When the agent asks, only once you made it a token |
| intervals.icu | Your API key and the next 7 days' planned workouts | Daily at 6:00 and after re-plans, with intervals.icu chosen |

One more thing can leave, from **your browser** rather than the server, and only if you turn it on: the streets behind a
finished workout's route (Settings → Location and units → Routes, off by default). The app always draws the route itself,
from the positions in the activity's own file, and with the setting off the page asks no other site for anything. With
it on, opening a workout with a route loads the map pictures behind it from OpenStreetMap
(`tile.openstreetmap.org`). It then sees which pictures were asked for, so roughly where you train, your IP address, your
browser's name and this site's address (such as `https://tri.example.com/`, which
[its policy](https://operations.osmfoundation.org/policies/tiles/) asks for), but not the page, the workout or the route.
To use another map service, or your own, set `TRI_PLANNER_MAP_TILES` to its tile address, with `{z}`, `{x}` and `{y}`
in it, and `TRI_PLANNER_MAP_CREDIT` to the credit it asks for, then restart. The address is part of the page, so a key in
it is visible to anyone signed in. A reverse proxy that sets `Referrer-Policy: no-referrer` doesn't stop the pictures: the
page asks for this site's address to be sent with them.

Only the coordinates the geocoder returned for the town go to the forecast, never anything more precise, and
neither the place nor the coordinates are logged. A GPX file of the race's course is read on your server and only its
slopes are kept. A workout's positions are never logged. Nothing else is sent: no analytics, no fonts or scripts from
other sites. Health Auto Export posts to your server, never the other way.

## Where data lives

| What | Where | In backups? |
| --- | --- | --- |
| Settings, plans, edits, synced activities, health, nutrition, encrypted API keys, password hash, token hash | The SQLite file: `/data/tri-planner.db` in the `tri-planner-data` volume (`TRI_PLANNER_DB`) | Yes |
| Session-cookie key | `/data/session.key` in the same volume | Not needed: losing it only signs browsers out |
| Server secret | `./secrets/secret.key` on the host, mounted read-only | Keep it separately, never with the database |

**Settings → Export and delete → Download everything** gives one JSON file of your settings, plans, activities,
daily health and nutrition, for your records or another tool. It is not a backup the app can restore from: use the
SQLite backup below.

## Back up and restore

Back up with SQLite's backup API, which gives a consistent copy while the app keeps running:

```bash
docker compose exec tri-planner python -c "import sqlite3; s = sqlite3.connect('/data/tri-planner.db'); d = sqlite3.connect('/data/backup.db'); s.backup(d); d.close(); s.close()"
docker compose cp tri-planner:/data/backup.db ./tri-planner-$(date +%F).db
docker compose exec tri-planner rm /data/backup.db
```

Without containers, run the same Python with `uv run python -c ...` on the file `TRI_PLANNER_DB` names.

Restore the same way, into the existing file, so it keeps the container user as its owner (a file copied over it
with `docker compose cp` would belong to another user, and the app could no longer write to it):

```bash
docker compose cp ./tri-planner-2027-02-16.db tri-planner:/data/restore.db
docker compose exec tri-planner python -c "import sqlite3; s = sqlite3.connect('/data/restore.db'); d = sqlite3.connect('/data/tri-planner.db'); s.backup(d); d.close(); s.close()"
docker compose exec tri-planner rm /data/restore.db
docker compose restart
```

A restored database needs the server secret it was saved with to read its API keys. With another secret, paste
the keys again (see [If it is lost or changed](#the-server-secret-tri_planner_secret_key)).

## Upgrade

Back up first. Then, from your checkout:

```bash
git pull
TRI_PLANNER_COMMIT=$(git rev-parse HEAD) docker compose up -d --build
```

Or, with the published image: `docker compose pull && docker compose up -d`. `latest` follows every push to `master`;
a release also has its version as a tag (`0.2.0`, and `0.2` for its latest fix), to stay on it.

The bottom of Settings says what is running: the version, and the commit the image was built from (when it was built
with `TRI_PLANNER_COMMIT`, as the published image and the command above are). Each version's changes are in
`CHANGELOG.md` and the repository's releases.

The database stays in its volume. On start, the app adds the tables and columns a new version needs. Going back to
an older version isn't supported: to go back, restore the backup made before upgrading.

**Plans.** A version that stores a list of plans (a `plans` table) turns the race in your settings into your first
plan, the primary one, the first time it starts. Nothing else is touched: your settings, every planned and finished
week, your edits, an open draft and your finished seasons stay as they were, and the pages show what they showed.
An older version ignores the table, so restoring the backup is still the way back. If you run an older version
for a while without restoring (it changes only your settings) and upgrade again, your plan takes what you changed
there the first time the newer version starts.

## Settings reference

| Variable | Default | What |
| --- | --- | --- |
| `TRI_PLANNER_SECRET_KEY` | none | The server secret that encrypts API keys (at least 32 characters) |
| `TRI_PLANNER_SECRET_KEY_FILE` | none (`compose.yaml`: `/run/secrets/tri-planner/secret.key`) | A file that holds the server secret |
| `TRI_PLANNER_DB` | `data/tri-planner.db` (container: `/data/tri-planner.db`) | The SQLite file |
| `TRI_PLANNER_HOST`, `TRI_PLANNER_PORT` | `127.0.0.1`, `8000` (container: `0.0.0.0`, `8000`) | Where the app listens |
| `TRI_PLANNER_PUBLISH` | `8000` | The host port `compose.yaml` publishes |
| `TRI_PLANNER_SESSION_KEY_FILE` | `session.key` next to the database | The key that signs session cookies (at least 32 bytes) |
| `TRI_PLANNER_TRUSTED_USER_HEADER` | none | The header an identity proxy sets to the signed-in user |
| `TRI_PLANNER_TRUSTED_PROXIES` | none | Reverse proxies (addresses or networks, comma-separated) whose `X-Forwarded-For` the private-networks check of the calendar link and of `/mcp` reads |
| `TRI_PLANNER_CALENDAR_NETWORKS` | none | Private addresses or networks (comma-separated, for example `192.168.1.20/32`) a calendar link may lead to, for a calendar hosted at home |
| `TRI_PLANNER_PUBLIC_URL` | none | The app's own address, for signing in with an identity provider (which needs `https://`) and for the link in a [notification](#notifications-on-your-phone) |
| `TRI_PLANNER_OIDC_ISSUER` | none | The identity provider's issuer address ([OpenID Connect](#signing-in-with-your-identity-provider-openid-connect)) |
| `TRI_PLANNER_OIDC_CLIENT_ID` | none | The app's client ID at the provider |
| `TRI_PLANNER_OIDC_CLIENT_SECRET`, `TRI_PLANNER_OIDC_CLIENT_SECRET_FILE` | none | The client's secret, or a file that holds it |
| `TRI_PLANNER_OIDC_ALLOWED_SUBJECTS` | none | Who may sign in, by the provider's ID, separated by commas |
| `TRI_PLANNER_OIDC_ALLOWED_EMAILS` | none | Who may sign in, by verified email address, separated by commas |
| `TRI_PLANNER_OIDC_NAME` | the issuer's host name | The provider's name on the sign-in button |
| `TRI_PLANNER_PASSWORD_SIGN_IN` | `1` | `0` turns password sign-in off, while an identity provider is set up |
| `TRI_PLANNER_MAP_TILES` | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | The map pictures behind routes, for athletes who turn streets on ([what leaves the server](#weather-and-what-leaves-the-server)) |
| `TRI_PLANNER_MAP_CREDIT` | `© OpenStreetMap contributors` | The credit shown on the map |
| `TRI_PLANNER_JOBS` | `1` | `0` turns background jobs (syncs, forecast, re-plan, sending) off |

Everything about the athlete (race, hours, routine and commute, facilities, other activities, thresholds, units, location,
rule penalties, weather thresholds) is set in the app, under **Settings**.

**Settings → Rules, export, setup → When to ask you** sets, rule by rule, whether the planner asks (the
session is marked **Your call** on the Week page and Today, and the athlete keeps it, moves it or skips it) or decides on
its own and says so under Trade-offs. Dropping a session always asks.

**Settings → Rules, export, setup → Planner details** (off by default) keeps, with every week the planner solves, why it put each
session where it did and what else it weighed. It adds well under a second to each solve, and the explanation is
stored in the database beside the week (the `planner_details` table, in the export). The Week page's week menu (…)
opens it, with **Copy as text** and a JSON download for pasting into an issue. Turning it on or off re-plans the weeks
not over yet, so their details appear or go.

## Troubleshooting

| You see | Why | Fix |
| --- | --- | --- |
| "TRI_PLANNER_SECRET_KEY_FILE names a file that can't be read." | The file is missing, or the container user can't read it (a `chmod 600` file owned by you is unreadable to uid 10001) | `chown 10001` the file (`podman unshare chown` with rootless Podman), then restart |
| "Set TRI_PLANNER_SECRET_KEY on the server to save a key" | No server secret | Set one, then restart |
| "A saved secret can't be read: TRI_PLANNER_SECRET_KEY has changed since it was saved." | The secret differs from the one the keys were saved with | Restore the old secret, or paste the keys again |
| "Garmin refused the key (401)" | The Garmin key expired, was revoked or replaced, or isn't registered and active in Garmin's developer portal yet | Check the key in the developer portal, or create a new one in Garmin Connect and paste it |
| "intervals.icu refused the API key. Check it in Settings." | Wrong or revoked intervals.icu key | Copy it again from intervals.icu |
| "Garmin no longer accepts the saved sign-in. Sign in again in Settings." | The Garmin Connect sign-in ran out, or you changed your Garmin password | Sign in again under Settings, Connections, Workouts on the watch |
| "The link points into a private network" when adding a calendar | The calendar is on your home network, or behind a DNS name that points there | Name its address in `TRI_PLANNER_CALENDAR_NETWORKS`, then restart |
| Notifications say "The server refused it" | The topic is protected, or the token is wrong or can't write to it | Paste a token that can write to the topic |
| Notifications say "its address has to start with https://" | A plain `http://` address that isn't on a private network | Use the server's `https://` address |
| An agent gets `404` from `/mcp` | No token was made, or it connects from an address that isn't private | Make one under Settings, Connections, Agents; connect over the home network or VPN, and name a reverse proxy in `TRI_PLANNER_TRUSTED_PROXIES` |
| An agent gets `401` from `/mcp` | The token is wrong, was revoked, or was replaced by a new one | Create one and give it to the agent |
| A calendar's link no longer works | It was reset or the calendar is no longer shared | Copy the new link, add it, and remove the old calendar |
| "Single sign-on is off: …" on the sign-in page | A setting for the identity provider is missing or wrong, or nobody is listed | Set what the message names, then restart |
| "That … account isn't on this instance's list" | The provider's ID isn't listed, or the email address isn't, or isn't verified there | Add the ID the page shows to `TRI_PLANNER_OIDC_ALLOWED_SUBJECTS` |
| "… can't be reached right now" when signing in with a provider | It is down, or its answer can't be used | The log has the reason: `SSLError` is a certificate the server doesn't trust; "the provider's own issuer differs" means `TRI_PLANNER_OIDC_ISSUER` isn't exactly what the provider calls itself |
| "…'s answer couldn't be checked" | The log has the reason | `invalid_client` is a wrong client ID or secret; `ExpiredTokenError` a wrong clock on one of the two servers |
| Health Auto Export gets `401` | Wrong token, or the `Bearer ` prefix is missing | Check the header, or create a new token |
| Pages fail with an error after a restore | The restored file belongs to another user | Restore through the backup API as above |
| `docker compose exec` fails under Podman with an OCI permission error | A Podman and Compose quirk on some hosts | `podman exec <container> ...` runs the same command (`docker compose ps` shows the name) |
