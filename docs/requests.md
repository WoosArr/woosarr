# Requests through Seerr (P13-01)

Members request movies and TV shows from Discord with a slash command (default **`/request`**). WooSarr hands every request to [Seerr](https://github.com/seerr-team/seerr) (Overseerr and Jellyseerr use the same API and work too) **as the member's own Seerr user**. Seerr's permissions, quotas, auto-approval, 4K settings and Sonarr/Radarr routing all apply as if the member had used Seerr's website.

## Setup

1. In Seerr: **Settings → General → API Key**, copy it.
2. In WooSarr: **Integrations → Seerr (requests)**. Enter the address WooSarr can reach Seerr on, for example `http://192.168.1.10:5055`. Use Seerr's own address, not an SSO or login portal in front of it. Paste the key, press **Test**, then **Save**.
   - *Test* calls `GET /api/v1/status` (is this Seerr?), `GET /api/v1/auth/me` (is the key valid?) and `GET /api/v1/user` (how many users come from Plex?). Nothing is saved until **Save**.
   - The key is stored encrypted like the Plex and Discord tokens, redacted from logs and never returned by the API.
3. The bot registers the request command within a few seconds; the Integrations page and the Requests page show the name it registered.
4. Check **Settings → Requests** (below).

## What members see

- `/request title:` suggests matching movies and shows as they type (up to 25, with year and "available" / "requested" notes; plain text, as Discord allows no links there). Picking a suggestion opens it directly; typing something and sending it shows a numbered list of matches linking to TMDB, with a menu (numbered the same) to choose from. Clicking a link only opens the page; it never selects the title. Matches are ordered by how closely the title matches what was typed, then by how well known the title is on TMDB, so the famous *The Fall* comes before a dozen namesakes nobody has rated; the numbered list reads two pages of TMDB results (40), suggestions one (Discord allows 3 s). Add the year to narrow it down: `The Fall 2006` or `The Fall (2006)` puts that year's titles first (a title that ends in a number, like *Blade Runner 2049*, still matches as a title).
- **Paste a link instead of typing** (easiest on a phone): open the title in the IMDb or TMDB app or website (or TVDB), tap **Share → Copy link**, and paste it after `/request`. The title's card opens straight away. Links to other sites (Letterboxd, YouTube, Netflix, …), and IMDb or TMDB pages that aren't a title (actors, lists) are refused with a note on what works. TVDB links usually name the show (`thetvdb.com/series/the-killing-2011`) instead of giving its number, so WooSarr reads TVDB's public page for that name (`https://www.thetvdb.com/series/<name>`, built from the name, never the pasted link; no redirects followed) and opens the title it links on TMDB (or IMDb, or by its TVDB id); each page is read about once a day. If TVDB is slow or unreachable, it searches for the name and year among shows (or movies, for `/movies/` links) instead: the card opens when exactly one title fits, otherwise the member picks from the list. Other links are only read, never opened. Log lines `woosarr.tvdb` say what each page resolved to. Also accepted: `tt1375666`, `imdb:tt1375666`, `tmdb:27205`, `tvdb:81189`.
- A private card with poster, overview, type and status. The title links to TMDB, and link buttons open TMDB, TVDB (shows) and IMDb; link buttons open the browser and never send a request. Shows get a season menu: leave it empty for every season that isn't on Plex yet, or pick seasons. Specials (season 0) aren't offered.
- **Request** sends it to Seerr; the reply says whether it's waiting for approval or already approved. Titles that are available or already requested have the button disabled.
- Members allowed 4K requests also see **Request in 4K** and the title's 4K status (below).
- When the request is approved, declined, fails, or becomes (partly) available, the member gets a DM from the bot. Members who don't accept DMs from server members just don't get it; the Requests page still shows the status.

All replies are ephemeral (only the member sees them); with *Public* visibility the request itself is also posted in a channel (below).

## Private or public (Settings → Requests → Visibility)

Searching, the "Which one?" list and the details card are always private to the member (they're personal menus). What happens after **Request** depends on the visibility:

| | Private (default) | Public |
|---|---|---|
| The request | Only the member sees the confirmation | Also posted in the **requests channel**: "@member requested **Title** (year)" with the poster card, a *Status* line and TMDB/TVDB/IMDb link buttons. Only the requester is mentioned (no @everyone or role pings). |
| Status changes | DM to the member | Reply to that post mentioning the member, and the post's *Status* line is updated. Falls back to a DM if the channel or post is gone or the bot can't post there. |
| **Only in this channel** | n/a | Optional. `/request` used anywhere else answers "Please make requests in #channel" (privately). To also hide the command in other channels, use *Server Settings → Integrations → WooSarr → /request → Channels*. A bot can't set that itself. |

Public needs a channel. The bot needs **View Channels, Send Messages, Embed Links and Read Message History** there (*Public requests* in Integrations → Bot features); the channel list marks channels where it can't post. If it can't post, the request is still made and the problem is logged (`bot can't post requests in #… missing …`). Whether a request was public is decided when it's made, so switching later doesn't move existing requests' updates.

## Who may request (Settings → Requests)

| Setting | Default | Meaning |
|---------|---------|---------|
| **Command name** | `request` | 1–32 characters: lowercase letters, numbers, `-`, `_`. Can't be `link`, `unlink`, `invite` or `help` (WooSarr's other commands). See *Another bot already has /request*. |
| **All linked members** | on | Off = only members with one of the roles you add (type part of a role's name and pick it). Admins (*Settings → Linking → Admin roles*; by default Manage Server or Administrator) can always request. |
| **Verified links only** | on | Only members whose link is verified (Sign in with Plex) may request. A username-only `/link` is a claim anyone could make, and requests are made as that Plex account's Seerr user. |
| **Create missing Seerr users** | on | If the member's Plex account has no Seerr user yet, WooSarr imports it (`POST /api/v1/user/import-from-plex` with that Plex id). Seerr gives it its **default permissions** (Seerr → Settings → Users). Off = the member is told to ask an admin. |
| **Notify members** | on | DM status changes. |
| **Retry failed requests** | on | Ask Seerr to send a failed request to Radarr/Sonarr again, 1, 6 and 24 hours after it failed. The member hears of the failure only if every try fails. |

A member always needs a link: requests are made as their Seerr user, which is found from their Plex account. Members who share one Plex account (a family) request as that account's Seerr user, so Seerr counts their requests together. Matching order: Seerr user with the same **Plex id**, then the same **email**, then the same **Plex username**.

## 4K requests (Settings → Requests → 4K requests)

If Seerr has a separate 4K Radarr or Sonarr, members you choose can request the 4K copy from the same card.

1. **In Seerr:** *Settings → Services*, edit the 4K Radarr (movies) or Sonarr (shows) and tick **4K Server** and **Default 4K Server**. Give the members' Seerr users the **Request 4K** permission (the user's *Permissions*, or *Settings → Users → Default Permissions* for everyone new). Seerr checks it on every 4K request.
2. **In WooSarr:** tick **Allow 4K requests**, then add the roles that may request **Movies in 4K** and the roles that may request **Shows in 4K** (type part of a role's name and pick it; × removes one). The two lists are separate, so a role can get 4K movies, 4K shows or both. Discord admins always may. With no role in a list, only admins get the 4K button for that type.

What members with a 4K role see:

- The card shows a **4K** line ("Not in 4K yet", "Already requested, on its way", "Available in 4K"...) next to the regular status, and a **Request in 4K** button next to **Request**. Each button is disabled when there's nothing left to request in that quality.
- For shows, the season menu lists every season missing in either quality; a season missing in only one says so ("only missing in 4K"). Each button counts and sends only the picked seasons still missing in its quality (`Request 1 season`, `Request 2 seasons in 4K`). Leaving the menu empty requests every missing season in that quality.
- The confirmation, the DMs and the public post say "in 4K" ("Your 4K request for **Dune** (2021) is available on Plex.").

Members without the 4K role for a type never see the button or the 4K line for it (a member with only a *Shows in 4K* role sees it on shows, not on movies), so they can't ask for it. The button only appears for movies or shows when Seerr has a default 4K server for that type (WooSarr asks Seerr every 10 minutes); the Integrations page and Settings → Requests show which. The regular copy and the 4K copy are separate requests in Seerr: a movie can be requested in 4K while the regular copy is already on Plex, and the other way round. The Requests page marks 4K requests with a **4K** badge.



Discord lets every bot have its own `/request`, so nothing breaks. Members see both in the command picker, each labelled with the bot's name, and may pick the wrong one. Options:

1. **Rename WooSarr's command** in Settings → Requests (for example `/plexrequest` or `/req`). The bot re-registers it right away. Discord treats a renamed command as a new one, so permissions set for the old name under *Server Settings → Integrations → WooSarr* must be set again.
2. **Hide the other bot's command**: *Server Settings → Integrations → (other bot) → Commands → /request*, then turn it off for @everyone or limit it to roles or channels. This needs no change in WooSarr.
3. Limit who sees WooSarr's command the same way (Integrations → WooSarr).

Discord doesn't let one bot see another bot's commands, so WooSarr can't detect the clash itself.

## Status tracking

WooSarr remembers the requests made through Discord (`media_requests` table) and re-reads the open ones from Seerr (`GET /api/v1/request/{id}`) every 30 minutes, however old they are: pending → approved → (partly) available, or declined / failed. Failed and declined requests are re-read too, for 30 days after they got that status, so a request an admin retries or approves in Seerr afterwards is picked up and the member told. Requests deleted in Seerr show as *Removed in Seerr*. The Requests page lists every request still being re-read, and available or removed ones for 7 days. **Requests → Check status now** runs the check immediately. Requests made on Seerr's website aren't listed. Seerr is the source of truth for those.

### Failed requests

*Failed* means Seerr approved the request but couldn't hand it to Radarr or Sonarr (one of them was down, a quality profile or root folder is missing...). With **Retry failed requests** on, WooSarr asks Seerr to try again (`POST /api/v1/request/{id}/retry`, the same as Seerr's *Retry* button) 1 hour after the request failed, then 6 and 24 hours after each try that failed again. The Requests page shows when the next try is due; **Retry** on a failed request tries now (it doesn't use up an automatic try). The member is told only when every automatic try has failed (or straight away with retrying off), and again when it's approved or available after all. Retries are audited as `request_retried` (`automatic`, `attempt`, `before`, `after`, `error`). Seerr's API key user needs *Manage Requests* to retry, which the admin key has.

## Diagnostics (logs API)

Every step logs under `woosarr.seerr`, `woosarr.requests` and `woosarr.discord.requests`, and requests are audited (`request_created`, `request_denied`, `request_failed`, `request_nothing_to_do`, `request_status`, `request_retried`, `seerr_connected`). `request_nothing_to_do` isn't an error: Seerr answered 202 because every season is already requested or available, so nothing was created:

```bash
curl -H "Authorization: Bearer $KEY" "http://<host>:31337/api/v1/logs?q=seerr&limit=200"
curl -H "Authorization: Bearer $KEY" "http://<host>:31337/api/v1/logs?q=request&limit=200"
```

| Log line | Meaning |
|----------|---------|
| `discord commands registered in guild … /request` | The command is live (also shows a rename: `request command was /old`). |
| `seerr GET /search -> 403` | API key wrong or regenerated in Seerr; enter it again on the Integrations page. |
| `seerr GET /search timed out after 2.1 s (limit 2.15 s)` | Seerr was slow. A limit around 2 s is a suggestion while typing (Discord's 3 s); 15 s is everything else. Clears by itself once Seerr answers again. |
| `no seerr user for plex <name>` | Member's Plex account isn't in Seerr and import is off, or Seerr couldn't import it (not a Plex friend with library access). |
| `request <id> created for discord … as seerr user …` | Request made; the Seerr user id it ran as. |
| `request suggestions … unavailable: timed out` | Seerr didn't answer within Discord's 3 s autocomplete limit; members can still send the text and pick from the menu. |
| `request notice for … not sent: member doesn't accept DMs` | The member has DMs from server members turned off. |
| `request poll: N checked, M changed, K to notify, R retried` | Periodic status check (every 30 minutes). |
| `request poll: request <id> skipped this round: …` | Seerr answered an error for that one request; the others are still checked. Two errors in a row, Seerr unreachable or the key rejected stop the round (`request poll stopped at …`). |
| `request <id> posted in #channel` / `request notice for … posted in #channel` | Public request post and status reply. |
| `bot can't post requests in #… missing …` | Give the bot those permissions in the requests channel. |
| `request by … refused: used in channel …` | *Only in this channel* is on and the member used another channel. |
| `request by …: IMDb link, looking up imdb:tt…` / `TMDB link to movie …` | A pasted link, and what it was looked up as. |
| `request by …: link to <host> refused` | A link to a site other than IMDb, TMDB or TVDB (or not a title's page); the member was told what works. |
| `tvdb page series/<name> is tmdb tv <id>` | A TVDB link resolved to that exact title. Warnings `tvdb page … unavailable` / `has no TMDB, IMDb or TVDB id` mean it fell back to searching by name. |
| `request <id> (<title>) retried in Seerr by …` (audit `request_retried`) | A failed request was sent to Seerr again (automatically or with **Retry**). |
| `request <id> created … : movie Dune in 4K (pending)` | A 4K request (audit `request_created` with `is4k: true`). |
| `seerr has a 4K server for movies and shows` | Which default 4K servers Seerr has (logged when it changes; also on **Test**). `nothing`: nobody gets the 4K button. |
| `4K request by discord … refused: Seerr has no 4K server for shows` | The 4K server was removed in Seerr after the member opened the card. |
| `can't tell whether Seerr has 4K servers (4K requests not offered for now)` | Seerr didn't answer `GET /settings/public`; the button comes back once it does. |
| `Seerr refused: You do not have permission to make 4K movie requests.` (member's reply, audit `request_failed`) | The member has a 4K role in Discord but their Seerr user lacks **Request 4K**. |

## API details used (Seerr develop, 2026-10)

- `X-Api-Key` authenticates as user 1 (the admin). `X-API-User: <id>` acts as that user, which is how quotas and auto-approve follow the member.
- `GET /api/v1/user` returns `plexId` and `email` to callers with Manage Users (the API key does).
- `POST /api/v1/request {mediaType, mediaId, seasons?, is4k}`: 201 created, 403 no permission / quota / blocklisted, 409 already requested, 202 no seasons left. `is4k: true` needs *Request 4K* (or *Request 4K Movies* / *Series*) and goes to the default 4K server (Seerr 3.5.2).
- One media record holds both qualities: `status` / `status4k` on the title and on each season; a request's `is4k` says which one it follows.
- `GET /api/v1/settings/public`: `movie4kEnabled` / `series4kEnabled` are true when a default 4K Radarr / Sonarr exists.
- `GET /api/v1/search?query=` needs strict percent-encoding (WooSarr encodes `!'()*` and spaces as `%20`).
- Request status 1 pending, 2 approved, 3 declined, 4 failed, 5 completed; media status 2 pending, 3 processing, 4 partly available, 5 available.

Not built yet: Ombi, direct Sonarr/Radarr, audiobooks (Listenarr), Seerr webhooks (polling is used instead, so Seerr doesn't need to reach WooSarr).
